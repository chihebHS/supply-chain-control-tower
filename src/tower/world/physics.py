"""Shared delay physics.

Used by the live simulator (how fast a vessel actually sails, how long it waits at a port)
and by the generator of the historical training set, so the model learns the same
mechanics it is scored against. The curves are simplified but have the right shape:
involuntary speed loss grows with wave height and head wind, strikes and closures add
waiting time, congestion adds queueing time.
"""

from __future__ import annotations

import random

STORM_WAVE_M = 4.0
STORM_WIND_KN = 34.0  # gale force
SCHEDULE_BUFFER_H = 18.0
UNLOADING_H = 12.0

STRIKE_WAIT_H = {0: 0.0, 1: 8.0, 2: 30.0, 3: 66.0}
CLOSURE_WAIT_H = {0: 0.0, 1: 24.0, 2: 60.0, 3: 110.0}
QUEUE_H_PER_VESSEL = 1.1


def speed_factor(wave_m: float, wind_kn: float) -> float:
    """Fraction of service speed a vessel keeps in this sea state."""
    loss = 0.0
    if wave_m > 2.5:
        loss += 0.065 * (wave_m - 2.5)
    if wind_kn > 25:
        loss += 0.007 * (wind_kn - 25)
    return max(0.35, 1.0 - loss)


def is_storm(wave_m: float, wind_kn: float) -> bool:
    return wave_m >= STORM_WAVE_M or wind_kn >= STORM_WIND_KN


def port_wait_hours(strike_severity: int, congestion: int, rng: random.Random) -> float:
    base = STRIKE_WAIT_H[strike_severity] * rng.uniform(0.75, 1.25)
    return base + congestion * QUEUE_H_PER_VESSEL * rng.uniform(0.6, 1.4)


def closure_wait_hours(severity: int, rng: random.Random) -> float:
    return CLOSURE_WAIT_H[severity] * rng.uniform(0.8, 1.2)


def carrier_pace(reliability: float, rng: random.Random) -> float:
    """Average fraction of the planned speed a carrier actually achieves."""
    return min(1.03, max(0.94, rng.gauss(1.0 - (1.0 - reliability) * 0.15, 0.012)))
