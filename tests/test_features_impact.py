from __future__ import annotations

from datetime import timedelta

import pytest

from tower.features import FEATURES, build_features
from tower.impact import assess, inland_hours

BASE = dict(
    remaining_nm=2400.0,
    route_length_nm=10_000.0,
    avg_sog_kn=15.0,
    hours_to_promise=180.0,
    wave_now_m=2.0,
    wind_now_kn=15.0,
    wave_ahead_max_m=3.0,
    wind_ahead_max_kn=20.0,
    storm_cells_ahead=0,
    dest_severity=0,
    dest_congestion=3,
    route_blocked=False,
    carrier_reliability=0.92,
)


def test_feature_row_matches_model_inputs() -> None:
    row = build_features(**BASE).as_dict()
    assert list(row) == FEATURES


def test_eta_and_slack() -> None:
    row = build_features(**BASE)
    assert row.eta_h == pytest.approx(160.0)
    assert row.slack_h == pytest.approx(20.0)
    assert row.progress == pytest.approx(0.76)


def test_stopped_vessel_does_not_divide_by_zero() -> None:
    row = build_features(**{**BASE, "avg_sog_kn": 0.0})
    assert row.eta_h > 0
    assert row.slack_h < 0


def _assess(tenant, now, **kw):  # type: ignore[no-untyped-def]
    args = dict(
        as_of=now,
        shipment_id="SHP-1",
        plant_id="PLT-DUI",
        sku="BAT-6610",
        destination="DEHAM",
        customer_id="CUS-ENR",
        promised_arrival=now + timedelta(hours=48),
        delay_h=0.0,
        on_hand=900,
        daily_consumption=90.0,
    )
    args.update(kw)
    return assess(tenant, **args)


def test_no_stockout_when_stock_covers_the_delay(tenant, now) -> None:  # type: ignore[no-untyped-def]
    impact = _assess(tenant, now, on_hand=9000)
    assert impact.stockout_h == 0
    assert impact.exposure == 0


def test_stockout_costs_line_stop_and_penalties(tenant, now) -> None:  # type: ignore[no-untyped-def]
    impact = _assess(tenant, now, on_hand=90, delay_h=72)  # one day of stock, three days late
    assert impact.coverage_h == pytest.approx(24.0)
    expected_gap = 48 + 72 + inland_hours(tenant, "DEHAM", "PLT-DUI") - 24
    assert impact.stockout_h == pytest.approx(expected_gap, abs=0.2)
    assert impact.line_stop_cost > 0
    assert impact.exposure >= impact.line_stop_cost


def test_more_delay_means_more_exposure(tenant, now) -> None:  # type: ignore[no-untyped-def]
    a = _assess(tenant, now, on_hand=90, delay_h=12)
    b = _assess(tenant, now, on_hand=90, delay_h=96)
    assert b.exposure > a.exposure


def test_plant_that_does_not_consume_has_no_exposure(tenant, now) -> None:  # type: ignore[no-untyped-def]
    impact = _assess(tenant, now, daily_consumption=0.0, on_hand=0, delay_h=200)
    assert impact.exposure == 0
    assert impact.as_dict()["coverage_h"] is None


def test_delay_cost_excludes_the_structural_shortage(tenant, now) -> None:  # type: ignore[no-untyped-def]
    # One day of stock, the ship is due in two days: the plant stops even if it is on time.
    on_time = _assess(tenant, now, on_hand=90, delay_h=0)
    late = _assess(tenant, now, on_hand=90, delay_h=72)
    assert on_time.structural_stockout_h > 0
    assert on_time.delay_stockout_h == 0
    assert on_time.delay_exposure == 0
    # The structural part does not depend on the delay; only the extra 72 h are its cost.
    assert late.structural_stockout_h == pytest.approx(on_time.structural_stockout_h)
    assert late.delay_stockout_h == pytest.approx(72, abs=0.2)
    assert late.stockout_h == pytest.approx(late.structural_stockout_h + late.delay_stockout_h, abs=0.2)
    assert late.exposure == pytest.approx(late.structural_exposure + late.delay_exposure, abs=2)


def test_delay_only_shortage_is_fully_attributed_to_the_delay(tenant, now) -> None:  # type: ignore[no-untyped-def]
    # Stock lasts past the planned arrival: every hour of stoppage comes from the delay.
    impact = _assess(tenant, now, on_hand=90 * 4, delay_h=96)
    assert impact.structural_stockout_h == 0
    assert impact.delay_stockout_h == pytest.approx(impact.stockout_h)
    assert impact.delay_exposure == impact.exposure > 0
