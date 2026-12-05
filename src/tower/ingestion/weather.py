"""Open-Meteo connector: marine (wave height) and forecast (wind) APIs, no key required.

One observation per H3 weather cell along the lanes, fetched in batches of coordinates.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

import h3
import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from tower.contracts.models import WeatherObservation
from tower.geo import all_weather_cells

log = logging.getLogger(__name__)

MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
BATCH = 50


def _chunks(items: list[str], n: int) -> list[list[str]]:
    return [items[i : i + n] for i in range(0, len(items), n)]


@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=20), reraise=True)
async def _get(client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    r = await client.get(url, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, list) else [data]


async def fetch_weather(
    client: httpx.AsyncClient, now: datetime, valid_for: timedelta, cells: list[str] | None = None
) -> list[WeatherObservation]:
    cells = cells or all_weather_cells()
    out: list[WeatherObservation] = []
    for chunk in _chunks(cells, BATCH):
        centres = [h3.cell_to_latlng(c) for c in chunk]
        lats = ",".join(f"{la:.3f}" for la, _ in centres)
        lons = ",".join(f"{lo:.3f}" for _, lo in centres)
        try:
            marine = await _get(
                client, MARINE_URL, {"latitude": lats, "longitude": lons, "current": "wave_height"}
            )
            wind = await _get(
                client,
                FORECAST_URL,
                {
                    "latitude": lats,
                    "longitude": lons,
                    "current": "wind_speed_10m,wind_gusts_10m",
                    "wind_speed_unit": "kn",
                },
            )
        except httpx.HTTPError as exc:
            log.warning("open-meteo batch failed: %s", exc)
            continue
        for cell, (lat, lon), m, w in zip(chunk, centres, marine, wind, strict=False):
            wave = (m.get("current") or {}).get("wave_height")
            cur = w.get("current") or {}
            out.append(
                WeatherObservation(
                    cell=cell,
                    lat=round(lat, 4),
                    lon=round(lon, 4),
                    # Cells over land or sheltered water have no wave model value.
                    wave_height_m=float(wave) if wave is not None else 0.3,
                    wind_speed_kn=float(cur.get("wind_speed_10m") or 0.0),
                    wind_gust_kn=float(cur["wind_gusts_10m"])
                    if cur.get("wind_gusts_10m") is not None
                    else None,
                    observed_at=now,
                    valid_until=now + valid_for,
                    source="open-meteo",
                )
            )
    return out
