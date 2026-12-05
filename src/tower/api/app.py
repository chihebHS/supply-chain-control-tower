"""Control tower API: REST over the Gold layer, live updates over SSE, scenarios, the
agent team and its human approvals."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import polars as pl
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from tower import __version__
from tower.agents.service import IncidentService, _summary
from tower.api.live import Broadcaster, LiveState
from tower.bus.kafka import KafkaBus, wait_for_broker
from tower.config import Settings, get_settings
from tower.contracts.models import ErpCommand, Scenario
from tower.features import FEATURE_LABELS_FR, FEATURES
from tower.geo import cell_boundary, ports, routes
from tower.lakehouse.storage import Lake
from tower.tenant import get_tenant

log = logging.getLogger(__name__)
CACHE_TTL_S = 3.0


class TableCache:
    def __init__(self, lake: Lake) -> None:
        self.lake = lake
        self._data: dict[str, tuple[float, pl.DataFrame | None]] = {}

    def get(self, layer: str, table: str) -> pl.DataFrame | None:
        key = f"{layer}.{table}"
        hit = self._data.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
            return hit[1]
        df = self.lake.read(layer, table)  # type: ignore[arg-type]
        self._data[key] = (time.monotonic(), df)
        return df


def _rows(df: pl.DataFrame | None) -> list[dict[str, Any]]:
    if df is None:
        return []
    return [
        {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in r.items()}
        for r in df.iter_rows(named=True)
    ]


class ScenarioRequest(BaseModel):
    kind: Literal["storm", "strike", "canal_closure"]
    port: str | None = None
    lat: float | None = None
    lon: float | None = None
    severity: int = Field(3, ge=1, le=3)
    duration_h: float = Field(72, gt=0, le=720)
    radius_cells: int = Field(2, ge=0, le=4)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    approver: str = Field(min_length=2, max_length=80)
    comment: str | None = Field(default=None, max_length=500)


class TriggerRequest(BaseModel):
    shipment_id: str


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    tenant = get_tenant()
    lake = Lake(s)
    cache = TableCache(lake)
    bus = KafkaBus(s)
    out = Broadcaster()
    live = LiveState(bus, out)

    async def publish_command(cmd: ErpCommand) -> None:
        await bus.publish("erp.commands", cmd, key=cmd.incident_id)

    incidents = IncidentService(s, tenant, publish_command, out.send)

    async def alert_loop() -> None:
        consumer = bus.consumer(["risk.alerts"], group="tower-agents", from_beginning=False)
        await consumer.start()
        try:
            async for msg in consumer:
                try:
                    await incidents.handle_alert(msg.value)
                except Exception:
                    log.exception("alert handling failed")
                await consumer.commit()
        finally:
            await consumer.stop()

    async def follow_up_loop() -> None:
        # Deferred plans come back to the agents before their launch deadline.
        while True:
            await asyncio.sleep(30)
            try:
                df = cache.get("gold", "shipment_risk")
                if df is None or df.is_empty():
                    continue
                rows = {r["shipment_id"]: r for r in df.iter_rows(named=True)}
                await incidents.follow_up_deferred(df["as_of"].max(), rows)  # type: ignore[arg-type]
            except Exception:
                log.exception("deferred plan follow-up failed")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if s.env == "local":
            await wait_for_broker(s)
        await bus.start()
        await incidents.start()
        tasks = [
            asyncio.create_task(live.run()),
            asyncio.create_task(alert_loop()),
            asyncio.create_task(follow_up_loop()),
        ]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            for t in tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            await incidents.stop()
            await bus.stop()

    app = FastAPI(title="Supply Chain Control Tower", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=s.api_cors_origins, allow_methods=["*"], allow_headers=["*"]
    )

    # --- health & profile ------------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "env": s.env,
            "tenant": tenant.tenant_id,
            "agents_mode": incidents.mode,
            "sse_clients": out.clients,
        }

    @app.get("/api/tenant")
    def tenant_profile() -> dict[str, Any]:
        return tenant.model_dump()

    # --- overview -----------------------------------------------------------------------------------

    @app.get("/api/overview")
    def overview() -> dict[str, Any]:
        risk = cache.get("gold", "shipment_risk")
        runs = cache.get("gold", "pipeline_runs")
        inc = incidents.store.list(200)
        if risk is None or risk.is_empty():
            kpis: dict[str, Any] = {"in_transit": 0}
        else:
            kpis = {
                "as_of": risk["as_of"].max().isoformat(),  # type: ignore[union-attr]
                "in_transit": risk.height,
                "cargo_value": float(risk["value"].sum()),
                "critical": int((risk["risk_level"] == "critical").sum()),
                "elevated": int((risk["risk_level"] == "elevated").sum()),
                "value_at_risk": float(risk["value_at_risk"].sum()),
                "avg_p_breach": round(float(risk["p_breach"].mean()), 4),  # type: ignore[arg-type]
                "on_time_share": round(
                    float((risk["expected_delay_h"] <= tenant.risk.sla_breach_hours).mean()),  # type: ignore[arg-type]
                    4,
                ),
                "model_version": risk["model_version"][0],
            }
        last_run = _rows(runs.sort("started_at").tail(1))[0] if runs is not None and runs.height else None
        return {
            "kpis": kpis,
            "incidents": {
                "open": sum(1 for d in inc if d["status"] in ("investigating", "awaiting_approval")),
                "awaiting_approval": sum(1 for d in inc if d["status"] == "awaiting_approval"),
                "executed": sum(1 for d in inc if d["status"] == "executed"),
                "total": len(inc),
            },
            "pipeline": {"last_batch": last_run, "bus_messages_per_s": live.messages_per_second()},
            "agents_mode": incidents.mode,
            "currency": tenant.currency,
        }

    # --- shipments ----------------------------------------------------------------------------------

    @app.get("/api/shipments")
    def shipments() -> list[dict[str, Any]]:
        df = cache.get("gold", "shipment_risk")
        if df is None:
            return []
        cols = [
            "shipment_id",
            "mmsi",
            "vessel_name",
            "carrier_id",
            "lane",
            "origin",
            "destination",
            "plant_id",
            "customer_id",
            "sku",
            "quantity",
            "value",
            "promised_arrival",
            "lat",
            "lon",
            "sog_kn",
            "nav_status",
            "progress",
            "remaining_nm",
            "eta_h",
            "slack_h",
            "p_breach",
            "expected_delay_h",
            "value_at_risk",
            "exposure_if_late",
            "stockout_h",
            "delay_stockout_if_late_h",
            "structural_stockout_h",
            "structural_exposure",
            "plant_coverage_h",
            "risk_level",
            "model_version",
            "as_of",
        ]
        rows = _rows(df.select([c for c in cols if c in df.columns]).sort("p_breach", descending=True))
        carriers = {c.id: c.name for c in tenant.carriers}
        for r in rows:
            r["carrier"] = carriers.get(r["carrier_id"], r["carrier_id"])
            r["destination_name"] = ports()[r["destination"]].name
            r["origin_name"] = ports()[r["origin"]].name
            r["sku_name"] = tenant.sku(r["sku"]).name
            r["plant_name"] = tenant.plant(r["plant_id"]).name
        return rows

    @app.get("/api/shipments/{shipment_id}")
    def shipment(shipment_id: str) -> dict[str, Any]:
        df = cache.get("gold", "shipment_risk")
        row = df.filter(pl.col("shipment_id") == shipment_id) if df is not None else None
        if row is None or row.is_empty():
            raise HTTPException(404, "shipment not in transit")
        r = _rows(row)[0]
        r["drivers"] = [
            {**d, "label": FEATURE_LABELS_FR.get(d["feature"], d["feature"]), "value": r.get(d["feature"])}
            for d in json.loads(r["drivers"])
        ]
        r["features"] = [{"feature": f, "label": FEATURE_LABELS_FR[f], "value": r[f]} for f in FEATURES]
        hist = lake.scan("gold", "risk_history")
        r["history"] = []
        if hist is not None:
            h = (
                hist.filter(pl.col("shipment_id") == shipment_id)
                .select("as_of", "p_breach", "expected_delay_h")
                .sort("as_of")
                .collect()
            )
            if h.height > 240:
                h = h.gather_every(max(1, h.height // 240))
            r["history"] = _rows(h)
        route = routes()[r["lane"]]
        r["route"] = [[lon, lat] for lat, lon in route.points]
        r["sku_name"] = tenant.sku(r["sku"]).name
        r["plant_name"] = tenant.plant(r["plant_id"]).name
        r["destination_name"] = ports()[r["destination"]].name
        r["origin_name"] = ports()[r["origin"]].name
        r["carrier"] = tenant.carrier(r["carrier_id"]).name
        r["incident"] = (incidents.store.open_for(shipment_id) or {}).get("id")
        return r

    # --- map ------------------------------------------------------------------------------------------

    @app.get("/api/vessels")
    def vessels() -> list[dict[str, Any]]:
        pos = dict(live.positions)
        if not pos:
            df = cache.get("silver", "vessel_latest")
            if df is not None and df.height:
                cutoff = df["observed_at"].max() - timedelta(hours=6)  # type: ignore[operator]
                pos = {r["mmsi"]: r for r in _rows(df.filter(pl.col("observed_at") >= cutoff))}
        risk = cache.get("gold", "shipment_risk")
        by_mmsi: dict[str, dict[str, Any]] = {}
        if risk is not None:
            for r in risk.select("mmsi", "shipment_id", "p_breach", "risk_level").iter_rows(named=True):
                cur = by_mmsi.get(r["mmsi"])
                if cur is None or r["p_breach"] > cur["p_breach"]:
                    by_mmsi[r["mmsi"]] = r
        out_rows = []
        for mmsi, p in pos.items():
            hit = by_mmsi.get(mmsi)
            out_rows.append(
                {
                    **{
                        k: p.get(k)
                        for k in (
                            "mmsi",
                            "name",
                            "lat",
                            "lon",
                            "sog_kn",
                            "cog_deg",
                            "nav_status",
                            "destination",
                            "source",
                        )
                    },
                    "tenant": hit is not None,
                    "p_breach": hit["p_breach"] if hit else None,
                    "risk_level": hit["risk_level"] if hit else None,
                    "shipment_id": hit["shipment_id"] if hit else None,
                }
            )
        return out_rows

    @app.get("/api/map/lanes")
    def lanes() -> dict[str, Any]:
        feats = [
            {
                "type": "Feature",
                "properties": {
                    "lane": k,
                    "origin": r.origin,
                    "destination": r.destination,
                    "length_nm": round(r.length_nm),
                },
                "geometry": {"type": "LineString", "coordinates": [[lon, lat] for lat, lon in r.points]},
            }
            for k, r in routes().items()
        ]
        return {"type": "FeatureCollection", "features": feats}

    @app.get("/api/map/weather")
    def weather() -> dict[str, Any]:
        df = cache.get("gold", "weather_cells")
        feats = []
        for r in _rows(df):
            feats.append(
                {
                    "type": "Feature",
                    "properties": {
                        k: r.get(k) for k in ("cell", "wave_height_m", "wind_speed_kn", "source", "storm")
                    },
                    "geometry": {"type": "Polygon", "coordinates": [cell_boundary(r["cell"])]},
                }
            )
        return {"type": "FeatureCollection", "features": feats}

    @app.get("/api/map/ports")
    def port_map() -> list[dict[str, Any]]:
        df = cache.get("gold", "port_status")
        if df is None:
            return [
                {
                    "port": c,
                    "name": p.name,
                    "lat": p.lat,
                    "lon": p.lon,
                    "congestion": 0,
                    "severity": 0,
                    "events": [],
                }
                for c, p in ports().items()
            ]
        rows = _rows(df)
        for r in rows:
            r["events"] = json.loads(r["events"])
        return rows

    @app.get("/api/map/sites")
    def sites() -> list[dict[str, Any]]:
        inv = cache.get("gold", "inventory_coverage")
        min_cov: dict[str, float] = {}
        if inv is not None:
            for r in inv.filter(pl.col("coverage_h").is_not_null()).iter_rows(named=True):
                min_cov[r["site_id"]] = min(min_cov.get(r["site_id"], 1e9), r["coverage_h"])
        return [
            {
                "id": x.id,
                "name": x.name,
                "lat": x.lat,
                "lon": x.lon,
                "kind": "plant" if x.id.startswith("PLT") else "warehouse",
                "min_coverage_h": min_cov.get(x.id),
            }
            for x in tenant.sites()
        ]

    @app.get("/api/events")
    def events() -> list[dict[str, Any]]:
        df = cache.get("silver", "geo_events")
        risk = cache.get("gold", "shipment_risk")
        as_of = risk["as_of"].max() if risk is not None and risk.height else datetime.now(UTC)
        if df is None:
            return []
        return _rows(df.filter(pl.col("expires_at") > as_of).sort("observed_at", descending=True))

    # --- inventory -------------------------------------------------------------------------------------

    @app.get("/api/inventory")
    def inventory() -> list[dict[str, Any]]:
        rows = _rows(cache.get("gold", "inventory_coverage"))
        names = {x.id: x.name for x in tenant.sites()}
        for r in rows:
            r["site_name"] = names.get(r["site_id"], r["site_id"])
            r["sku_name"] = tenant.sku(r["sku"]).name
        return sorted(
            rows, key=lambda r: (not r["is_plant"], r["coverage_h"] if r["coverage_h"] is not None else 1e9)
        )

    # --- incidents & agents ------------------------------------------------------------------------------

    @app.get("/api/incidents")
    def list_incidents() -> list[dict[str, Any]]:
        return [_summary(d) for d in incidents.store.list(200)]

    @app.get("/api/incidents/{incident_id}")
    def get_incident(incident_id: str) -> dict[str, Any]:
        doc = incidents.store.get(incident_id)
        if doc is None:
            raise HTTPException(404, "incident not found")
        return doc

    @app.post("/api/incidents/{incident_id}/decision")
    async def decide(incident_id: str, body: DecisionRequest) -> dict[str, Any]:
        try:
            return await incidents.decide(incident_id, body.decision, body.approver, body.comment)
        except KeyError:
            raise HTTPException(404, "incident not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/incidents/trigger", status_code=202)
    async def trigger(body: TriggerRequest) -> dict[str, Any]:
        df = cache.get("gold", "shipment_risk")
        row = df.filter(pl.col("shipment_id") == body.shipment_id) if df is not None else None
        if row is None or row.is_empty():
            raise HTTPException(404, "shipment not in transit")
        r = row.row(0, named=True)
        doc = await incidents.handle_alert(
            {
                "shipment_id": body.shipment_id,
                "p_breach": r["p_breach"],
                "expected_delay_h": r["expected_delay_h"],
                "value_at_risk": r["value_at_risk"],
                "as_of": r["as_of"].isoformat(),
                "model_version": r["model_version"],
            },
            manual=True,
        )
        if doc is None:
            raise HTTPException(503, "agents disabled")
        return _summary(doc)

    # --- scenarios ------------------------------------------------------------------------------------------

    @app.post("/api/scenarios", status_code=202)
    async def scenario(body: ScenarioRequest) -> dict[str, Any]:
        import uuid

        if body.port and body.port not in ports():
            raise HTTPException(422, f"unknown port {body.port}")
        sc = Scenario(
            scenario_id=uuid.uuid4().hex[:10],
            kind=body.kind,
            port=body.port,
            lat=body.lat,
            lon=body.lon,
            severity=body.severity,
            duration_h=body.duration_h,
            radius_cells=body.radius_cells,
            requested_at=datetime.now(UTC),
        )
        await bus.publish("control.scenarios", sc)
        return {"scenario_id": sc.scenario_id, "status": "sent"}

    # --- model & monitoring -------------------------------------------------------------------------------

    @app.get("/api/model")
    def model() -> dict[str, Any]:
        base = Path(s.mlflow.fallback_path)
        meta = json.loads((base / "meta.json").read_text()) if (base / "meta.json").exists() else {}
        importance = (
            json.loads((base / "importance.json").read_text()) if (base / "importance.json").exists() else {}
        )
        calibration = (
            json.loads((base / "calibration.json").read_text())
            if (base / "calibration.json").exists()
            else []
        )
        total = sum(importance.values()) or 1.0
        imp = sorted(
            (
                {"feature": k, "label": FEATURE_LABELS_FR.get(k, k), "gain": round(v / total, 4)}
                for k, v in importance.items()
            ),
            key=lambda x: -x["gain"],
        )
        outcomes = cache.get("gold", "shipment_outcomes")
        return {
            "version": meta.get("version", "baseline"),
            "metrics": meta.get("metrics", {}),
            "importance": imp,
            "calibration": calibration,
            "threshold": tenant.risk.alert_threshold,
            "features": FEATURES,
            "mlflow_url": s.mlflow.tracking_uri if s.env == "local" else None,
            "outcomes": _rows(outcomes.tail(50)) if outcomes is not None else [],
        }

    @app.get("/api/model/drift")
    def drift() -> dict[str, Any]:
        p = Path(s.state_dir) / "reports" / "drift-latest.json"
        return json.loads(p.read_text()) if p.exists() else {"status": "none"}

    @app.post("/api/model/drift/run")
    async def run_drift() -> dict[str, Any]:
        from tower.ml.drift import run_drift as compute

        return await asyncio.to_thread(compute, 24.0, s)

    @app.get("/api/model/drift/report", response_class=HTMLResponse)
    def drift_report() -> str:
        p = Path(s.state_dir) / "reports" / "drift-latest.html"
        if not p.exists():
            raise HTTPException(404, "no drift report yet")
        return p.read_text(encoding="utf-8")

    # --- data platform ---------------------------------------------------------------------------------------

    @app.get("/api/pipeline")
    def pipeline() -> dict[str, Any]:
        runs = cache.get("gold", "pipeline_runs")
        dead = cache.get("silver", "dead_letters")
        tables = []
        for layer in ("bronze", "silver", "gold"):
            for t in lake.tables(layer):  # type: ignore[arg-type]
                hist = lake.history(layer, t, limit=1)  # type: ignore[arg-type]
                tables.append(
                    {
                        "layer": layer,
                        "table": t,
                        "version": hist[0].get("version") if hist else None,
                        "operation": hist[0].get("operation") if hist else None,
                        "updated_at": datetime.fromtimestamp(hist[0]["timestamp"] / 1000, UTC).isoformat()
                        if hist and hist[0].get("timestamp")
                        else None,
                    }
                )
        return {
            "runs": _rows(runs.sort("started_at").tail(60)) if runs is not None else [],
            "tables": tables,
            "dead_letters": _rows(dead.sort("received_at", descending=True).head(20))
            if dead is not None
            else [],
            "dead_letter_total": dead.height if dead is not None else 0,
            "bus_messages_per_s": live.messages_per_second(),
            "contracts": [
                "ais.positions",
                "weather.observations",
                "geo.events",
                "erp.cdc",
                "control.scenarios",
                "erp.commands",
            ],
        }

    # --- live stream --------------------------------------------------------------------------------------------

    @app.get("/api/stream")
    async def stream(request: Request) -> EventSourceResponse:
        q = out.subscribe()

        async def gen() -> AsyncIterator[dict[str, str]]:
            try:
                yield {
                    "event": "hello",
                    "data": json.dumps({"version": __version__, "agents_mode": incidents.mode}),
                }
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event, data = await asyncio.wait_for(q.get(), timeout=15)
                        yield {"event": event, "data": data}
                    except TimeoutError:
                        yield {"event": "ping", "data": "{}"}
            finally:
                out.unsubscribe(q)

        return EventSourceResponse(gen())

    return app
