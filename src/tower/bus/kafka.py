"""Event bus over the Kafka protocol.

Locally the broker is Redpanda; in Azure it is Event Hubs through its Kafka endpoint
(SASL_SSL, user ``$ConnectionString``). The code is the same, only settings change.
Every publish goes through the data contract of its topic: a message that fails
validation is diverted to ``dlq`` with the reason instead of reaching consumers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import ssl
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError
from pydantic import BaseModel

from tower.config import Settings, get_settings
from tower.contracts import validate_message

log = logging.getLogger(__name__)

RAW_TOPICS = ["ais.positions", "weather.observations", "geo.events", "erp.cdc"]
CONTROL_TOPICS = ["control.scenarios", "erp.commands"]
OUTPUT_TOPICS = ["risk.scores", "risk.alerts", "dlq"]
ALL_TOPICS = RAW_TOPICS + CONTROL_TOPICS + OUTPUT_TOPICS


@dataclass(frozen=True)
class Record:
    topic: str  # logical name, without prefix
    key: str | None
    value: dict[str, Any]
    timestamp_ms: int


class Bus(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def publish(
        self, topic: str, payload: BaseModel | dict[str, Any], key: str | None = None
    ) -> bool: ...
    async def publish_raw(self, topic: str, value: dict[str, Any], key: str | None = None) -> None: ...


def _dump(payload: BaseModel | dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload, BaseModel):
        return payload.model_dump(mode="json")
    return payload


class KafkaBus:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self._producer: AIOKafkaProducer | None = None
        self.stats: dict[str, int] = defaultdict(int)

    def _common(self) -> dict[str, Any]:
        b = self.s.bus
        cfg: dict[str, Any] = {"bootstrap_servers": b.bootstrap_servers}
        if b.security_protocol == "SASL_SSL":
            cfg |= {
                "security_protocol": "SASL_SSL",
                "sasl_mechanism": "PLAIN",
                "sasl_plain_username": b.sasl_username or "$ConnectionString",
                "sasl_plain_password": b.sasl_password.get_secret_value() if b.sasl_password else "",
                "ssl_context": ssl.create_default_context(),
            }
        return cfg

    async def start(self) -> None:
        self._producer = AIOKafkaProducer(
            **self._common(),
            value_serializer=lambda v: json.dumps(v, separators=(",", ":")).encode(),
            key_serializer=lambda k: k.encode() if k else None,
            linger_ms=50,
            compression_type="gzip",
            acks="all",
            enable_idempotence=True,
        )
        await self._producer.start()

    async def stop(self) -> None:
        if self._producer:
            await self._producer.stop()

    async def publish(self, topic: str, payload: BaseModel | dict[str, Any], key: str | None = None) -> bool:
        """Validate against the topic contract, then publish; invalid -> dead-letter topic."""
        value = _dump(payload)
        outcome = validate_message(topic, value)
        if outcome.dead_letter is not None:
            self.stats[f"dlq:{topic}"] += 1
            log.warning("contract violation on %s: %s", topic, outcome.dead_letter.error[:200])
            await self.publish_raw("dlq", outcome.dead_letter.model_dump(mode="json"), key=topic)
            return False
        await self.publish_raw(topic, value, key)
        return True

    async def publish_raw(self, topic: str, value: dict[str, Any], key: str | None = None) -> None:
        if self._producer is None:
            raise RuntimeError("bus not started")
        await self._producer.send(self.s.topic(topic), value=value, key=key)
        self.stats[topic] += 1

    def consumer(self, topics: Iterable[str], group: str, from_beginning: bool = True) -> AIOKafkaConsumer:
        return AIOKafkaConsumer(
            *[self.s.topic(t) for t in topics],
            **self._common(),
            group_id=group,
            enable_auto_commit=False,
            auto_offset_reset="earliest" if from_beginning else "latest",
            value_deserializer=lambda v: json.loads(v.decode()),
            key_deserializer=lambda k: k.decode() if k else None,
            max_poll_records=5000,
        )

    async def skip_to_end(self, topics: Iterable[str], group: str) -> int:
        """Commit the end of each topic for ``group``, so its next run ignores every message
        published so far. Used after a reset: old messages belong to the previous world.
        The group's consumers must be stopped. Returns the number of partitions moved."""
        admin = AIOKafkaAdminClient(**self._common())
        await admin.start()
        try:
            described = await admin.describe_topics([self.s.topic(t) for t in topics])
        finally:
            await admin.close()
        tps = [
            TopicPartition(d["topic"], part["partition"])
            for d in described
            if not d.get("error_code")
            for part in d["partitions"]
        ]
        if not tps:
            return 0
        consumer = AIOKafkaConsumer(**self._common(), group_id=group, enable_auto_commit=False)
        await consumer.start()
        try:
            consumer.assign(tps)
            ends = await consumer.end_offsets(tps)
            await consumer.commit({tp: ends[tp] for tp in tps})
            return len(tps)
        finally:
            await consumer.stop()

    def logical(self, topic: str) -> str:
        prefix = self.s.bus.topic_prefix
        return topic[len(prefix) :] if topic.startswith(prefix) else topic


async def drain(consumer: AIOKafkaConsumer, bus: KafkaBus, max_seconds: float) -> list[Record]:
    """Read everything available for up to ``max_seconds`` (one micro-batch)."""
    out: list[Record] = []
    deadline = time.monotonic() + max_seconds
    while time.monotonic() < deadline:
        batch = await consumer.getmany(timeout_ms=500, max_records=5000)
        if not batch:
            if out:
                break
            continue
        for tp, msgs in batch.items():
            topic = bus.logical(tp.topic)
            out.extend(Record(topic, m.key, m.value, m.timestamp) for m in msgs)
    return out


async def ensure_topics(settings: Settings | None = None, partitions: int = 3) -> list[str]:
    """Create the topics on a local broker. In Azure, Terraform creates the event hubs."""
    s = settings or get_settings()
    admin = AIOKafkaAdminClient(bootstrap_servers=s.bus.bootstrap_servers)
    await admin.start()
    created = []
    try:
        existing = set(await admin.list_topics())
        new = [
            NewTopic(s.topic(t), num_partitions=partitions, replication_factor=1)
            for t in ALL_TOPICS
            if s.topic(t) not in existing
        ]
        if new:
            with contextlib.suppress(TopicAlreadyExistsError):
                await admin.create_topics(new)
            created = [t.name for t in new]
    finally:
        await admin.close()
    return created


async def wait_for_broker(settings: Settings | None = None, timeout_s: float = 60.0) -> None:
    s = settings or get_settings()
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            await ensure_topics(s)
            return
        except Exception as exc:
            if time.monotonic() > deadline:
                raise RuntimeError(f"broker {s.bus.bootstrap_servers} unreachable: {exc}") from exc
            log.info("waiting for broker %s ...", s.bus.bootstrap_servers)
            await asyncio.sleep(2)
