"""Silver: validated, typed, deduplicated and H3-indexed data.

* positions get their H3 cell (res 7) and weather cell (res 2, the parent) at write time;
* ERP change events are applied with Delta MERGE, ordered by log sequence number, so a
  replayed or out-of-order event never moves a row back in time;
* messages that fail their contract here too (defence in depth) go to ``silver.dead_letters``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

import h3
import polars as pl

from tower.bus.kafka import Record
from tower.contracts import validate_message
from tower.contracts.models import CdcEvent, GeoEvent, VesselPosition, WeatherObservation
from tower.geo import VESSEL_RES, WEATHER_RES
from tower.lakehouse.storage import Lake

UTC_US = pl.Datetime("us", "UTC")

POSITION_SCHEMA: dict[str, Any] = {
    "mmsi": pl.String,
    "name": pl.String,
    "lat": pl.Float64,
    "lon": pl.Float64,
    "sog_kn": pl.Float64,
    "cog_deg": pl.Float64,
    "nav_status": pl.String,
    "destination": pl.String,
    "observed_at": UTC_US,
    "source": pl.String,
    "h3_r7": pl.String,
    "weather_cell": pl.String,
    "obs_date": pl.String,
}
WEATHER_SCHEMA: dict[str, Any] = {
    "cell": pl.String,
    "source": pl.String,
    "lat": pl.Float64,
    "lon": pl.Float64,
    "wave_height_m": pl.Float64,
    "wind_speed_kn": pl.Float64,
    "wind_gust_kn": pl.Float64,
    "observed_at": UTC_US,
    "valid_until": UTC_US,
}
EVENT_SCHEMA: dict[str, Any] = {
    "event_id": pl.String,
    "kind": pl.String,
    "port": pl.String,
    "cell": pl.String,
    "severity": pl.Int64,
    "title": pl.String,
    "url": pl.String,
    "observed_at": UTC_US,
    "expires_at": UTC_US,
    "source": pl.String,
}
SHIPMENT_SCHEMA: dict[str, Any] = {
    "shipment_id": pl.String,
    "mmsi": pl.String,
    "vessel_name": pl.String,
    "carrier_id": pl.String,
    "lane": pl.String,
    "origin": pl.String,
    "destination": pl.String,
    "plant_id": pl.String,
    "customer_id": pl.String,
    "sku": pl.String,
    "quantity": pl.Int64,
    "value": pl.Float64,
    "departed_at": UTC_US,
    "promised_arrival": UTC_US,
    "status": pl.String,
    "arrived_at": UTC_US,
}
INVENTORY_SCHEMA: dict[str, Any] = {
    "site_id": pl.String,
    "sku": pl.String,
    "on_hand": pl.Int64,
    "daily_consumption": pl.Float64,
    "updated_at": UTC_US,
}
TRANSFER_SCHEMA: dict[str, Any] = {
    "order_id": pl.String,
    "incident_id": pl.String,
    "sku": pl.String,
    "quantity": pl.Int64,
    "from_site": pl.String,
    "to_site": pl.String,
    "mode": pl.String,
    "cost": pl.Float64,
    "eta": UTC_US,
    "status": pl.String,
}
CDC_TABLES = {
    "shipments": (SHIPMENT_SCHEMA, ["shipment_id"]),
    "inventory": (INVENTORY_SCHEMA, ["site_id", "sku"]),
    "transfer_orders": (TRANSFER_SCHEMA, ["order_id"]),
}


def _ts(v: Any) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v)).astimezone(UTC)


def write_silver(lake: Lake, records: list[Record]) -> dict[str, Any]:
    by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    dead: list[dict[str, Any]] = []
    for r in records:
        if r.topic == "dlq":
            dead.append({**r.value, "stage": "gateway"})
            continue
        if r.topic not in ("ais.positions", "weather.observations", "geo.events", "erp.cdc"):
            continue
        outcome = validate_message(r.topic, r.value)
        if outcome.ok:
            by_topic[r.topic].append(r.value)
        elif outcome.dead_letter is not None:
            dead.append({**outcome.dead_letter.model_dump(mode="json"), "stage": "silver"})

    stats: dict[str, Any] = {}
    stats["positions"] = _positions(lake, by_topic["ais.positions"])
    stats["weather"] = _weather(lake, by_topic["weather.observations"])
    stats["events"] = _events(lake, by_topic["geo.events"])
    stats["cdc"], stats["arrivals"] = _cdc(lake, by_topic["erp.cdc"])
    if dead:
        df = pl.DataFrame(
            {
                "topic": [d.get("topic", "") for d in dead],
                "error": [str(d.get("error", ""))[:2000] for d in dead],
                "payload": [str(d.get("payload", ""))[:4000] for d in dead],
                "stage": [d["stage"] for d in dead],
                "received_at": [_ts(d.get("received_at")) or datetime.now(UTC) for d in dead],
            },
            schema={
                "topic": pl.String,
                "error": pl.String,
                "payload": pl.String,
                "stage": pl.String,
                "received_at": UTC_US,
            },
        )
        lake.append("silver", "dead_letters", df)
    stats["dead_letters"] = len(dead)
    return stats


def _positions(lake: Lake, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    recs = []
    for raw in rows:
        p = VesselPosition.model_validate(raw)
        r7 = h3.latlng_to_cell(p.lat, p.lon, VESSEL_RES)
        recs.append(
            {
                "mmsi": p.mmsi,
                "name": p.name,
                "lat": p.lat,
                "lon": p.lon,
                "sog_kn": p.sog_kn,
                "cog_deg": p.cog_deg,
                "nav_status": p.nav_status,
                "destination": p.destination,
                "observed_at": p.observed_at.astimezone(UTC),
                "source": p.source,
                "h3_r7": r7,
                "weather_cell": h3.cell_to_parent(r7, WEATHER_RES),
                "obs_date": p.observed_at.strftime("%Y-%m-%d"),
            }
        )
    df = pl.DataFrame(recs, schema=POSITION_SCHEMA).unique(["mmsi", "observed_at"], keep="last")
    lake.append("silver", "vessel_positions", df, partition_by=["obs_date"])
    latest = df.sort("observed_at").unique("mmsi", keep="last").drop("obs_date")
    lake.upsert("silver", "vessel_latest", latest, keys=["mmsi"], version_col="observed_at")
    return df.height


def _weather(lake: Lake, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    recs = []
    for raw in rows:
        w = WeatherObservation.model_validate(raw)
        recs.append(
            {
                **w.model_dump(exclude={"schema_version"}),
                "observed_at": w.observed_at.astimezone(UTC),
                "valid_until": w.valid_until.astimezone(UTC),
            }
        )
    df = pl.DataFrame(recs, schema=WEATHER_SCHEMA).sort("observed_at").unique(["cell", "source"], keep="last")
    lake.upsert("silver", "weather_cells", df, keys=["cell", "source"], version_col="observed_at")
    return df.height


def _events(lake: Lake, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    recs = []
    for raw in rows:
        e = GeoEvent.model_validate(raw)
        recs.append(
            {
                **e.model_dump(exclude={"schema_version"}),
                "observed_at": e.observed_at.astimezone(UTC),
                "expires_at": e.expires_at.astimezone(UTC),
            }
        )
    df = pl.DataFrame(recs, schema=EVENT_SCHEMA).unique("event_id", keep="last")
    lake.upsert("silver", "geo_events", df, keys=["event_id"])
    return df.height


def _cdc(lake: Lake, rows: list[dict[str, Any]]) -> tuple[dict[str, int], list[dict[str, Any]]]:
    per_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
    arrivals: list[dict[str, Any]] = []
    for raw in rows:
        ev = CdcEvent.model_validate(raw)
        image = ev.after if ev.op != "d" else ev.before
        if image is None:  # unreachable: the CdcEvent contract guarantees the image
            raise ValueError(f"CDC event without row image: {ev.op}")
        schema, _ = CDC_TABLES[ev.source.table]
        row = {k: (_ts(image.get(k)) if t == UTC_US else image.get(k)) for k, t in schema.items()}
        row |= {"_lsn": ev.source.lsn, "_deleted": ev.op == "d", "_op": ev.op}
        per_table[ev.source.table].append(row)
        if (
            ev.source.table == "shipments"
            and ev.op == "u"
            and ev.after
            and ev.after.get("status") == "arrived"
            and (ev.before or {}).get("status") == "in_transit"
        ):
            arrivals.append(row)
    counts = {}
    for table, recs in per_table.items():
        schema, keys = CDC_TABLES[table]
        full = schema | {"_lsn": pl.Int64, "_deleted": pl.Boolean, "_op": pl.String}
        df = pl.DataFrame(recs, schema=full).sort("_lsn").unique(keys, keep="last")
        lake.upsert("silver", table, df, keys=keys, delete_flag="_deleted", version_col="_lsn")
        counts[table] = df.height
    return counts, arrivals
