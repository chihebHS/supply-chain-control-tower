"""Stateful ERP simulator emitting change data capture (Debezium-style envelopes).

Tables: ``shipments`` (inbound sea freight), ``inventory`` (stock per site and SKU) and
``transfer_orders`` (stock moved between sites, created when a human approves an agent's
plan). In production these events come from Debezium on the ERP database, or from the
ERP's own change feed; the contract is the same.
"""

from __future__ import annotations

import random
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from tower.contracts.models import CdcEvent, CdcSource, ErpCommand
from tower.tenant import Tenant
from tower.world import physics
from tower.world.fleet import Vessel

INVENTORY_EMIT_EVERY_H = 3.0


class ErpSimulator:
    def __init__(self, tenant: Tenant, rng: random.Random) -> None:
        self.t = tenant
        self.rng = rng
        self.lsn: dict[str, int] = defaultdict(int)
        self.inventory: dict[tuple[str, str], dict[str, Any]] = {}
        self.shipments: dict[str, dict[str, Any]] = {}
        self.transfers: dict[str, dict[str, Any]] = {}
        self._pending_deliveries: list[tuple[datetime, str]] = []  # (when, shipment_id)
        self._since_emit_h = 0.0
        self._seq = 0

    # --- CDC plumbing -------------------------------------------------------------------

    def _event(
        self, table: str, op: str, before: dict[str, Any] | None, after: dict[str, Any] | None, now: datetime
    ) -> CdcEvent:
        # Monotonic across restarts, like a database log position.
        self.lsn[table] = max(self.lsn[table] + 1, time.time_ns() // 1000)
        return CdcEvent(
            op=op,  # type: ignore[arg-type]
            source=CdcSource(connector="erp-sim", tenant=self.t.tenant_id, table=table, lsn=self.lsn[table]),  # type: ignore[arg-type]
            ts_ms=int(now.timestamp() * 1000),
            before=before,
            after=after,
        )

    @staticmethod
    def _iso(row: dict[str, Any]) -> dict[str, Any]:
        return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in row.items()}

    # --- snapshot -------------------------------------------------------------------------

    def snapshot(self, now: datetime) -> list[CdcEvent]:
        events = []
        for plant, rows in self.t.consumption.items():
            for sku, daily in rows.items():
                days = self.rng.uniform(1.5, 10.0)
                self.inventory[(plant, sku)] = {
                    "site_id": plant,
                    "sku": sku,
                    "on_hand": int(daily * days),
                    "daily_consumption": float(daily),
                    "updated_at": now,
                }
        for wh in self.t.warehouses:
            for s in self.t.skus:
                if self.rng.random() < 0.65:
                    self.inventory[(wh.id, s.sku)] = {
                        "site_id": wh.id,
                        "sku": s.sku,
                        "on_hand": int(self.rng.uniform(0.2, 1.0) * self._typical_daily(s.sku) * 9),
                        "daily_consumption": 0.0,
                        "updated_at": now,
                    }
        for row in self.inventory.values():
            events.append(self._event("inventory", "r", None, self._iso(row), now))
        return events

    def _typical_daily(self, sku: str) -> float:
        vals = [rows[sku] for rows in self.t.consumption.values() if sku in rows]
        return max(vals, default=200.0)

    # --- shipments ------------------------------------------------------------------------

    def on_vessel_spawned(self, v: Vessel, now: datetime, snapshot: bool) -> list[CdcEvent]:
        supply = next(s for s in self.t.supply if s.lane == v.route.lane_id)
        customer = next(c for c in self.t.customers if c.plant == supply.plant)
        n = self.rng.choice([1, 1, 2])
        events = []
        for sku in self.rng.sample(supply.skus, k=min(n, len(supply.skus))):
            self._seq += 1
            daily = self.t.consumption.get(supply.plant, {}).get(sku, self._typical_daily(sku) * 0.5)
            qty = int(daily * self.rng.uniform(4, 9))
            row: dict[str, Any] = {
                "shipment_id": f"SHP-{now:%y%m}-{self._seq:05d}",
                "mmsi": v.mmsi,
                "vessel_name": v.name,
                "carrier_id": v.carrier_id,
                "lane": v.route.lane_id,
                "origin": v.route.origin,
                "destination": v.route.destination,
                "plant_id": supply.plant,
                "customer_id": customer.id,
                "sku": sku,
                "quantity": qty,
                "value": round(qty * self.t.sku(sku).unit_cost, 2),
                "departed_at": v.departed_at,
                "promised_arrival": v.promised_arrival,
                "status": "in_transit",
                "arrived_at": None,
            }
            self.shipments[row["shipment_id"]] = row
            v.shipment_ids.append(row["shipment_id"])
            events.append(self._event("shipments", "r" if snapshot else "c", None, self._iso(row), now))
        return events

    def on_vessel_arrived(self, v: Vessel, now: datetime) -> list[CdcEvent]:
        events = []
        for sid in v.shipment_ids:
            row = self.shipments.get(sid)
            if row is None:
                continue
            before = self._iso(row)
            row["status"], row["arrived_at"] = "arrived", now
            events.append(self._event("shipments", "u", before, self._iso(row), now))
            plant = self.t.plant(row["plant_id"])
            port_lat, port_lon = v.route.points[-1]
            km = self.t.road_km(plant, _Site(port_lat, port_lon))
            inland_h = km / self.t.transport.truck_speed_kmh + self.t.transport.handling_hours
            self._pending_deliveries.append((now + timedelta(hours=inland_h + physics.UNLOADING_H), sid))
        return events

    # --- time passes ----------------------------------------------------------------------

    def step(self, now: datetime, dt_h: float) -> list[CdcEvent]:
        events: list[CdcEvent] = []
        for (site, _sku), row in self.inventory.items():
            if row["daily_consumption"] > 0 and site.startswith("PLT"):
                row["on_hand"] = max(0, int(row["on_hand"] - row["daily_consumption"] * dt_h / 24))
        due = [d for d in self._pending_deliveries if d[0] <= now]
        self._pending_deliveries = [d for d in self._pending_deliveries if d[0] > now]
        for _, sid in due:
            if sid not in self.shipments:
                continue
            delivered = self.shipments.pop(sid)
            before = self._iso(delivered)
            delivered["status"] = "delivered"
            events.append(self._event("shipments", "u", before, self._iso(delivered), now))
            events += self._receive(delivered["plant_id"], delivered["sku"], delivered["quantity"], now)
        for oid, tr in list(self.transfers.items()):
            if tr["status"] == "in_transit" and tr["eta"] <= now:
                before = self._iso(tr)
                tr["status"] = "delivered"
                events.append(self._event("transfer_orders", "u", before, self._iso(tr), now))
                events += self._receive(tr["to_site"], tr["sku"], tr["quantity"], now)
                del self.transfers[oid]
        self._since_emit_h += dt_h
        if self._since_emit_h >= INVENTORY_EMIT_EVERY_H:
            self._since_emit_h = 0.0
            for row in self.inventory.values():
                if row["site_id"].startswith("PLT"):
                    row["updated_at"] = now
                    events.append(self._event("inventory", "u", None, self._iso(row), now))
        return events

    def _receive(self, site: str, sku: str, qty: int, now: datetime) -> list[CdcEvent]:
        row = self.inventory.setdefault(
            (site, sku),
            {"site_id": site, "sku": sku, "on_hand": 0, "daily_consumption": 0.0, "updated_at": now},
        )
        before = self._iso(row)
        row["on_hand"] += qty
        row["updated_at"] = now
        return [self._event("inventory", "u", before, self._iso(row), now)]

    # --- commands from the control tower ---------------------------------------------------

    def apply_command(self, cmd: ErpCommand, now: datetime) -> list[CdcEvent]:
        o = cmd.order
        if o.order_id in self.transfers:
            return []  # at-least-once delivery: the command was already applied
        events: list[CdcEvent] = []
        if o.mode == "air":
            qty = o.quantity  # bought from an external forwarder, no internal stock moves
        else:
            src = self.inventory.get((o.from_site, o.sku))
            qty = min(o.quantity, src["on_hand"]) if src else 0
            if src is None or qty <= 0:
                return []
            before_src = self._iso(src)
            src["on_hand"] -= qty
            src["updated_at"] = now
            events.append(self._event("inventory", "u", before_src, self._iso(src), now))
        row = o.model_dump()
        row |= {"quantity": qty, "status": "in_transit", "eta": max(o.eta, now)}
        self.transfers[o.order_id] = row
        return [self._event("transfer_orders", "c", None, self._iso(row), now), *events]


class _Site:
    def __init__(self, lat: float, lon: float) -> None:
        self.lat, self.lon = lat, lon
