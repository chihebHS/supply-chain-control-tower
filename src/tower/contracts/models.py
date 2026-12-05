"""Data contracts: every message crossing the bus is validated against one of these models
before it is published. Rejected messages go to the dead-letter topic with the reason,
so bad data never reaches the lake (shift-left data quality).

The JSON Schemas in ``contracts/`` are generated from these models (``tower contracts``)
so producers in other languages can validate against the same definitions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

import h3
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION: Literal[1] = 1


def _locode(v: str) -> str:
    if len(v) != 5 or not v.isalpha() or not v.isupper():
        raise ValueError("expected a 5-letter UN/LOCODE such as NLRTM")
    return v


def _h3_cell(v: str) -> str:
    if not h3.is_valid_cell(v):
        raise ValueError("not a valid H3 cell")
    return v


Locode = Annotated[str, AfterValidator(_locode)]
H3Cell = Annotated[str, AfterValidator(_h3_cell)]
Mmsi = Annotated[str, Field(pattern=r"^\d{9}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = SCHEMA_VERSION


class VesselPosition(Contract):
    """One AIS position report (AISStream.io, or a carrier's tracking feed)."""

    mmsi: Mmsi
    name: str = Field(max_length=64)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    sog_kn: float = Field(ge=0, le=40, description="speed over ground, knots")
    cog_deg: float = Field(ge=0, lt=360, description="course over ground")
    nav_status: Literal["under_way", "at_anchor", "moored", "unknown"] = "unknown"
    destination: str | None = Field(default=None, max_length=32)
    observed_at: AwareDatetime
    source: Literal["aisstream", "carrier-feed", "market-sim"]


class WeatherObservation(Contract):
    """Marine weather at the centre of one H3 cell along the shipping lanes."""

    cell: H3Cell
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    wave_height_m: float = Field(ge=0, le=30)
    wind_speed_kn: float = Field(ge=0, le=150)
    wind_gust_kn: float | None = Field(default=None, ge=0, le=200)
    observed_at: AwareDatetime
    valid_until: AwareDatetime
    source: Literal["open-meteo", "scenario"]


class GeoEvent(Contract):
    """A disruption reported in the news (GDELT) or injected as a scenario."""

    event_id: str = Field(min_length=6, max_length=80)
    kind: Literal["strike", "closure", "congestion", "blockade", "storm", "security"]
    port: Locode | None = None
    cell: H3Cell | None = None
    severity: int = Field(ge=1, le=3)
    title: str = Field(max_length=300)
    url: str | None = Field(default=None, max_length=1000)
    observed_at: AwareDatetime
    expires_at: AwareDatetime
    source: Literal["gdelt", "scenario"]


# --- ERP change data capture (Debezium-style envelopes) ------------------------------


class ShipmentRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shipment_id: str
    mmsi: Mmsi
    vessel_name: str
    carrier_id: str
    lane: str
    origin: Locode
    destination: Locode
    plant_id: str
    customer_id: str
    sku: str
    quantity: int = Field(gt=0)
    value: float = Field(ge=0)
    departed_at: AwareDatetime
    promised_arrival: AwareDatetime
    status: Literal["in_transit", "arrived", "delivered", "cancelled"]
    arrived_at: AwareDatetime | None = None


class InventoryRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: str
    sku: str
    on_hand: int = Field(ge=0)
    daily_consumption: float = Field(ge=0)
    updated_at: AwareDatetime


class TransferOrderRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: str
    incident_id: str | None = None
    sku: str
    quantity: int = Field(gt=0)
    from_site: str
    to_site: str
    mode: Literal["truck", "air"]
    cost: float = Field(ge=0)
    eta: AwareDatetime
    status: Literal["draft", "approved", "in_transit", "delivered", "rejected"]


ROW_MODELS: dict[str, type[BaseModel]] = {
    "shipments": ShipmentRow,
    "inventory": InventoryRow,
    "transfer_orders": TransferOrderRow,
}


class CdcSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector: str
    tenant: str
    table: Literal["shipments", "inventory", "transfer_orders"]
    lsn: int = Field(ge=0, description="log sequence number, monotonic per table")


class CdcEvent(Contract):
    """A row change from the ERP, shaped like a Debezium envelope."""

    op: Literal["c", "u", "d", "r"]
    source: CdcSource
    ts_ms: int = Field(gt=0)
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check_images(self) -> CdcEvent:
        if self.op in ("c", "u", "r") and self.after is None:
            raise ValueError(f"op={self.op} needs an 'after' image")
        if self.op == "d" and self.before is None:
            raise ValueError("op=d needs a 'before' image")
        row_model = ROW_MODELS[self.source.table]
        for image in (self.before, self.after):
            if image is not None:
                row_model.model_validate(image)
        return self


# --- Control messages -----------------------------------------------------------------


class Scenario(Contract):
    """What-if disruption injected from the control tower (demo and stress testing)."""

    scenario_id: str
    kind: Literal["storm", "strike", "canal_closure"]
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    port: Locode | None = None
    radius_cells: int = Field(default=2, ge=0, le=4)
    severity: int = Field(default=3, ge=1, le=3)
    duration_h: float = Field(default=72.0, gt=0, le=720)
    requested_at: AwareDatetime


class ErpCommand(Contract):
    """An action approved by a human, sent back to the ERP (closed loop)."""

    command_id: str
    kind: Literal["create_transfer_order"]
    incident_id: str
    order: TransferOrderRow
    approved_by: str
    approved_at: AwareDatetime


class DeadLetter(BaseModel):
    topic: str
    error: str
    payload: str
    received_at: datetime


CONTRACTS: dict[str, type[Contract]] = {
    "ais.positions": VesselPosition,
    "weather.observations": WeatherObservation,
    "geo.events": GeoEvent,
    "erp.cdc": CdcEvent,
    "control.scenarios": Scenario,
    "erp.commands": ErpCommand,
}
