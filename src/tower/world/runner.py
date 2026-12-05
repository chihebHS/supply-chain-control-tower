"""Source systems process (``tower world``): the tenant's carriers and ERP, plus the live
external connectors (Open-Meteo, GDELT, AISStream), all publishing to the bus.

It also listens to the control topics: what-if scenarios from the control tower and the
ERP commands a human approved, which closes the loop (approved transfer -> stock moves).
"""

from __future__ import annotations

import asyncio
import logging
import pickle
import random
import uuid
from datetime import timedelta
from pathlib import Path

import h3
import httpx

from tower.bus.kafka import KafkaBus, wait_for_broker
from tower.config import Settings, get_settings
from tower.contracts.models import ErpCommand, GeoEvent, Scenario, WeatherObservation
from tower.geo import WEATHER_RES, all_weather_cells, ports, weather_cell_of
from tower.ingestion import aisstream, gdelt, weather
from tower.tenant import get_tenant
from tower.world.clock import SimClock
from tower.world.conditions import Conditions
from tower.world.erp import ErpSimulator
from tower.world.fleet import Fleet, FleetEvent, anchorage_traffic

log = logging.getLogger(__name__)

SUEZ = (30.5, 32.4)


class World:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.tenant = get_tenant()
        self.rng = random.Random(self.s.sim.seed)
        self.clock = SimClock(self.s.sim.acceleration)
        self.cond = Conditions()
        self.fleet = Fleet(self.tenant, self.s.sim.fleet_size, self.rng)
        self.erp = ErpSimulator(self.tenant, self.rng)
        self.bus = KafkaBus(self.s)
        self.defect_rate = 0.002  # deliberately malformed messages, to exercise the contracts
        self.state_path = Path(self.s.state_dir) / "world.pkl"
        self.resumed = self._load()

    # --- persistence: a restart resumes the same voyages on the same clock ------------------

    def _load(self) -> bool:
        if not self.state_path.exists():
            return False
        try:
            with self.state_path.open("rb") as f:
                state = pickle.load(f)  # noqa: S301 - our own file, written by _save
            self.fleet, self.erp, self.cond = state["fleet"], state["erp"], state["cond"]
            self.rng.setstate(state["rng"])
            self.fleet.rng = self.erp.rng = self.rng
            self.clock = SimClock(self.s.sim.acceleration, start=state["now"])
            log.info("world resumed at %s with %d vessels", state["now"], len(self.fleet.vessels))
            return True
        except Exception:
            log.exception("world state unreadable; starting a new world")
            return False

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        with tmp.open("wb") as f:
            pickle.dump(
                {
                    "fleet": self.fleet,
                    "erp": self.erp,
                    "cond": self.cond,
                    "rng": self.rng.getstate(),
                    "now": self.clock.now(),
                },
                f,
            )
        tmp.replace(self.state_path)

    async def run(self) -> None:
        if self.s.env == "local":
            await wait_for_broker(self.s)
        await self.bus.start()
        try:
            now = self.clock.now()
            if not self.resumed:
                # Shipments first, in arrival order, so the initial plant stock and each
                # shipment's quantity follow the replenishment plan.
                fleet = sorted(self.fleet.populate(now), key=lambda fe: fe.vessel.promised_arrival)
                for fe in fleet:
                    for ev in self.erp.on_vessel_spawned(fe.vessel, now, snapshot=True):
                        await self.bus.publish("erp.cdc", ev)
                for ev in self.erp.snapshot(now):
                    await self.bus.publish("erp.cdc", ev)
                self._save()
            tasks = [self._tick_loop(), self._control_loop()]
            if self.s.sources.weather_enabled:
                tasks.append(self._weather_loop())
            if self.s.sources.gdelt_enabled:
                tasks.append(self._gdelt_loop())
            if self.s.sources.aisstream_api_key:
                tasks.append(self._ais_loop())
            await asyncio.gather(*tasks)
        finally:
            await self.bus.stop()

    # --- simulation ticks -----------------------------------------------------------------

    async def _tick_loop(self) -> None:
        dt_h = self.clock.sim_hours(self.s.sim.tick_seconds)
        ticks = 0
        while True:
            await asyncio.sleep(self.s.sim.tick_seconds)
            now = self.clock.now()
            ticks += 1
            if ticks % 10 == 0:
                await asyncio.to_thread(self._save)
            for fe in self.fleet.step(now, dt_h, self.cond):
                await self._on_fleet_event(fe, now)
            for ev in self.erp.step(now, dt_h):
                await self.bus.publish("erp.cdc", ev)
            positions = self.fleet.positions(now)
            if not self.s.sources.aisstream_api_key:
                positions += anchorage_traffic(self.cond, now, self.rng)
            for p in positions:
                payload = p.model_dump(mode="json")
                if self.rng.random() < self.defect_rate:
                    payload["lat"] = 123.4  # out of range: must land in the dead-letter topic
                await self.bus.publish("ais.positions", payload, key=p.mmsi)

    async def _on_fleet_event(self, fe: FleetEvent, now) -> None:  # type: ignore[no-untyped-def]
        if fe.kind == "spawned":
            events = self.erp.on_vessel_spawned(fe.vessel, now, snapshot=False)
        elif fe.kind == "arrived":
            events = self.erp.on_vessel_arrived(fe.vessel, now)
        else:
            events = []
        for ev in events:
            await self.bus.publish("erp.cdc", ev)

    # --- external sources -------------------------------------------------------------------

    async def _weather_loop(self) -> None:
        async with httpx.AsyncClient(headers={"User-Agent": "control-tower/0.1"}) as client:
            while True:
                now = self.clock.now()
                valid = timedelta(hours=self.clock.sim_hours(self.s.sources.weather_refresh_s) * 1.5)
                obs = await weather.fetch_weather(client, now, valid)
                if not obs:
                    log.warning("no live weather; using a calm synthetic sea state")
                    obs = self._synthetic_weather(now, valid)
                for o in obs:
                    self.cond.update_weather(o)
                    await self.bus.publish("weather.observations", o, key=o.cell)
                log.info("weather: %d cells published", len(obs))
                await asyncio.sleep(self.s.sources.weather_refresh_s)

    def _synthetic_weather(self, now, valid) -> list[WeatherObservation]:  # type: ignore[no-untyped-def]
        out = []
        for cell in all_weather_cells():
            lat, lon = h3.cell_to_latlng(cell)
            rough = 1.0 + max(0.0, (abs(lat) - 35) / 12)  # higher latitudes are rougher in winter
            out.append(
                WeatherObservation(
                    cell=cell,
                    lat=round(lat, 4),
                    lon=round(lon, 4),
                    wave_height_m=round(self.rng.uniform(0.5, 2.2) * rough, 2),
                    wind_speed_kn=round(self.rng.uniform(6, 20) * rough, 1),
                    observed_at=now,
                    valid_until=now + valid,
                    source="open-meteo",
                )
            )
        return out

    async def _gdelt_loop(self) -> None:
        async with httpx.AsyncClient(headers={"User-Agent": "control-tower/0.1"}) as client:
            while True:
                now = self.clock.now()
                ttl = timedelta(hours=48)
                for ev in await gdelt.fetch_events(client, now, ttl):
                    self.cond.add_event(ev)
                    await self.bus.publish("geo.events", ev, key=ev.event_id)
                await asyncio.sleep(self.s.sources.gdelt_refresh_s)

    async def _ais_loop(self) -> None:
        key = self.s.sources.aisstream_api_key
        if key is None:
            return
        async for pos in aisstream.stream_positions(
            key.get_secret_value(), self.s.sources.ais_boxes, self.clock.now
        ):
            await self.bus.publish("ais.positions", pos, key=pos.mmsi)

    # --- control topics ----------------------------------------------------------------------

    async def _control_loop(self) -> None:
        consumer = self.bus.consumer(
            ["control.scenarios", "erp.commands"], group="tower-world", from_beginning=False
        )
        await consumer.start()
        try:
            async for msg in consumer:
                topic = self.bus.logical(msg.topic)
                now = self.clock.now()
                try:
                    if topic == "control.scenarios":
                        await self.apply_scenario(Scenario.model_validate(msg.value))
                    elif topic == "erp.commands":
                        for ev in self.erp.apply_command(ErpCommand.model_validate(msg.value), now):
                            await self.bus.publish("erp.cdc", ev)
                except Exception:
                    log.exception("control message rejected")
                await consumer.commit()
        finally:
            await consumer.stop()

    async def apply_scenario(self, sc: Scenario) -> None:
        now = self.clock.now()
        until = now + timedelta(hours=sc.duration_h)
        if sc.kind == "storm":
            lat, lon = (sc.lat, sc.lon) if sc.lat is not None and sc.lon is not None else _port_pos(sc.port)
            centre = h3.latlng_to_cell(lat, lon, WEATHER_RES)
            for cell in h3.grid_disk(centre, sc.radius_cells):
                clat, clon = h3.cell_to_latlng(cell)
                ring = h3.grid_distance(centre, cell)
                obs = WeatherObservation(
                    cell=cell,
                    lat=round(clat, 4),
                    lon=round(clon, 4),
                    wave_height_m=round(max(2.5, 8.5 - 1.6 * ring) * (0.7 + 0.1 * sc.severity), 2),
                    wind_speed_kn=round(max(25.0, 62 - 9 * ring) * (0.7 + 0.1 * sc.severity), 1),
                    wind_gust_kn=round(max(35.0, 78 - 10 * ring), 1),
                    observed_at=now,
                    valid_until=until,
                    source="scenario",
                )
                self.cond.update_weather(obs)
                await self.bus.publish("weather.observations", obs, key=cell)
            ev = GeoEvent(
                event_id=f"scn-{sc.scenario_id}",
                kind="storm",
                cell=centre,
                severity=sc.severity,
                title=f"Tempête violente simulée ({sc.radius_cells} cellules H3, {sc.duration_h:.0f} h)",
                observed_at=now,
                expires_at=until,
                source="scenario",
            )
        elif sc.kind == "strike":
            port = sc.port or "NLRTM"
            ev = GeoEvent(
                event_id=f"scn-{sc.scenario_id}",
                kind="strike",
                port=port,
                severity=sc.severity,
                title=f"Grève des dockers au port de {ports()[port].name} (scénario)",
                observed_at=now,
                expires_at=until,
                source="scenario",
            )
        else:
            lat, lon = (sc.lat, sc.lon) if sc.lat is not None and sc.lon is not None else SUEZ
            ev = GeoEvent(
                event_id=f"scn-{sc.scenario_id}",
                kind="closure",
                cell=weather_cell_of(lat, lon),
                severity=sc.severity,
                title="Fermeture du canal de Suez (scénario)",
                observed_at=now,
                expires_at=until,
                source="scenario",
            )
        self.cond.add_event(ev)
        await self.bus.publish("geo.events", ev, key=ev.event_id)
        log.info("scenario applied: %s", sc.kind)


def _port_pos(code: str | None) -> tuple[float, float]:
    p = ports()[code or "NLRTM"]
    return p.lat, p.lon


def new_scenario_id() -> str:
    return uuid.uuid4().hex[:10]
