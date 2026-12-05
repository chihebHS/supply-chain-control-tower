"""Bronze: the raw messages of each micro-batch, append-only, partitioned by ingestion date.
Nothing is parsed or dropped here; bronze is the replayable record of what arrived."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime

import polars as pl

from tower.bus.kafka import Record
from tower.lakehouse.storage import Lake

BRONZE_TABLE = {
    "ais.positions": "ais_positions",
    "weather.observations": "weather_observations",
    "geo.events": "geo_events",
    "erp.cdc": "erp_cdc",
    "dlq": "dead_letters",
}


def write_bronze(lake: Lake, records: list[Record], batch_id: str) -> dict[str, int]:
    now = datetime.now(UTC)
    by_topic: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        if r.topic in BRONZE_TABLE:
            by_topic[r.topic].append(r)
    counts = {}
    for topic, recs in by_topic.items():
        df = pl.DataFrame(
            {
                "key": [r.key for r in recs],
                "payload": [json.dumps(r.value, separators=(",", ":")) for r in recs],
                "broker_ts": [datetime.fromtimestamp(r.timestamp_ms / 1000, UTC) for r in recs],
                "ingested_at": [now] * len(recs),
                "batch_id": [batch_id] * len(recs),
                "ingest_date": [now.strftime("%Y-%m-%d")] * len(recs),
            },
            schema={
                "key": pl.String,
                "payload": pl.String,
                "broker_ts": pl.Datetime("us", "UTC"),
                "ingested_at": pl.Datetime("us", "UTC"),
                "batch_id": pl.String,
                "ingest_date": pl.String,
            },
        )
        lake.append("bronze", BRONZE_TABLE[topic], df, partition_by=["ingest_date"])
        counts[topic] = len(recs)
    return counts
