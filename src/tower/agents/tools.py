"""Tools of the agent team. They compute every number the agents report: the LLM chooses
which tools to call and explains the result, it never produces a figure on its own.

All tools read the Gold and Silver layers (Delta Lake) or the company profile, so an
investigation always reflects what the pipeline knows at that moment.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import duckdb
import httpx
import polars as pl

from tower.features import FEATURE_LABELS_FR
from tower.geo import ports, routes
from tower.impact import assess, inland_hours
from tower.ingestion import gdelt
from tower.lakehouse.gold import active_events, effective_weather
from tower.lakehouse.storage import Lake
from tower.tenant import Tenant
from tower.world.physics import is_storm

GOLD_SQL_TABLES = ["shipment_risk", "inventory_coverage", "port_status", "shipment_outcomes", "risk_history"]
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|create|alter|attach|copy|export|install|load|pragma|call|set)\b", re.I
)


@dataclass
class ToolContext:
    lake: Lake
    tenant: Tenant
    live_news: bool = True


# A plan whose latest launch time is further away than this is not urgent: it is deferred.
DECISION_HORIZON_H = 72.0
# Units must reach the plant this long before the stock runs out.
LAUNCH_MARGIN_H = 12.0


def _shipment(ctx: ToolContext, shipment_id: str) -> dict[str, Any]:
    df = ctx.lake.read("gold", "shipment_risk")
    if df is None:
        raise ValueError("no scored shipments yet")
    rows = df.filter(pl.col("shipment_id") == shipment_id)
    if rows.is_empty():
        raise ValueError(f"shipment {shipment_id} is not in transit")
    return rows.row(0, named=True)


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


# --- Investigator ---------------------------------------------------------------------------


def get_shipment_risk(ctx: ToolContext, shipment_id: str) -> dict[str, Any]:
    """Model view of a shipment: breach probability, expected delay and its main drivers."""
    s = _shipment(ctx, shipment_id)
    drivers = json.loads(s["drivers"])
    return {
        "shipment_id": shipment_id,
        "vessel": s["vessel_name"],
        "mmsi": s["mmsi"],
        "lane": s["lane"],
        "destination_port": s["destination"],
        "destination_name": ports()[s["destination"]].name,
        "p_breach": s["p_breach"],
        "expected_delay_h": s["expected_delay_h"],
        "promised_arrival": _iso(s["promised_arrival"]),
        "remaining_nm": s["remaining_nm"],
        "avg_speed_kn": s["avg_sog_kn"],
        "model_version": s["model_version"],
        "drivers": [
            {
                "feature": d["feature"],
                "label": FEATURE_LABELS_FR.get(d["feature"], d["feature"]),
                "value": s.get(d["feature"]),
                "pushes_risk": "up" if d["contribution"] > 0 else "down",
                "weight": abs(d["contribution"]),
            }
            for d in drivers
        ],
    }


def get_route_weather(ctx: ToolContext, shipment_id: str) -> dict[str, Any]:
    """Sea state now and over the next 48 h of the vessel's route (H3 weather cells)."""
    s = _shipment(ctx, shipment_id)
    route = routes()[s["lane"]]
    along = route.project(s["lat"], s["lon"])
    weather = effective_weather(ctx.lake.read("silver", "weather_cells"), s["as_of"])
    horizon = along + max(s["avg_sog_kn"], 4.0) * 48
    cells = []
    for c in route.cells_between(along, horizon):
        w = weather.get(c)
        if w:
            cells.append(
                {
                    "cell": c,
                    "wave_height_m": w["wave_height_m"],
                    "wind_speed_kn": w["wind_speed_kn"],
                    "storm": is_storm(w["wave_height_m"], w["wind_speed_kn"]),
                    "source": w["source"],
                }
            )
    worst = max(cells, key=lambda c: c["wave_height_m"], default=None)
    return {
        "current": {"wave_height_m": s["wave_now_m"], "wind_speed_kn": s["wind_now_kn"]},
        "cells_ahead": len(cells),
        "storm_cells_ahead": sum(c["storm"] for c in cells),
        "worst_cell": worst,
        "scenario_overrides": sum(c["source"] == "scenario" for c in cells),
    }


