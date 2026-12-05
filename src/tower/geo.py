"""Geography: ports, sea lanes and the H3 grid used to join vessels with weather.

H3 resolutions in use:

* ``WEATHER_RES`` (2, ~158 km edge): one weather observation per cell along the lanes.
* ``VESSEL_RES`` (7, ~1.2 km edge): vessel positions; their parent at ``WEATHER_RES`` is
  the weather cell, so the vessel/weather join is a key lookup, not a polygon test.
* ``PORT_RES`` (5, ~8.5 km edge): port approaches; a grid disk around the port cell
  counts the vessels waiting at anchorage (congestion).
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources

import h3
import yaml

WEATHER_RES = 2
PORT_RES = 5
VESSEL_RES = 7
EARTH_RADIUS_NM = 3440.065


@dataclass(frozen=True)
class Port:
    locode: str
    name: str  # display name, in the interface's language
    country: str
    lat: float
    lon: float
    search: str = ""  # name used in English news searches, when it differs

    @property
    def search_name(self) -> str:
        return self.search or self.name.split(" (")[0]

    @property
    def cell(self) -> str:
        return h3.latlng_to_cell(self.lat, self.lon, PORT_RES)


@dataclass
class Route:
    lane_id: str
    origin: str
    destination: str
    points: list[tuple[float, float]]
    cumulative_nm: list[float] = field(default_factory=list)
    # (distance from origin in nm, weather cell) for each weather cell crossed, in order.
    weather_cells: list[tuple[float, str]] = field(default_factory=list)

    @property
    def length_nm(self) -> float:
        return self.cumulative_nm[-1]

    def position_at(self, distance_nm: float) -> tuple[float, float, float]:
        """Latitude, longitude and course (degrees) after ``distance_nm`` from origin."""
        d = min(max(distance_nm, 0.0), self.length_nm)
        cum = self.cumulative_nm
        lo, hi = 0, len(cum) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if cum[mid] <= d:
                lo = mid
            else:
                hi = mid
        seg = cum[hi] - cum[lo]
        t = 0.0 if seg == 0 else (d - cum[lo]) / seg
        (la1, lo1), (la2, lo2) = self.points[lo], self.points[hi]
        lat, lon = interpolate(la1, lo1, la2, lo2, t)
        return lat, lon, bearing(la1, lo1, la2, lo2)

    def project(self, lat: float, lon: float) -> float:
        """Distance from origin of the route point nearest to a position (nm)."""
        best_d, best_along = float("inf"), 0.0
        coslat = math.cos(math.radians(lat))
        for i, ((la1, lo1), (la2, lo2)) in enumerate(zip(self.points, self.points[1:], strict=False)):
            # Local equirectangular projection around the query point.
            ax, ay = (lo1 - lon) * coslat, la1 - lat
            bx, by = (lo2 - lon) * coslat, la2 - lat
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            px, py = ax + t * dx, ay + t * dy
            d = px * px + py * py
            if d < best_d:
                seg_len = self.cumulative_nm[i + 1] - self.cumulative_nm[i]
                best_d, best_along = d, self.cumulative_nm[i] + t * seg_len
        return best_along

    def cells_between(self, start_nm: float, end_nm: float) -> list[str]:
        """Weather cells the vessel will cross between two distances along the route."""
        out: list[str] = []
        prev: str | None = None
        for dist, cell in self.weather_cells:
            if dist < start_nm:
                prev = cell
                continue
            if dist > end_nm:
                break
            out.append(cell)
        if prev is not None and (not out or out[0] != prev):
            out.insert(0, prev)
        return out


def haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_NM * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def interpolate(lat1: float, lon1: float, lat2: float, lon2: float, t: float) -> tuple[float, float]:
    # Linear in lat/lon: legs are short enough that great-circle curvature is invisible.
    return lat1 + (lat2 - lat1) * t, lon1 + (lon2 - lon1) * t


@lru_cache
def _geography() -> dict:  # type: ignore[type-arg]
    text = resources.files("tower.data").joinpath("geography.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)  # type: ignore[no-any-return]


@lru_cache
def ports() -> dict[str, Port]:
    return {
        code: Port(
            locode=code,
            name=p["name"],
            country=p["country"],
            lat=p["lat"],
            lon=p["lon"],
            search=p.get("search", ""),
        )
        for code, p in _geography()["ports"].items()
    }


@lru_cache
def routes() -> dict[str, Route]:
    geo = _geography()
    out: dict[str, Route] = {}
    for lane_id, legs in geo["lanes"].items():
        pts: list[tuple[float, float]] = []
        for leg in legs:
            for lat, lon in geo["legs"][leg]:
                if pts and abs(pts[-1][0] - lat) < 1e-9 and abs(pts[-1][1] - lon) < 1e-9:
                    continue
                pts.append((lat, lon))
        origin, destination = lane_id.split("-")
        route = Route(lane_id=lane_id, origin=origin, destination=destination, points=pts)
        cum = [0.0]
        for (a, b), (c, d) in itertools.pairwise(pts):
            cum.append(cum[-1] + haversine_nm(a, b, c, d))
        route.cumulative_nm = cum
        route.weather_cells = _sample_cells(route)
        out[lane_id] = route
    return out


def _sample_cells(route: Route, step_nm: float = 20.0) -> list[tuple[float, str]]:
    cells: list[tuple[float, str]] = []
    d = 0.0
    while d <= route.length_nm:
        lat, lon, _ = route.position_at(d)
        cell = h3.latlng_to_cell(lat, lon, WEATHER_RES)
        if not cells or cells[-1][1] != cell:
            cells.append((d, cell))
        d += step_nm
    return cells


def all_weather_cells() -> list[str]:
    seen: dict[str, None] = {}
    for r in routes().values():
        for _, c in r.weather_cells:
            seen[c] = None
    return list(seen)


def weather_cell_of(lat: float, lon: float) -> str:
    return h3.cell_to_parent(h3.latlng_to_cell(lat, lon, VESSEL_RES), WEATHER_RES)


def near_port(lat: float, lon: float, port: Port, rings: int = 3) -> bool:
    cell = h3.latlng_to_cell(lat, lon, PORT_RES)
    try:
        return bool(h3.grid_distance(cell, port.cell) <= rings)
    except Exception:  # cells too far apart for a grid distance: not near
        return False


def cell_boundary(cell: str) -> list[list[float]]:
    """GeoJSON ring ([lon, lat] pairs, closed) for a cell."""
    ring = [[lon, lat] for lat, lon in h3.cell_to_boundary(cell)]
    ring.append(ring[0])
    return ring
