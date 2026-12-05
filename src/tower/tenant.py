"""Company profile: the only company-specific input of the platform."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal, Protocol

import yaml
from pydantic import BaseModel, Field, model_validator

from tower.config import get_settings
from tower.geo import haversine_nm, routes


class HasPosition(Protocol):
    @property
    def lat(self) -> float: ...
    @property
    def lon(self) -> float: ...


class RiskPolicy(BaseModel):
    sla_breach_hours: float = 24.0
    alert_threshold: float = Field(0.7, ge=0.0, le=1.0)
    approval_required_above: float = 5000.0


class Site(BaseModel):
    id: str
    name: str
    lat: float
    lon: float


class Plant(Site):
    line_stop_cost_per_hour: float


class Sku(BaseModel):
    sku: str
    name: str
    unit_cost: float
    unit_weight_kg: float
    criticality: Literal["high", "medium", "low"]


class SupplyLane(BaseModel):
    lane: str
    skus: list[str]
    plant: str


class Carrier(BaseModel):
    id: str
    name: str
    reliability: float = Field(ge=0.0, le=1.0)


class Customer(BaseModel):
    id: str
    name: str
    plant: str
    penalty_per_day: float
    service_level: float


class TransportRates(BaseModel):
    truck_cost_per_km: float
    truck_fixed_cost: float
    truck_speed_kmh: float
    truck_capacity_kg: float
    handling_hours: float
    air_cost_per_kg: float
    air_fixed_cost: float
    air_lead_hours: float


class Tenant(BaseModel):
    tenant_id: str
    name: str
    industry: str
    currency: str
    timezone: str
    risk: RiskPolicy
    plants: list[Plant]
    warehouses: list[Site]
    skus: list[Sku]
    consumption: dict[str, dict[str, float]]
    supply: list[SupplyLane]
    carriers: list[Carrier]
    customers: list[Customer]
    transport: TransportRates

    @model_validator(mode="after")
    def _check_references(self) -> Tenant:
        plants = {p.id for p in self.plants}
        skus = {s.sku for s in self.skus}
        known_lanes = set(routes())
        for lane in self.supply:
            if lane.lane not in known_lanes:
                raise ValueError(f"unknown lane {lane.lane}; known: {sorted(known_lanes)}")
            if lane.plant not in plants:
                raise ValueError(f"supply lane {lane.lane}: unknown plant {lane.plant}")
            if missing := set(lane.skus) - skus:
                raise ValueError(f"supply lane {lane.lane}: unknown SKUs {sorted(missing)}")
        for plant, rows in self.consumption.items():
            if plant not in plants:
                raise ValueError(f"consumption: unknown plant {plant}")
            if missing := set(rows) - skus:
                raise ValueError(f"consumption {plant}: unknown SKUs {sorted(missing)}")
        for c in self.customers:
            if c.plant not in plants:
                raise ValueError(f"customer {c.id}: unknown plant {c.plant}")
        return self

    def plant(self, plant_id: str) -> Plant:
        return next(p for p in self.plants if p.id == plant_id)

    def sku(self, sku: str) -> Sku:
        return next(s for s in self.skus if s.sku == sku)

    def carrier(self, carrier_id: str) -> Carrier:
        return next(c for c in self.carriers if c.id == carrier_id)

    def sites(self) -> list[Site]:
        return [*self.plants, *self.warehouses]

    def road_km(self, a: HasPosition, b: HasPosition) -> float:
        # Great-circle distance times a detour factor typical of European road networks.
        return haversine_nm(a.lat, a.lon, b.lat, b.lon) * 1.852 * 1.25


def load_tenant(tenant_id: str | None = None, directory: str | None = None) -> Tenant:
    s = get_settings()
    path = Path(directory or s.tenants_dir) / f"{tenant_id or s.tenant}.yaml"
    return Tenant.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@lru_cache
def get_tenant() -> Tenant:
    return load_tenant()
