"""What the source systems know about the sea and the ports right now: the latest weather
per H3 cell and the active disruption events. The simulator reads it to move vessels."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import h3

from tower.contracts.models import GeoEvent, WeatherObservation


@dataclass
class Conditions:
    weather: dict[str, WeatherObservation] = field(default_factory=dict)
    overrides: dict[str, WeatherObservation] = field(default_factory=dict)  # scenarios
    events: dict[str, GeoEvent] = field(default_factory=dict)

    def update_weather(self, obs: WeatherObservation) -> None:
        target = self.overrides if obs.source == "scenario" else self.weather
        target[obs.cell] = obs

    def add_event(self, event: GeoEvent) -> None:
        self.events[event.event_id] = event

    def sea_state(self, cell: str, now: datetime) -> tuple[float, float]:
        o = self.overrides.get(cell)
        if o is not None and o.valid_until > now:
            return o.wave_height_m, o.wind_speed_kn
        w = self.weather.get(cell)
        if w is None:
            return 1.2, 12.0  # calm default when a cell has no observation yet
        return w.wave_height_m, w.wind_speed_kn

    def active_events(self, now: datetime) -> list[GeoEvent]:
        expired = [k for k, e in self.events.items() if e.expires_at <= now]
        for k in expired:
            del self.events[k]
        return list(self.events.values())

    def port_severity(self, locode: str, now: datetime) -> int:
        sev = [
            e.severity
            for e in self.active_events(now)
            if e.port == locode and e.kind in ("strike", "closure", "blockade", "congestion")
        ]
        return max(sev, default=0)

    def closure_at(self, cell: str, now: datetime) -> GeoEvent | None:
        for e in self.active_events(now):
            if (
                e.kind in ("closure", "blockade")
                and e.cell is not None
                and (e.cell == cell or _within(e.cell, cell, 1))
            ):
                return e
        return None


def _within(a: str, b: str, k: int) -> bool:
    try:
        return bool(h3.grid_distance(a, b) <= k)
    except Exception:  # too far apart for a grid distance
        return False
