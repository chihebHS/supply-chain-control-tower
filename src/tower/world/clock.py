"""Accelerated simulation clock: the demo compresses a 30-day voyage into hours.

With ``acceleration = 1`` it is the wall clock, which is what a production deployment uses.
External observations (weather, news) are stamped on this clock when they enter the bus.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta


class SimClock:
    def __init__(self, acceleration: float = 1.0, start: datetime | None = None) -> None:
        self.acceleration = acceleration
        self.start = start or datetime.now(UTC)
        self._t0 = time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=(time.monotonic() - self._t0) * self.acceleration)

    def sim_hours(self, real_seconds: float) -> float:
        return real_seconds * self.acceleration / 3600.0
