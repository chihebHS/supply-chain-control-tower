from __future__ import annotations

import random

import h3
import pytest

from tower.geo import all_weather_cells, haversine_nm, ports, routes, weather_cell_of
from tower.world import physics


def test_haversine_known_distance() -> None:
    # Rotterdam to Hamburg: about 435 km, 235 nautical miles, as the crow flies.
    rtm, ham = ports()["NLRTM"], ports()["DEHAM"]
    assert 225 < haversine_nm(rtm.lat, rtm.lon, ham.lat, ham.lon) < 245


@pytest.mark.parametrize("lane", list(routes()))
def test_routes_start_and_end_at_their_ports(lane: str) -> None:
    route = routes()[lane]
    origin, dest = ports()[route.origin], ports()[route.destination]
    lat0, lon0, _ = route.position_at(0)
    lat1, lon1, _ = route.position_at(route.length_nm)
    assert haversine_nm(lat0, lon0, origin.lat, origin.lon) < 60
    assert haversine_nm(lat1, lon1, dest.lat, dest.lon) < 60


def test_projection_inverts_position() -> None:
    route = routes()["CNSHA-NLRTM"]
    for d in (500.0, 4000.0, 9000.0):
        lat, lon, _ = route.position_at(d)
        assert abs(route.project(lat, lon) - d) < 25


def test_shanghai_rotterdam_goes_through_suez() -> None:
    assert 10_000 < routes()["CNSHA-NLRTM"].length_nm < 11_000


def test_weather_cells_cover_the_lanes() -> None:
    cells = set(all_weather_cells())
    route = routes()["CNSHA-NLRTM"]
    lat, lon, _ = route.position_at(route.length_nm / 2)
    assert weather_cell_of(lat, lon) in cells
    assert all(h3.get_resolution(c) == 2 for c in cells)


def test_speed_factor_degrades_with_sea_state() -> None:
    assert physics.speed_factor(1.0, 10) == 1.0
    assert physics.speed_factor(5.0, 40) < physics.speed_factor(3.0, 30) < 1.0
    assert physics.speed_factor(30.0, 120) == 0.35  # floor: vessels heave to, they do not stop


def test_storm_thresholds() -> None:
    assert physics.is_storm(4.0, 10)
    assert physics.is_storm(1.0, 34)
    assert not physics.is_storm(3.9, 33)


def test_strike_increases_port_wait() -> None:
    calm = [physics.port_wait_hours(0, 2, random.Random(i)) for i in range(50)]
    strike = [physics.port_wait_hours(3, 2, random.Random(i)) for i in range(50)]
    assert min(strike) > max(calm)


def test_carrier_pace_is_bounded() -> None:
    rng = random.Random(1)
    paces = [physics.carrier_pace(0.8, rng) for _ in range(500)]
    assert all(0.94 <= p <= 1.03 for p in paces)
    reliable = sum(physics.carrier_pace(0.97, random.Random(i)) for i in range(200))
    unreliable = sum(physics.carrier_pace(0.85, random.Random(i)) for i in range(200))
    assert reliable > unreliable
