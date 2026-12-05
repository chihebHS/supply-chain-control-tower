"""Gold: business-ready tables, rebuilt every micro-batch.

* ``shipment_risk``   one row per in-transit shipment: features, P(breach), expected delay,
                      top drivers, financial exposure (the main serving table);
* ``risk_history``    the same scores appended over time (trajectories, drift, outcomes);
* ``port_status``     congestion and active disruptions per port;
* ``inventory_coverage`` stock, consumption and hours of cover per site and SKU;
* ``weather_cells``   effective sea state per H3 cell (scenario overrides applied);
* ``shipment_outcomes`` realised delay of every arrived shipment, next to the last
                      prediction made for it (live model performance).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import h3
import polars as pl

from tower.features import FEATURES, LOOKAHEAD_H, build_features
from tower.geo import PORT_RES, near_port, ports, routes
from tower.impact import assess
from tower.lakehouse.storage import Lake
from tower.ml.model import ChampionModel
from tower.tenant import Tenant
from tower.world.physics import is_storm

log = logging.getLogger(__name__)

SIGNAL_LOST_H = 6.0  # a vessel silent for longer is excluded from scoring


def effective_weather(weather: pl.DataFrame | None, as_of: datetime) -> dict[str, dict[str, Any]]:
    """Per cell: the scenario override while valid, else the latest live observation."""
    if weather is None or weather.is_empty():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in weather.sort("observed_at").iter_rows(named=True):
        if row["source"] == "scenario" and row["valid_until"] <= as_of:
            continue
        cur = out.get(row["cell"])
        if cur is None or row["source"] == "scenario" or cur["source"] != "scenario":
            out[row["cell"]] = row
    return out


def active_events(events: pl.DataFrame | None, as_of: datetime) -> list[dict[str, Any]]:
    if events is None or events.is_empty():
        return []
    return list(events.filter(pl.col("expires_at") > as_of).iter_rows(named=True))


def _cells_close(a: str, b: str, k: int = 1) -> bool:
    try:
        return a == b or h3.grid_distance(a, b) <= k
    except Exception:
        return False


def build_gold(
    lake: Lake, tenant: Tenant, model: ChampionModel, arrivals: list[dict[str, Any]]
) -> dict[str, Any]:
    shipments = lake.read("silver", "shipments")
    latest = lake.read("silver", "vessel_latest")
    if shipments is None or latest is None or latest.is_empty():
        return {"scored": 0}
    tenant_mmsi = set(shipments["mmsi"].to_list())
    tenant_pos = latest.filter(pl.col("mmsi").is_in(tenant_mmsi))
    as_of: datetime = (tenant_pos if not tenant_pos.is_empty() else latest)["observed_at"].max()  # type: ignore[assignment]

    weather = effective_weather(lake.read("silver", "weather_cells"), as_of)
    events = active_events(lake.read("silver", "geo_events"), as_of)
    inventory = lake.read("silver", "inventory")
    inv = (
        {(r["site_id"], r["sku"]): r for r in inventory.iter_rows(named=True)}
        if inventory is not None
        else {}
    )

    # Average speed over the last 24 h, from the positions history (partition-pruned scan).
    window = as_of - timedelta(hours=24)
    pos = lake.scan("silver", "vessel_positions")
    avg_sog: dict[str, float] = {}
    if pos is not None:
        dates = sorted({window.strftime("%Y-%m-%d"), as_of.strftime("%Y-%m-%d")})
        agg = (
            pos.filter(
                pl.col("obs_date").is_in(dates)
                & (pl.col("observed_at") >= window)
                & pl.col("mmsi").is_in(tenant_mmsi)
            )
            .group_by("mmsi")
            .agg(pl.col("sog_kn").mean().alias("avg"))
            .collect()
        )
        avg_sog = dict(zip(agg["mmsi"].to_list(), agg["avg"].to_list(), strict=False))

    # Congestion: vessels slow or anchored inside the approach area of each port.
    recent = latest.filter(pl.col("observed_at") >= as_of - timedelta(hours=3))
    congestion = {code: 0 for code in ports()}
    slow = recent.filter(pl.col("sog_kn") < 2.0)
    for r in slow.iter_rows(named=True):
        for code, port in ports().items():
            if (
                abs(r["lat"] - port.lat) < 1.0
                and abs(r["lon"] - port.lon) < 1.5
                and near_port(r["lat"], r["lon"], port, rings=6)
            ):
                congestion[code] += 1
    port_sev: dict[str, int] = {}
    for e in events:
        if e["port"] and e["kind"] in ("strike", "closure", "blockade", "congestion"):
            port_sev[e["port"]] = max(port_sev.get(e["port"], 0), int(e["severity"]))
    closures = [e["cell"] for e in events if e["kind"] in ("closure", "blockade") and e["cell"]]

    active = shipments.filter(pl.col("status") == "in_transit").join(
        latest.select("mmsi", "lat", "lon", "sog_kn", "nav_status", "observed_at", "weather_cell"),
        on="mmsi",
        how="inner",
    )
    rows: list[dict[str, Any]] = []
    for s in active.iter_rows(named=True):
        if (as_of - s["observed_at"]).total_seconds() / 3600 > SIGNAL_LOST_H:
            continue
        route = routes()[s["lane"]]
        along = route.project(s["lat"], s["lon"])
        remaining = max(0.0, route.length_nm - along)
        sog = avg_sog.get(s["mmsi"], s["sog_kn"])
        horizon = along + max(sog, 4.0) * LOOKAHEAD_H
        ahead = route.cells_between(along, horizon)
        waves, winds, storms = [0.0], [0.0], 0
        for c in ahead:
            w = weather.get(c)
            if w:
                waves.append(w["wave_height_m"])
                winds.append(w["wind_speed_kn"])
                storms += int(is_storm(w["wave_height_m"], w["wind_speed_kn"]))
        now_w = weather.get(s["weather_cell"]) or {"wave_height_m": 1.2, "wind_speed_kn": 12.0}
        remaining_cells = route.cells_between(along, route.length_nm)
        blocked = any(_cells_close(c, rc) for c in closures for rc in remaining_cells)
        f = build_features(
            remaining_nm=remaining,
            route_length_nm=route.length_nm,
            avg_sog_kn=sog,
            hours_to_promise=(s["promised_arrival"] - as_of).total_seconds() / 3600,
            wave_now_m=now_w["wave_height_m"],
            wind_now_kn=now_w["wind_speed_kn"],
            wave_ahead_max_m=max(waves),
            wind_ahead_max_kn=max(winds),
            storm_cells_ahead=storms,
            dest_severity=port_sev.get(s["destination"], 0),
            dest_congestion=congestion.get(s["destination"], 0),
            route_blocked=blocked,
            carrier_reliability=tenant.carrier(s["carrier_id"]).reliability,
        )
        rows.append(
            {
                "shipment_id": s["shipment_id"],
                "mmsi": s["mmsi"],
                "vessel_name": s["vessel_name"],
                "carrier_id": s["carrier_id"],
                "lane": s["lane"],
                "origin": s["origin"],
                "destination": s["destination"],
                "plant_id": s["plant_id"],
                "customer_id": s["customer_id"],
                "sku": s["sku"],
                "quantity": s["quantity"],
                "value": s["value"],
                "promised_arrival": s["promised_arrival"],
                "lat": s["lat"],
                "lon": s["lon"],
                "sog_kn": s["sog_kn"],
                "nav_status": s["nav_status"],
                "weather_cell": s["weather_cell"],
                **f.as_dict(),
            }
        )
    if not rows:
        return {"scored": 0, "as_of": as_of.isoformat()}

    feats = pl.DataFrame(rows)
    scores = model.score(feats)
    feats = feats.with_columns(
        pl.Series("p_breach", scores.p_breach.round(4)),
        pl.Series("expected_delay_h", scores.delay_h.round(1)),
        pl.Series("drivers", [json.dumps(d) for d in scores.drivers]),
        pl.lit(model.version).alias("model_version"),
        pl.lit(as_of).alias("as_of"),
    )
    feats = _with_impact(feats, tenant, inv, as_of)
    feats = feats.with_columns(
        # Only the cost caused by the delay is at risk: a shortage that would happen even
        # with an on-time ship is reported apart (structural_exposure), not priced as risk.
        (pl.col("p_breach") * pl.col("exposure_if_late")).round(0).alias("value_at_risk"),
        pl.when(pl.col("p_breach") >= tenant.risk.alert_threshold)
        .then(pl.lit("critical"))
        .when(pl.col("p_breach") >= 0.4)
        .then(pl.lit("elevated"))
        .otherwise(pl.lit("normal"))
        .alias("risk_level"),
    )

    previous = lake.read("gold", "shipment_risk")
    lake.overwrite("gold", "shipment_risk", feats)
    history_cols = [
        "as_of",
        "shipment_id",
        "p_breach",
        "expected_delay_h",
        "value_at_risk",
        "model_version",
        *FEATURES,
    ]
    lake.append(
        "gold",
        "risk_history",
        feats.select(history_cols).with_columns(pl.col("as_of").dt.strftime("%Y-%m-%d").alias("as_of_date")),
        partition_by=["as_of_date"],
    )
    _port_status(lake, congestion, events, as_of)
    _inventory(lake, inventory, feats, as_of)
    _weather(lake, weather)
    n_outcomes = _outcomes(lake, arrivals, previous, tenant)
    return {
        "scored": feats.height,
        "as_of": as_of.isoformat(),
        "critical": int((feats["risk_level"] == "critical").sum()),
        "outcomes": n_outcomes,
    }


def _with_impact(
    feats: pl.DataFrame, tenant: Tenant, inv: dict[tuple[str, str], dict[str, Any]], as_of: datetime
) -> pl.DataFrame:
    # Shipments of the same plant and SKU arriving earlier extend that plant's coverage.
    order = feats.with_columns(
        (pl.col("promised_arrival") + pl.duration(hours=pl.col("expected_delay_h"))).alias("_eta")
    ).sort("_eta")
    seen: dict[tuple[str, str], int] = {}
    out: dict[str, dict[str, float | None]] = {}
    for r in order.iter_rows(named=True):
        key = (r["plant_id"], r["sku"])
        stock = inv.get(key, {"on_hand": 0, "daily_consumption": 0.0})
        common = dict(
            as_of=as_of,
            shipment_id=r["shipment_id"],
            plant_id=r["plant_id"],
            sku=r["sku"],
            destination=r["destination"],
            customer_id=r["customer_id"],
            promised_arrival=r["promised_arrival"],
            on_hand=int(stock["on_hand"]),
            daily_consumption=float(stock["daily_consumption"]),
            inbound_before=seen.get(key, 0),
        )
        expected = assess(tenant, delay_h=max(0.0, r["expected_delay_h"]), **common)  # type: ignore[arg-type]
        late = assess(tenant, delay_h=max(r["expected_delay_h"], tenant.risk.sla_breach_hours), **common)  # type: ignore[arg-type]
        out[r["shipment_id"]] = {
            "exposure_expected": expected.delay_exposure,
            "exposure_if_late": late.delay_exposure,
            "stockout_h": expected.stockout_h,
            "delay_stockout_if_late_h": late.delay_stockout_h,
            "structural_stockout_h": expected.structural_stockout_h,
            "structural_exposure": expected.structural_exposure,
            "plant_coverage_h": None if expected.coverage_h == float("inf") else expected.coverage_h,
            "inbound_before": float(seen.get(key, 0)),
        }
        seen[key] = seen.get(key, 0) + int(r["quantity"])
    ids = feats["shipment_id"]
    cols = next(iter(out.values())).keys()
    return feats.with_columns(pl.Series(c, [out[i][c] for i in ids], dtype=pl.Float64) for c in cols)


def _port_status(
    lake: Lake, congestion: dict[str, int], events: list[dict[str, Any]], as_of: datetime
) -> None:
    rows = []
    for code, port in ports().items():
        evs = [e for e in events if e["port"] == code]
        rows.append(
            {
                "port": code,
                "name": port.name,
                "lat": port.lat,
                "lon": port.lon,
                "h3_cell": h3.latlng_to_cell(port.lat, port.lon, PORT_RES),
                "congestion": congestion.get(code, 0),
                "severity": max((int(e["severity"]) for e in evs), default=0),
                "events": json.dumps(
                    [
                        {
                            "kind": e["kind"],
                            "title": e["title"],
                            "source": e["source"],
                            "severity": e["severity"],
                        }
                        for e in evs
                    ]
                ),
                "as_of": as_of,
            }
        )
    lake.overwrite("gold", "port_status", pl.DataFrame(rows))


def _inventory(lake: Lake, inventory: pl.DataFrame | None, feats: pl.DataFrame, as_of: datetime) -> None:
    if inventory is None or inventory.is_empty():
        return
    inbound = feats.group_by(["plant_id", "sku"]).agg(
        pl.col("quantity").sum().alias("inbound_qty"), pl.len().alias("inbound_shipments")
    )
    df = (
        inventory.select("site_id", "sku", "on_hand", "daily_consumption", "updated_at")
        .join(inbound, left_on=["site_id", "sku"], right_on=["plant_id", "sku"], how="left")
        .with_columns(
            pl.col("inbound_qty").fill_null(0),
            pl.col("inbound_shipments").fill_null(0),
            pl.when(pl.col("daily_consumption") > 0)
            .then(pl.col("on_hand") / pl.col("daily_consumption") * 24)
            .otherwise(None)
            .alias("coverage_h"),
            pl.col("site_id").str.starts_with("PLT").alias("is_plant"),
            pl.lit(as_of).alias("as_of"),
        )
    )
    lake.overwrite("gold", "inventory_coverage", df)


def _weather(lake: Lake, weather: dict[str, dict[str, Any]]) -> None:
    if not weather:
        return
    df = pl.DataFrame(list(weather.values())).with_columns(
        pl.struct(["wave_height_m", "wind_speed_kn"])
        .map_elements(lambda r: is_storm(r["wave_height_m"], r["wind_speed_kn"]), return_dtype=pl.Boolean)
        .alias("storm")
    )
    lake.overwrite("gold", "weather_cells", df)


def _outcomes(
    lake: Lake, arrivals: list[dict[str, Any]], previous: pl.DataFrame | None, tenant: Tenant
) -> int:
    if not arrivals:
        return 0
    last = {}
    if previous is not None:
        last = {
            r["shipment_id"]: r
            for r in previous.select(
                "shipment_id", "p_breach", "expected_delay_h", "model_version", *FEATURES
            ).iter_rows(named=True)
        }
    rows = []
    for a in arrivals:
        if a.get("arrived_at") is None or a.get("promised_arrival") is None:
            continue
        delay = (a["arrived_at"] - a["promised_arrival"]).total_seconds() / 3600
        p = last.get(a["shipment_id"])
        rows.append(
            {
                "shipment_id": a["shipment_id"],
                "lane": a["lane"],
                "carrier_id": a["carrier_id"],
                "destination": a["destination"],
                "promised_arrival": a["promised_arrival"],
                "arrived_at": a["arrived_at"],
                "delay_h": round(delay, 1),
                "breached": delay > tenant.risk.sla_breach_hours,
                "last_p_breach": p["p_breach"] if p else None,
                "last_expected_delay_h": p["expected_delay_h"] if p else None,
                "model_version": p["model_version"] if p else None,
                "recorded_at": datetime.now(UTC),
                **({f: p[f] for f in FEATURES} if p else {f: None for f in FEATURES}),
            }
        )
    if rows:
        df = pl.DataFrame(rows, infer_schema_length=None).with_columns(
            pl.col([*FEATURES, "last_p_breach", "last_expected_delay_h"]).cast(pl.Float64),
            pl.col("model_version").cast(pl.String),
        )
        lake.append("gold", "shipment_outcomes", df)
    return len(rows)