def search_disruption_news(ctx: ToolContext, port: str) -> dict[str, Any]:
    """Active disruption events at a port and on the sea lanes (GDELT news, scenarios), plus a
    live GDELT search for the port when the network allows it."""
    as_of = ctx.lake.read("gold", "shipment_risk")
    now = as_of["as_of"].max() if as_of is not None and not as_of.is_empty() else datetime.now().astimezone()
    events = active_events(ctx.lake.read("silver", "geo_events"), now)  # type: ignore[arg-type]
    at_port = [e for e in events if e["port"] == port]
    on_lanes = [e for e in events if e["port"] is None]
    live: list[dict[str, Any]] = []
    if ctx.live_news:
        name = ports()[port].name.split(" (")[0]
        try:
            r = httpx.get(
                gdelt.DOC_URL,
                params={
                    "query": f'"{name}" (port OR dockworkers OR shipping) sourcelang:english',
                    "mode": "artlist",
                    "format": "json",
                    "maxrecords": "8",
                    "timespan": "72h",
                    "sort": "datedesc",
                },
                timeout=6,
            )
            if r.text.strip().startswith("{"):
                live = [
                    {"title": a.get("title"), "url": a.get("url"), "date": a.get("seendate")}
                    for a in r.json().get("articles", [])
                ][:5]
        except (httpx.HTTPError, ValueError):
            live = []

    def slim(e):
        return {
            "kind": e["kind"],
            "severity": e["severity"],
            "title": e["title"],
            "source": e["source"],
            "url": e["url"],
        }

    return {
        "port": port,
        "port_name": ports()[port].name,
        "events_at_port": [slim(e) for e in at_port],
        "events_on_lanes": [slim(e) for e in on_lanes],
        "recent_headlines": live,
    }


def get_port_history(ctx: ToolContext, port: str) -> dict[str, Any]:
    """Current congestion at a port and the delays observed on past arrivals there."""
    status = ctx.lake.read("gold", "port_status")
    cur = (
        status.filter(pl.col("port") == port).row(0, named=True)
        if status is not None and port in status["port"].to_list()
        else {}
    )
    out = ctx.lake.read("gold", "shipment_outcomes")
    hist: dict[str, Any] = {"arrivals": 0}
    if out is not None:
        o = out.filter(pl.col("destination") == port)
        if o.height:
            hist = {
                "arrivals": o.height,
                "avg_delay_h": round(float(o["delay_h"].mean()), 1),  # type: ignore[arg-type]
                "breach_rate": round(float(o["breached"].cast(pl.Float64).mean()), 3),  # type: ignore[arg-type]
            }  # type: ignore[arg-type]
    return {
        "port": port,
        "vessels_waiting": cur.get("congestion", 0),
        "disruption_severity": cur.get("severity", 0),
        "history": hist,
    }


# --- Business impact -------------------------------------------------------------------------


def query_gold(ctx: ToolContext, sql: str) -> dict[str, Any]:
    """Read-only SQL (DuckDB) over the Gold tables: shipment_risk, inventory_coverage,
    port_status, shipment_outcomes, risk_history. SELECT only, at most 50 rows returned."""
    q = sql.strip().rstrip(";")
    if ";" in q or not re.match(r"^\s*(select|with)\b", q, re.I) or _FORBIDDEN.search(q):
        return {"error": "only a single read-only SELECT is allowed"}
    con = duckdb.connect()
    try:
        for t in GOLD_SQL_TABLES:
            df = ctx.lake.read("gold", t)
            if df is not None:
                con.register(t, df.to_arrow())
        res = pl.from_arrow(con.sql(f"SELECT * FROM ({q}) AS q LIMIT 50").to_arrow_table())  # noqa: S608 - guarded above
        if isinstance(res, pl.Series):
            res = res.to_frame()
        return {
            "columns": res.columns,
            "rows": [{k: _iso(v) for k, v in r.items()} for r in res.iter_rows(named=True)],
        }
    except duckdb.Error as exc:
        return {"error": str(exc)[:300]}
    finally:
        con.close()


def assess_business_impact(ctx: ToolContext, shipment_id: str) -> dict[str, Any]:
    """Stock-out risk at the destination plant and its cost if the shipment arrives with the
    expected delay (and with the SLA-breach delay as the pessimistic case)."""
    s = _shipment(ctx, shipment_id)
    inv = ctx.lake.read("silver", "inventory")
    stock = {"on_hand": 0, "daily_consumption": 0.0}
    if inv is not None:
        r = inv.filter((pl.col("site_id") == s["plant_id"]) & (pl.col("sku") == s["sku"]))
        if r.height:
            stock = r.row(0, named=True)
    common = dict(
        as_of=s["as_of"],
        shipment_id=shipment_id,
        plant_id=s["plant_id"],
        sku=s["sku"],
        destination=s["destination"],
        customer_id=s["customer_id"],
        promised_arrival=s["promised_arrival"],
        on_hand=int(stock["on_hand"]),
        daily_consumption=float(stock["daily_consumption"]),
        # Same coverage as the Gold row: earlier shipments of this SKU to this plant count.
        inbound_before=int(s.get("inbound_before") or 0),
    )
    expected = assess(ctx.tenant, delay_h=max(0.0, s["expected_delay_h"]), **common)  # type: ignore[arg-type]
    pessimistic = assess(
        ctx.tenant, delay_h=max(s["expected_delay_h"] * 1.3, ctx.tenant.risk.sla_breach_hours * 1.5), **common
    )  # type: ignore[arg-type]
    sku = ctx.tenant.sku(s["sku"])
    plant = ctx.tenant.plant(s["plant_id"])
    customer = next((c for c in ctx.tenant.customers if c.id == s["customer_id"]), None)
    return {
        "shipment_id": shipment_id,
        "sku": sku.sku,
        "sku_name": sku.name,
        "criticality": sku.criticality,
        "quantity": s["quantity"],
        "cargo_value": s["value"],
        "plant": plant.name,
        "plant_id": plant.id,
        "line_stop_cost_per_hour": plant.line_stop_cost_per_hour,
        "customer": customer.name if customer else None,
        "penalty_per_day": customer.penalty_per_day if customer else 0,
        "currency": ctx.tenant.currency,
        "expected": expected.as_dict(),
        "pessimistic": pessimistic.as_dict(),
    }


