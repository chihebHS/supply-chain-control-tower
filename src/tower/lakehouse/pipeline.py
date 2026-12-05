"""Micro-batch pipeline (``tower pipeline``): bus -> Bronze -> Silver -> Gold -> scores.

Each batch drains what arrived since the last one, writes the three layers, scores every
in-transit shipment with the champion model, publishes the scores (live map) and the new
critical alerts (agent team), then commits the consumer offsets: a batch that fails is
re-read, and the Silver MERGE makes replays idempotent.

``--once`` runs a single batch and exits: the shape of an Azure Container Apps Job
triggered on a schedule (scale to zero between batches).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import polars as pl

from tower.bus.kafka import RAW_TOPICS, KafkaBus, drain, wait_for_broker
from tower.config import Settings, get_settings
from tower.lakehouse.bronze import write_bronze
from tower.lakehouse.gold import build_gold
from tower.lakehouse.silver import write_silver
from tower.lakehouse.storage import Lake
from tower.ml.model import ChampionModel, load_champion
from tower.tenant import get_tenant

log = logging.getLogger(__name__)

MODEL_REFRESH_S = 300.0


class Pipeline:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.lake = Lake(self.s)
        self.tenant = get_tenant()
        self.bus = KafkaBus(self.s)
        self.model: ChampionModel = load_champion(self.s)
        self._model_loaded_at = time.monotonic()
        self._critical: set[str] = set()

    async def run(self, once: bool = False) -> None:
        if self.s.env == "local":
            await wait_for_broker(self.s)
        await self.bus.start()
        consumer = self.bus.consumer([*RAW_TOPICS, "dlq"], group=self.s.bus.consumer_group)
        await consumer.start()
        log.info("pipeline started (model %s from %s)", self.model.version, self.model.source)
        try:
            while True:
                started = time.monotonic()
                records = await drain(consumer, self.bus, self.s.pipeline.max_batch_s)
                if records:
                    stats = await self.process(records)
                    await consumer.commit()
                    log.info("batch: %s", stats)
                if once:
                    return
                if time.monotonic() - self._model_loaded_at > MODEL_REFRESH_S:
                    self.model = await asyncio.to_thread(load_champion, self.s)
                    self._model_loaded_at = time.monotonic()
                await asyncio.sleep(max(0.0, self.s.pipeline.interval_s - (time.monotonic() - started)))
        finally:
            await consumer.stop()
            await self.bus.stop()

    async def process(self, records: list[Any]) -> dict[str, Any]:
        batch_id = uuid.uuid4().hex[:12]
        t0 = time.monotonic()
        started_at = datetime.now(UTC)
        bronze = await asyncio.to_thread(write_bronze, self.lake, records, batch_id)
        silver = await asyncio.to_thread(write_silver, self.lake, records)
        gold = await asyncio.to_thread(build_gold, self.lake, self.tenant, self.model, silver.pop("arrivals"))
        await self._publish_scores()
        duration_ms = int((time.monotonic() - t0) * 1000)
        run = {
            "batch_id": batch_id,
            "started_at": started_at,
            "duration_ms": duration_ms,
            "records": len(records),
            "positions": bronze.get("ais.positions", 0),
            "weather": bronze.get("weather.observations", 0),
            "events": bronze.get("geo.events", 0),
            "cdc": bronze.get("erp.cdc", 0),
            "dead_letters": silver.get("dead_letters", 0),
            "scored": gold.get("scored", 0),
            "critical": gold.get("critical", 0),
            "outcomes": gold.get("outcomes", 0),
            "model_version": self.model.version,
        }
        await asyncio.to_thread(self.lake.append, "gold", "pipeline_runs", pl.DataFrame([run]))
        return {k: v for k, v in run.items() if k not in ("started_at",)}

    async def _publish_scores(self) -> None:
        df = self.lake.read("gold", "shipment_risk")
        if df is None or df.is_empty():
            return
        as_of = df["as_of"].max()
        items = [
            {
                "shipment_id": r["shipment_id"],
                "mmsi": r["mmsi"],
                "p_breach": r["p_breach"],
                "risk_level": r["risk_level"],
                "expected_delay_h": r["expected_delay_h"],
                "value_at_risk": r["value_at_risk"],
            }
            for r in df.iter_rows(named=True)
        ]
        stamp = as_of.isoformat()  # type: ignore[union-attr]
        await self.bus.publish_raw(
            "risk.scores", {"as_of": stamp, "model_version": self.model.version, "items": items}
        )
        critical = df.filter(pl.col("risk_level") == "critical")
        now_critical = set(critical["shipment_id"].to_list())
        for r in critical.filter(~pl.col("shipment_id").is_in(self._critical)).iter_rows(named=True):
            await self.bus.publish_raw(
                "risk.alerts",
                {
                    "shipment_id": r["shipment_id"],
                    "p_breach": r["p_breach"],
                    "expected_delay_h": r["expected_delay_h"],
                    "value_at_risk": r["value_at_risk"],
                    "as_of": r["as_of"].isoformat(),
                    "model_version": self.model.version,
                },
                key=r["shipment_id"],
            )
        self._critical = now_critical
