"""AISStream.io connector (free API key): live AIS positions of third-party vessels.

They are market context: congestion near the destination ports and the traffic shown on
the map. Cargo and tanker types only, throttled to one report per vessel per minute.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime

import websockets

from tower.contracts.models import VesselPosition

log = logging.getLogger(__name__)

URL = "wss://stream.aisstream.io/v0/stream"
_NAV = {0: "under_way", 8: "under_way", 1: "at_anchor", 5: "moored"}


async def stream_positions(
    api_key: str,
    boxes: list[list[list[float]]],
    clock: Callable[[], datetime],
    throttle_s: float = 60.0,
) -> AsyncIterator[VesselPosition]:
    """Yields positions forever, reconnecting with backoff. Stamped on ``clock``."""
    last_seen: dict[str, float] = {}
    cargo: dict[str, bool] = {}
    backoff = 2.0
    while True:
        try:
            async with websockets.connect(URL, open_timeout=20, ping_interval=20) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "APIKey": api_key,
                            "BoundingBoxes": boxes,
                            "FilterMessageTypes": ["PositionReport", "ShipStaticData"],
                        }
                    )
                )
                backoff = 2.0
                async for raw in ws:
                    msg = json.loads(raw)
                    meta = msg.get("MetaData", {})
                    mmsi = str(meta.get("MMSI", ""))
                    if len(mmsi) != 9:
                        continue
                    body = msg.get("Message", {})
                    if msg.get("MessageType") == "ShipStaticData":
                        t = body.get("ShipStaticData", {}).get("Type", 0)
                        cargo[mmsi] = 70 <= int(t) <= 89
                        continue
                    if cargo.get(mmsi) is False:
                        continue
                    now = time.monotonic()
                    if now - last_seen.get(mmsi, 0.0) < throttle_s:
                        continue
                    last_seen[mmsi] = now
                    pr = body.get("PositionReport", {})
                    try:
                        yield VesselPosition(
                            mmsi=mmsi,
                            name=(meta.get("ShipName") or "UNKNOWN").strip()[:64] or "UNKNOWN",
                            lat=float(pr["Latitude"]),
                            lon=float(pr["Longitude"]),
                            sog_kn=min(40.0, max(0.0, float(pr.get("Sog", 0.0)))),
                            cog_deg=float(pr.get("Cog", 0.0)) % 360.0,
                            nav_status=_NAV.get(int(pr.get("NavigationalStatus", 15)), "unknown"),  # type: ignore[arg-type]
                            observed_at=clock(),
                            source="aisstream",
                        )
                    except (KeyError, ValueError):
                        continue
        except (OSError, websockets.WebSocketException) as exc:
            log.warning("aisstream disconnected (%s); retrying in %.0fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 120.0)
