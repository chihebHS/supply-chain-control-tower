from __future__ import annotations

import random
from datetime import timedelta

from tower.contracts.models import ErpCommand, TransferOrderRow
from tower.world.erp import ErpSimulator


def _command(now, mode: str, from_site: str, qty: int = 100, order_id: str = "TO-1") -> ErpCommand:  # type: ignore[no-untyped-def]
    order = TransferOrderRow(
        order_id=order_id,
        incident_id="INC-1",
        sku="BAT-6610",
        quantity=qty,
        from_site=from_site,
        to_site="PLT-DUI",
        mode=mode,
        cost=1000.0,
        eta=now + timedelta(hours=10),
        status="approved",  # type: ignore[arg-type]
    )
    return ErpCommand(
        command_id="c1",
        kind="create_transfer_order",
        incident_id="INC-1",
        order=order,
        approved_by="Test",
        approved_at=now,
    )


def _erp(tenant, now) -> ErpSimulator:  # type: ignore[no-untyped-def]
    erp = ErpSimulator(tenant, random.Random(3))
    erp.snapshot(now)
    return erp


def test_air_freight_creates_a_transfer_without_moving_internal_stock(tenant, now) -> None:  # type: ignore[no-untyped-def]
    erp = _erp(tenant, now)
    before = {k: v["on_hand"] for k, v in erp.inventory.items()}
    events = erp.apply_command(_command(now, "air", "AIR-ORIGIN", 500), now)
    assert [e.source.table for e in events] == ["transfer_orders"]
    assert events[0].op == "c"
    assert {k: v["on_hand"] for k, v in erp.inventory.items()} == before


def test_truck_transfer_takes_stock_from_the_source_site(tenant, now) -> None:  # type: ignore[no-untyped-def]
    erp = _erp(tenant, now)
    source = next(
        k
        for k, v in erp.inventory.items()
        if k[1] == "BAT-6610" and k[0].startswith("WH") and v["on_hand"] > 0
    )
    available = erp.inventory[source]["on_hand"]
    events = erp.apply_command(_command(now, "truck", source[0], available + 999), now)
    assert {e.source.table for e in events} == {"transfer_orders", "inventory"}
    assert erp.inventory[source]["on_hand"] == 0  # capped at what the site has
    assert erp.transfers["TO-1"]["quantity"] == available


def test_commands_are_idempotent(tenant, now) -> None:  # type: ignore[no-untyped-def]
    erp = _erp(tenant, now)
    cmd = _command(now, "air", "AIR-ORIGIN")
    assert erp.apply_command(cmd, now)
    assert erp.apply_command(cmd, now) == []


def test_transfer_is_received_at_eta(tenant, now) -> None:  # type: ignore[no-untyped-def]
    erp = _erp(tenant, now)
    erp.apply_command(_command(now, "air", "AIR-ORIGIN", 500), now)
    stock = erp.inventory[("PLT-DUI", "BAT-6610")]["on_hand"]
    erp.step(now + timedelta(hours=11), 0.0)
    assert erp.inventory[("PLT-DUI", "BAT-6610")]["on_hand"] == stock + 500
    assert "TO-1" not in erp.transfers


def test_cdc_sequence_numbers_increase(tenant, now) -> None:  # type: ignore[no-untyped-def]
    erp = _erp(tenant, now)
    a = erp.apply_command(_command(now, "air", "AIR-ORIGIN", order_id="TO-A"), now)[0]
    b = erp.apply_command(
        _command(now + timedelta(seconds=1), "air", "AIR-ORIGIN", order_id="TO-B"), now + timedelta(seconds=1)
    )[0]
    assert b.source.lsn > a.source.lsn


def test_every_consumed_part_has_a_supply_lane(tenant) -> None:  # type: ignore[no-untyped-def]
    supplied = {(s.plant, sku) for s in tenant.supply for sku in s.skus}
    for plant, rows in tenant.consumption.items():
        for sku in rows:
            assert (plant, sku) in supplied, f"{plant} consumes {sku} but no lane brings it"


def test_initial_stock_reaches_the_first_planned_arrival(tenant, now) -> None:  # type: ignore[no-untyped-def]
    from tower.world.fleet import Fleet

    rng = random.Random(7)
    erp = ErpSimulator(tenant, rng)
    fleet = Fleet(tenant, 40, rng)
    for fe in sorted(fleet.populate(now), key=lambda fe: fe.vessel.promised_arrival):
        erp.on_vessel_spawned(fe.vessel, now, snapshot=True)
    erp.snapshot(now)
    covered = 0
    for key, eta in erp._first_plant_eta.items():
        row = erp.inventory[key]
        hours_left = row["on_hand"] / row["daily_consumption"] * 24
        covered += hours_left >= (eta - now).total_seconds() / 3600
    # Most parts are planned with safety stock; a few are deliberately too tight.
    assert covered / len(erp._first_plant_eta) >= 0.7


def test_shipment_quantity_follows_consumption_between_arrivals(tenant, now) -> None:  # type: ignore[no-untyped-def]
    from tower.world.fleet import Fleet

    rng = random.Random(11)
    erp = ErpSimulator(tenant, rng)
    fleet = Fleet(tenant, 60, rng)
    for fe in sorted(fleet.populate(now), key=lambda fe: fe.vessel.promised_arrival):
        erp.on_vessel_spawned(fe.vessel, now, snapshot=True)
    for row in erp.shipments.values():
        daily = tenant.consumption[row["plant_id"]][row["sku"]]
        assert 2 * daily * 0.95 <= row["quantity"] <= 25 * daily * 1.1 + 1
