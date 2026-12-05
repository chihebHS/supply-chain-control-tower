"""The carriers' vessels of the demo tenant.

In production these positions come from AIS (AISStream.io, by MMSI) or from the carriers'
tracking APIs. For the demo, each vessel sails its lane under the shared physics: it slows
down in heavy seas, waits before a closed canal, queues at a port on strike, and unloads.
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from tower.contracts.models import VesselPosition
from tower.geo import Route, ports, routes, weather_cell_of
from tower.tenant import Tenant
from tower.world import physics
from tower.world.conditions import Conditions

_PREFIXES = ["Atlas", "Boreal", "Meridian", "Capstan", "Nordic", "Aurora", "Vega", "Orion"]
_SUFFIXES = ["Pioneer", "Horizon", "Spirit", "Venture", "Trader", "Express", "Star", "Bridge"]


@dataclass
class Vessel:
    mmsi: str
    name: str
    route: Route
    carrier_id: str
    service_speed_kn: float
    pace: float
    distance_nm: float
    departed_at: datetime
    promised_arrival: datetime
    state: str = "under_way"  # under_way | waiting_closure | at_anchor | moored | gone
    wait_until: datetime | None = None
    sog_kn: float = 0.0
    arrived_at: datetime | None = None
    shipment_ids: list[str] = field(default_factory=list)

    @property
    def remaining_nm(self) -> float:
        return max(0.0, self.route.length_nm - self.distance_nm)


@dataclass
class FleetEvent:
    kind: str  # spawned | arrived | departed_port
    vessel: Vessel
    at: datetime


class Fleet:
    def __init__(self, tenant: Tenant, size: int, rng: random.Random) -> None:
        self.tenant = tenant
        self.rng = rng
        self.size = size
        self.vessels: dict[str, Vessel] = {}
        self._lane_weights = [(s.lane, 1.0) for s in tenant.supply]
        self._mmsi_seq = rng.randint(100, 900)

    def _new_mmsi(self) -> str:
        self._mmsi_seq += 1
        # Maritime identification digits of European flags, then a sequence.
        mid = self.rng.choice(["227", "211", "244", "247", "255", "224"])
        return f"{mid}{self._mmsi_seq:06d}"

    def spawn(self, now: datetime, progress: float | None = None) -> Vessel:
        lane = self.rng.choices([w[0] for w in self._lane_weights], [w[1] for w in self._lane_weights])[0]
        route = routes()[lane]
        carrier = self.rng.choice(self.tenant.carriers)
        speed = self.rng.uniform(15.0, 18.5)
        pace = physics.carrier_pace(carrier.reliability, self.rng)
        p = self.rng.uniform(0.02, 0.95) if progress is None else progress
        distance = route.length_nm * p
        planned_h = route.length_nm / speed
        # Elapsed time so far, with the carrier's own pace and a little history noise.
        elapsed_h = distance / (speed * pace) + self.rng.gauss(0, 6) * p
        departed = now - timedelta(hours=max(0.0, elapsed_h))
        promised = departed + timedelta(hours=planned_h + physics.SCHEDULE_BUFFER_H)
        name = f"{self.rng.choice(_PREFIXES)} {self.rng.choice(_SUFFIXES)}"
        v = Vessel(
            mmsi=self._new_mmsi(),
            name=name,
            route=route,
            carrier_id=carrier.id,
            service_speed_kn=speed,
            pace=pace,
            distance_nm=distance,
            departed_at=departed,
            promised_arrival=promised,
        )
        self.vessels[v.mmsi] = v
        return v

    def populate(self, now: datetime) -> list[FleetEvent]:
        return [FleetEvent("spawned", self.spawn(now), now) for _ in range(self.size)]

    def step(self, now: datetime, dt_h: float, cond: Conditions) -> list[FleetEvent]:
        events: list[FleetEvent] = []
        for v in list(self.vessels.values()):
            lat, lon, _ = v.route.position_at(v.distance_nm)
            cell = weather_cell_of(lat, lon)
            if v.state == "under_way":
                closure = cond.closure_at(cell, now)
                if closure is not None:
                    v.state = "waiting_closure"
                    v.wait_until = min(
                        closure.expires_at,
                        now + timedelta(hours=physics.closure_wait_hours(closure.severity, self.rng)),
                    )
                    v.sog_kn = 0.4
                    continue
                wave, wind = cond.sea_state(cell, now)
                v.sog_kn = v.service_speed_kn * v.pace * physics.speed_factor(wave, wind)
                v.sog_kn *= self.rng.uniform(0.97, 1.03)
                v.distance_nm += v.sog_kn * dt_h
                if v.distance_nm >= v.route.length_nm:
                    v.distance_nm = v.route.length_nm
                    dest = v.route.destination
                    severity = cond.port_severity(dest, now)
                    queue = sum(
                        1
                        for o in self.vessels.values()
                        if o.state == "at_anchor" and o.route.destination == dest
                    )
                    wait = physics.port_wait_hours(severity, queue, self.rng)
                    v.state = "at_anchor"
                    v.wait_until = now + timedelta(hours=wait)
                    v.sog_kn = 0.3
            elif v.state == "waiting_closure":
                if v.wait_until is not None and now >= v.wait_until:
                    v.state = "under_way"
                    v.wait_until = None
            elif v.state == "at_anchor":
                if v.wait_until is not None and now >= v.wait_until:
                    v.state = "moored"
                    v.arrived_at = now
                    v.wait_until = now + timedelta(hours=physics.UNLOADING_H)
                    v.sog_kn = 0.0
                    events.append(FleetEvent("arrived", v, now))
            elif v.state == "moored" and v.wait_until is not None and now >= v.wait_until:
                v.state = "gone"
                events.append(FleetEvent("departed_port", v, now))
                del self.vessels[v.mmsi]
                events.append(FleetEvent("spawned", self.spawn(now, progress=0.0), now))
        return events

    def positions(self, now: datetime) -> list[VesselPosition]:
        out = []
        for v in self.vessels.values():
            lat, lon, course = v.route.position_at(v.distance_nm)
            nav = {"under_way": "under_way", "moored": "moored"}.get(v.state, "at_anchor")
            out.append(
                VesselPosition(
                    mmsi=v.mmsi,
                    name=v.name.upper(),
                    lat=round(lat, 5),
                    lon=round(lon, 5),
                    sog_kn=round(max(0.0, v.sog_kn), 2),
                    cog_deg=round(course % 360.0, 1),
                    nav_status=nav,  # type: ignore[arg-type]
                    destination=v.route.destination,
                    observed_at=now,
                    source="carrier-feed",
                )
            )
        return out


def anchorage_traffic(cond: Conditions, now: datetime, rng: random.Random) -> list[VesselPosition]:
    """Third-party vessels waiting off ports under strike, when no live AIS feed is configured.
    They feed the congestion signal and make the anchorage queues visible on the map."""
    out = []
    for code, port in ports().items():
        sev = cond.port_severity(code, now)
        for i in range({0: 0, 1: 4, 2: 9, 3: 16}[sev]):
            r = random.Random(f"{code}-{i}")
            out.append(
                VesselPosition(
                    mmsi=f"9{zlib.crc32(code.encode()) % 100:02d}{i:06d}",
                    name=f"ANCHORAGE {code} {i + 1}",
                    lat=round(port.lat + r.uniform(-0.18, 0.18), 5),
                    lon=round(port.lon + r.uniform(-0.25, 0.25) - 0.15, 5),
                    sog_kn=round(rng.uniform(0.0, 0.6), 2),
                    cog_deg=round(r.uniform(0, 359), 1),
                    nav_status="at_anchor",
                    destination=code,
                    observed_at=now,
                    source="market-sim",
                )
            )
    return out