# --- Mitigation planning -----------------------------------------------------------------------


def find_stock_alternatives(ctx: ToolContext, sku: str, plant_id: str) -> dict[str, Any]:
    """Stock of a SKU in the other sites, with road distance, transit time and truck cost."""
    inv = ctx.lake.read("silver", "inventory")
    plant = ctx.tenant.plant(plant_id)
    t = ctx.tenant.transport
    out = []
    if inv is not None:
        for r in inv.filter(
            (pl.col("sku") == sku) & (pl.col("site_id") != plant_id) & (pl.col("on_hand") > 0)
        ).iter_rows(named=True):
            site = next(x for x in ctx.tenant.sites() if x.id == r["site_id"])
            # A plant only gives up stock beyond 5 days of its own consumption.
            spare = (
                r["on_hand"] - int(r["daily_consumption"] * 5) if r["daily_consumption"] > 0 else r["on_hand"]
            )
            if spare <= 0:
                continue
            km = ctx.tenant.road_km(site, plant)
            weight = ctx.tenant.sku(sku).unit_weight_kg
            trucks = max(1, math.ceil(spare * weight / t.truck_capacity_kg))
            out.append(
                {
                    "site_id": site.id,
                    "site": site.name,
                    "available": int(spare),
                    "road_km": round(km),
                    "transit_h": round(km / t.truck_speed_kmh + t.handling_hours, 1),
                    "cost_per_truck": round(t.truck_fixed_cost + km * t.truck_cost_per_km),
                    "trucks_for_all": trucks,
                }
            )
    return {"sku": sku, "plant_id": plant_id, "alternatives": sorted(out, key=lambda a: a["transit_h"])}


def quote_air_freight(ctx: ToolContext, sku: str, quantity: int) -> dict[str, Any]:
    """Emergency air freight quote from the origin region to the plant."""
    t = ctx.tenant.transport
    kg = quantity * ctx.tenant.sku(sku).unit_weight_kg
    return {
        "sku": sku,
        "quantity": quantity,
        "weight_kg": round(kg),
        "cost": round(t.air_fixed_cost + kg * t.air_cost_per_kg),
        "lead_time_h": t.air_lead_hours,
    }


