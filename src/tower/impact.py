"""Business impact of a late shipment: when the destination plant runs out of the part,
what a line stop costs, and the customer penalties that follow.

The cost is split in two, because only one part of it is caused by the delay:

- the **structural** shortage: hours the plant would be without the part even if the ship
  arrived exactly on time (stock too low for the planned lead time, a planning problem);
- the **delay** part: the extra hours of stoppage caused by the ship being late. This is
  what the risk model prices (value at risk) and what a mitigation is judged against.

The total is kept as well: a recovery plan has to cover the whole gap.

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
    stockout_h: float  # total hours without the part at the expected arrival
    structural_stockout_h: float  # hours without the part even if the ship were on time
    delay_stockout_h: float  # extra hours caused by the delay
    line_stop_cost: float
    customer_penalty: float
    exposure: float  # total cost of the stoppage (structural + delay)
    structural_exposure: float  # cost of the shortage that exists without any delay
    delay_exposure: float  # cost caused by the delay alone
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
    inland = inland_hours(tenant, destination, plant_id)
    port_arrival = promised_arrival + timedelta(hours=delay_h)
    plant_arrival = port_arrival + timedelta(hours=inland)
    on_time_plant_arrival = promised_arrival + timedelta(hours=inland)
    criticality = tenant.sku(sku).criticality
    if daily_consumption <= 0:
        coverage_h, stockout_at = float("inf"), None
        stockout_h = structural_h = 0.0
    else:
        coverage_h = (on_hand + inbound_before) / daily_consumption * 24
        stockout_at = as_of + timedelta(hours=coverage_h)
        stockout_h = max(0.0, (plant_arrival - stockout_at).total_seconds() / 3600)
        structural_h = min(stockout_h, max(0.0, (on_time_plant_arrival - stockout_at).total_seconds() / 3600))
    delay_h_out = stockout_h - structural_h
    plant = tenant.plant(plant_id)
    customer = next((c for c in tenant.customers if c.id == customer_id), None)
    per_hour_line = plant.line_stop_cost_per_hour * CRITICALITY_FACTOR[criticality]
    per_hour_penalty = (customer.penalty_per_day if customer else 0.0) / 24
    line_stop = stockout_h * per_hour_line
    penalty = stockout_h * per_hour_penalty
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
        structural_stockout_h=round(structural_h, 1),
        delay_stockout_h=round(delay_h_out, 1),
        line_stop_cost=round(line_stop),
        customer_penalty=round(penalty),
        exposure=round(line_stop + penalty),
        structural_exposure=round(structural_h * (per_hour_line + per_hour_penalty)),
        delay_exposure=round(delay_h_out * (per_hour_line + per_hour_penalty)),
        currency=tenant.currency,
    )
