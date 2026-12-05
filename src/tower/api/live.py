"""Live state of the API process and its fan-out to browsers (Server-Sent Events).

Consumes the bus (positions, risk scores, events, dead letters) with a per-instance
consumer group, keeps the latest view in memory, and pushes compact updates to every
connected browser. Positions are batched every two seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections import deque
from typing import Any

from tower.bus.kafka import KafkaBus

log = logging.getLogger(__name__)

POSITION_FLUSH_S = 2.0


class Broadcaster:
    def __init__(self) -> None:
        self._clients: set[asyncio.Queue[tuple[str, str]]] = set()

    def subscribe(self) -> asyncio.Queue[tuple[str, str]]:
        q: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=500)
        self._clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, str]]) -> None:
        self._clients.discard(q)

    def send(self, event: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, default=str, separators=(",", ":"))
        for q in list(self._clients):
            try:
                q.put_nowait((event, payload))
            except asyncio.QueueFull:  # slow client: drop the oldest update
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
                q.put_nowait((event, payload))

    @property
    def clients(self) -> int:
        return len(self._clients)


class LiveState:
    def __init__(self, bus: KafkaBus, broadcaster: Broadcaster) -> None:
        self.bus = bus
        self.out = broadcaster
        self.positions: dict[str, dict[str, Any]] = {}
        self.scores: dict[str, Any] = {"items": []}
        self.events: dict[str, dict[str, Any]] = {}
        self.dead_letters: deque[dict[str, Any]] = deque(maxlen=50)
        self.throughput: deque[tuple[float, int]] = deque(maxlen=120)
        self._pending: dict[str, dict[str, Any]] = {}
        self._count = 0

    async def run(self) -> None:
        consumer = self.bus.consumer(
            ["ais.positions", "risk.scores", "geo.events", "dlq"],
            group=f"tower-api-{uuid.uuid4().hex[:6]}",
            from_beginning=False,
        )
        await consumer.start()
        flusher = asyncio.create_task(self._flush_loop())
        try:
            async for msg in consumer:
                topic = self.bus.logical(msg.topic)
                v = msg.value
                self._count += 1
                if topic == "ais.positions":
                    slim = {
                        k: v.get(k)
                        for k in (
                            "mmsi",
                            "name",
                            "lat",
                            "lon",
                            "sog_kn",
                            "cog_deg",
                            "nav_status",
                            "destination",
                            "observed_at",
                            "source",
                        )
                    }
                    self.positions[v["mmsi"]] = slim
                    self._pending[v["mmsi"]] = slim
                elif topic == "risk.scores":
                    self.scores = v
                    self.out.send("scores", v)
                elif topic == "geo.events":
                    self.events[v["event_id"]] = v
                    self.out.send("event", v)
                elif topic == "dlq":
                    self.dead_letters.appendleft(v)
                    self.out.send(
                        "dead_letter",
                        {
                            "topic": v.get("topic"),
                            "error": v.get("error", "")[:200],
                            "received_at": v.get("received_at"),
                        },
                    )
        finally:
            flusher.cancel()
            await consumer.stop()

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(POSITION_FLUSH_S)
            self.throughput.append((time.time(), self._count))
            self._count = 0
            if self._pending:
                batch, self._pending = list(self._pending.values()), {}
                self.out.send("positions", {"items": batch})

    def messages_per_second(self) -> float:
        if not self.throughput:
            return 0.0
        recent = list(self.throughput)[-15:]
        return round(sum(c for _, c in recent) / (len(recent) * POSITION_FLUSH_S), 1)
