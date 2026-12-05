"""Business impact of a late shipment: when the destination plant runs out of the part,
what a line stop costs, and the customer penalties that follow.

Shared by the Gold layer (value at risk of every shipment) and the impact agent's tool
(detailed assessment of one shipment), so both always give the same numbers.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from tower.geo import ports
from tower.tenant import Tenant
from tower.world import physics

CRITICALITY_FACTOR = {"high": 1.0, "medium": 0.5, "low": 0.2}


@dataclass(frozen=True)
class Impact:
    shipment_id: str
    plant_id: str
    sku: str
    criticality: str
    on_hand: int
    daily_consumption: float
    coverage_h: float  # hours of stock left at the plant (inf if the plant does not consume it)
    stockout_at: datetime | None
    expected_port_arrival: datetime
    expected_plant_arrival: datetime
    inland_h: float
    stockout_h: float
    line_stop_cost: float
    customer_penalty: float
    exposure: float
    currency: str

    def as_dict(self) -> dict[str, object]:
        d = asdict(self)
        for k in ("stockout_at", "expected_port_arrival", "expected_plant_arrival"):
            d[k] = d[k].isoformat() if d[k] else None
        if d["coverage_h"] == float("inf"):
            d["coverage_h"] = None
        return d


def inland_hours(tenant: Tenant, port_code: str, plant_id: str) -> float:
    port, plant = ports()[port_code], tenant.plant(plant_id)
    km = tenant.road_km(port, plant)
    return physics.UNLOADING_H + tenant.transport.handling_hours + km / tenant.transport.truck_speed_kmh


def assess(
    tenant: Tenant,
    *,
    as_of: datetime,
    shipment_id: str,
    plant_id: str,
    sku: str,
    destination: str,
    customer_id: str,
    promised_arrival: datetime,
    delay_h: float,
    on_hand: int,
    daily_consumption: float,
    inbound_before: int = 0,
) -> Impact:
    """``inbound_before``: units of the same SKU reaching the plant before this shipment."""
    port_arrival = promised_arrival + timedelta(hours=delay_h)
    inland = inland_hours(tenant, destination, plant_id)
    plant_arrival = port_arrival + timedelta(hours=inland)
    criticality = tenant.sku(sku).criticality
    if daily_consumption <= 0:
        coverage_h, stockout_at, stockout_h = float("inf"), None, 0.0
    else:
        coverage_h = (on_hand + inbound_before) / daily_consumption * 24
        stockout_at = as_of + timedelta(hours=coverage_h)
        stockout_h = max(0.0, (plant_arrival - stockout_at).total_seconds() / 3600)
    plant = tenant.plant(plant_id)
    line_stop = stockout_h * plant.line_stop_cost_per_hour * CRITICALITY_FACTOR[criticality]
    customer = next((c for c in tenant.customers if c.id == customer_id), None)
    penalty = (customer.penalty_per_day if customer else 0.0) * stockout_h / 24
    return Impact(
        shipment_id=shipment_id,
        plant_id=plant_id,
        sku=sku,
        criticality=criticality,
        on_hand=on_hand,
        daily_consumption=daily_consumption,
        coverage_h=round(coverage_h, 1),
        stockout_at=stockout_at,
        expected_port_arrival=port_arrival,
        expected_plant_arrival=plant_arrival,
        inland_h=round(inland, 1),
        stockout_h=round(stockout_h, 1),
        line_stop_cost=round(line_stop),
        customer_penalty=round(penalty),
        exposure=round(line_stop + penalty),
        currency=tenant.currency,
    )
