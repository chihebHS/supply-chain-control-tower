"""Historical training set.

A new tenant has no labelled history on day one, and the demo tenant is fictitious, so the
training set is generated from the same delay physics the live simulator runs on
(``tower.world.physics``) and the same feature definition the Gold layer computes
(``tower.features``). Each row is an in-transit snapshot; the label says whether the
shipment eventually arrived more than ``sla_breach_hours`` after its promised date.

Once a tenant runs in production, ``gold.shipment_outcomes`` accumulates real labelled
snapshots and replaces this generator (see ``tower train --source outcomes``).
"""

from __future__ import annotations

import math
import random

import numpy as np
import polars as pl

from tower.features import FEATURES, LOOKAHEAD_H, build_features
from tower.geo import routes
from tower.world import physics

CELL_CROSSING_NM = 100.0


def generate(n: int, seed: int = 42, sla_breach_hours: float = 24.0, drift: float = 0.0) -> pl.DataFrame:
    """``drift`` > 0 shifts the world (rougher seas, more strikes) to test drift detection."""
    rng = random.Random(seed)
    lengths = [r.length_nm for r in routes().values()]
    reliabilities = [0.93, 0.88, 0.81, 0.90]
    rows = []
    for _ in range(n):
        length = rng.choice(lengths)
        progress = rng.uniform(0.0, 1.0)
        remaining = length * (1 - progress)
        service = rng.uniform(15.0, 18.5)
        reliability = rng.choice(reliabilities)
        pace = physics.carrier_pace(reliability, rng)

        planned_total = length / service
        past_disruption = rng.uniform(10, 60) * progress if rng.random() < 0.10 else 0.0
        elapsed = length * progress / (service * pace) + rng.gauss(0, 6) * progress + past_disruption
        hours_to_promise = planned_total + physics.SCHEDULE_BUFFER_H - elapsed

        wave_now = min(12.0, rng.lognormvariate(0.25 + drift * 0.4, 0.55))
        wind_now = min(70.0, max(0.0, rng.gauss(14 + drift * 6, 7) + 4 * max(0.0, wave_now - 2.5)))
        stormy = rng.random() < 0.16 + drift * 0.15
        storm_cells = rng.randint(1, 6) if stormy else 0
        wave_ahead = rng.uniform(4.0, 9.5) if stormy else max(wave_now, rng.uniform(0.5, 3.9))
        wind_ahead = rng.uniform(34, 65) if stormy else max(wind_now, rng.uniform(8, 33))

        u = rng.random()
        strike_p = 0.05 + drift * 0.05
        severity = 3 if u < strike_p else 2 if u < 2 * strike_p else 1 if u < 3 * strike_p else 0
        congestion = int(np.random.default_rng(rng.randint(0, 2**31)).poisson(0.8 + 4.5 * severity))
        blocked = rng.random() < 0.03
        waiting = blocked and rng.random() < 0.5

        sf_now = physics.speed_factor(wave_now, wind_now)
        avg_sog = service * pace * sf_now * rng.uniform(0.97, 1.03)
        if waiting:
            avg_sog = rng.uniform(0.3, 6.0)
        if remaining < 3 and rng.random() < 0.5:
            avg_sog = rng.uniform(0.0, 1.0)  # already at anchorage

        # What actually happens next (the label).
        cruise = service * pace * rng.uniform(0.97, 1.03)
        future = remaining / cruise
        crossing = min(storm_cells, int(cruise * LOOKAHEAD_H / CELL_CROSSING_NM) + 1)
        sf_ahead = physics.speed_factor(wave_ahead, wind_ahead)
        future += crossing * CELL_CROSSING_NM / cruise * (1 / sf_ahead - 1) * rng.uniform(0.3, 1.0)
        port_wait = physics.port_wait_hours(severity, congestion, rng)
        eta = remaining / max(avg_sog, 4.0)
        # A strike or a queue seen today fades with the time left before arrival: a 4-day
        # strike does not delay a vessel arriving in 3 weeks.
        future += port_wait * math.exp(-max(0.0, eta - 24.0) / 96.0) * rng.uniform(0.6, 1.2)
        if blocked:
            future += physics.closure_wait_hours(3, rng)
        future += rng.gauss(0, 3 + 0.02 * eta)
        delay = future - hours_to_promise

        f = build_features(
            remaining_nm=remaining,
            route_length_nm=length,
            avg_sog_kn=avg_sog,
            hours_to_promise=hours_to_promise,
            wave_now_m=wave_now,
            wind_now_kn=wind_now,
            wave_ahead_max_m=wave_ahead,
            wind_ahead_max_kn=wind_ahead,
            storm_cells_ahead=storm_cells,
            dest_severity=severity,
            dest_congestion=congestion,
            route_blocked=blocked,
            carrier_reliability=reliability,
        )
        rows.append({**f.as_dict(), "delay_h": round(delay, 2), "breach": int(delay > sla_breach_hours)})
    return pl.DataFrame(rows).select([*FEATURES, "delay_h", "breach"])