def build_options(ctx: ToolContext, shipment_id: str, impact: dict[str, Any]) -> list[dict[str, Any]]:
    """Feasible mitigation options with cost, lead time, avoided exposure and net benefit."""
    s = _shipment(ctx, shipment_id)
    exp = impact["expected"]
    stockout_h = float(exp["stockout_h"])
    daily = float(exp["daily_consumption"])
    exposure = float(exp["exposure"])
    as_of: datetime = s["as_of"]
    stockout_at = datetime.fromisoformat(exp["stockout_at"]) if exp["stockout_at"] else None
    hours_to_stockout = (stockout_at - as_of).total_seconds() / 3600 if stockout_at else math.inf
    hourly_loss = exposure / stockout_h if stockout_h > 0 else 0.0
    # Units needed to bridge the gap, with 12 h of safety stock.
    need = math.ceil(daily * (stockout_h + 12) / 24) if stockout_h > 0 else 0
    options: list[dict[str, Any]] = []

    def option(
        oid: str, label: str, mode: str, qty: int, cost: float, lead_h: float, source: str | None
    ) -> None:
        late_by = max(0.0, lead_h - hours_to_stockout)
        covered_h = min(stockout_h, qty / daily * 24) if daily > 0 else 0.0
        residual = max(late_by, stockout_h - covered_h) if qty else stockout_h
        avoided = max(0.0, exposure - residual * hourly_loss)
        options.append(
            {
                "id": oid,
                "label": label,
                "mode": mode,
                "quantity": qty,
                "source_site": source,
                "cost": round(cost),
                "lead_time_h": round(lead_h, 1),
                "residual_stockout_h": round(residual, 1),
                "avoided_exposure": round(avoided),
                "net_benefit": round(avoided - cost),
                # Latest time to launch it and still arrive before the plant runs out.
                "decide_by": (
                    (as_of + timedelta(hours=hours_to_stockout - lead_h - LAUNCH_MARGIN_H)).isoformat()
                    if math.isfinite(hours_to_stockout)
                    else None
                ),
            }
        )

    if need > 0:
        alts = find_stock_alternatives(ctx, s["sku"], s["plant_id"])["alternatives"]
        letter = iter("ABCDE")
        for a in alts[:2]:
            qty = min(need, a["available"])
            trucks = max(
                1,
                math.ceil(
                    qty * ctx.tenant.sku(s["sku"]).unit_weight_kg / ctx.tenant.transport.truck_capacity_kg
                ),
            )
            option(
                next(letter),
                f"Transfert de {qty} unités depuis {a['site']} par camion",
                "truck",
                qty,
                trucks * a["cost_per_truck"],
                a["transit_h"],
                a["site_id"],
            )
        air = quote_air_freight(ctx, s["sku"], need)
        option(
            next(letter),
            f"Fret aérien express de {need} unités",
            "air",
            need,
            air["cost"],
            air["lead_time_h"],
            None,
        )
    _add_deferral(options, as_of, hours_to_stockout)
    options.append(
        {
            "id": "Z",
            "label": "Ne rien faire et surveiller",
            "mode": "none",
            "quantity": 0,
            "source_site": None,
            "cost": 0,
            "lead_time_h": 0,
            "residual_stockout_h": round(stockout_h, 1),
            "avoided_exposure": 0,
            "net_benefit": -round(exposure),
        }
    )
    return options


def _add_deferral(options: list[dict[str, Any]], as_of: datetime, hours_to_stockout: float) -> None:
    """When the plant has stock for longer than the decision horizon, nothing needs to be
    bought today: the best option can still be launched later, once the forecast is firmer
    (a delay can shrink, and a standard replenishment order is cheaper than emergency
    freight). The deferral keeps the best option's outcome and costs nothing now."""
    actionable = [o for o in options if o["mode"] != "none" and o["net_benefit"] > 0]
    if not actionable or not math.isfinite(hours_to_stockout):
        return
    best = max(actionable, key=lambda o: (o["net_benefit"], -o["cost"]))
    slack_h = hours_to_stockout - best["lead_time_h"] - LAUNCH_MARGIN_H
    if slack_h < DECISION_HORIZON_H:
        return
    decide_by = as_of + timedelta(hours=slack_h)
    options.append(
        {
            "id": "W",
            "label": f"Différer : lancer l'option {best['id']} au plus tard le {decide_by:%d/%m à %H:%M} UTC si le risque se confirme",
            "mode": "none",
            "quantity": 0,
            "source_site": None,
            "cost": 0,
            "lead_time_h": 0,
            "residual_stockout_h": best["residual_stockout_h"],
            "avoided_exposure": best["avoided_exposure"],
            "net_benefit": best["net_benefit"],
            "decide_by": decide_by.isoformat(),
            "deferred_option": best["id"],
            "hours_to_stockout": round(hours_to_stockout, 1),
        }
    )


def best_option(options: list[dict[str, Any]]) -> dict[str, Any]:
    # At equal net benefit the cheaper option wins, so a deferral beats spending today.
    return max(options, key=lambda o: (o["net_benefit"], -o["cost"]))


def draft_transfer_order(
    ctx: ToolContext, incident_id: str, shipment_id: str, opt: dict[str, Any]
) -> dict[str, Any] | None:
    """ERP transfer order for the chosen option (draft until a human approves it)."""
    if opt["mode"] not in ("truck", "air") or opt["quantity"] <= 0:
        return None
    s = _shipment(ctx, shipment_id)
    return {
        "order_id": f"TO-{incident_id.rsplit('-', 1)[-1].upper()}",
        "incident_id": incident_id,
        "sku": s["sku"],
        "quantity": int(opt["quantity"]),
        "from_site": opt["source_site"] or "AIR-ORIGIN",
        "to_site": s["plant_id"],
        "mode": opt["mode"],
        "cost": float(opt["cost"]),
        "eta": (s["as_of"] + timedelta(hours=float(opt["lead_time_h"]))).isoformat(),
        "status": "draft",
    }


def inland_eta_h(ctx: ToolContext, shipment_id: str) -> float:
    s = _shipment(ctx, shipment_id)
    return inland_hours(ctx.tenant, s["destination"], s["plant_id"])
