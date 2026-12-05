from __future__ import annotations

from datetime import timedelta

import polars as pl
import pytest

from tests.conftest import FakeLake
from tower.agents import tools as T
from tower.agents.graph import _delay_phrase, ungrounded_numbers


@pytest.fixture
def ctx(tenant):  # type: ignore[no-untyped-def]
    risk = pl.DataFrame(
        {"shipment_id": ["SHP-1", "SHP-2"], "p_breach": [0.91, 0.12], "plant_id": ["PLT-DUI", "PLT-LIL"]}
    )
    return T.ToolContext(FakeLake({("gold", "shipment_risk"): risk}), tenant, live_news=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM shipment_risk",
        "select 1; drop table shipment_risk",
        "UPDATE shipment_risk SET p_breach = 0",
        "COPY shipment_risk TO 'x.csv'",
        "ATTACH 'other.db'",
        "PRAGMA database_list",
    ],
)
def test_query_gold_refuses_anything_but_select(ctx, sql) -> None:  # type: ignore[no-untyped-def]
    assert "error" in T.query_gold(ctx, sql)


def test_query_gold_runs_selects_on_gold_tables(ctx) -> None:  # type: ignore[no-untyped-def]
    out = T.query_gold(ctx, "SELECT shipment_id FROM shipment_risk WHERE p_breach > 0.5")
    assert out["rows"] == [{"shipment_id": "SHP-1"}]


def test_query_gold_reports_sql_errors(ctx) -> None:  # type: ignore[no-untyped-def]
    assert "error" in T.query_gold(ctx, "SELECT missing_column FROM shipment_risk")


def test_best_option_maximises_net_benefit() -> None:
    options = [
        {"id": "A", "net_benefit": 1000, "cost": 500},
        {"id": "B", "net_benefit": 4000, "cost": 9000},
        {"id": "C", "net_benefit": 4000, "cost": 2000},
        {"id": "Z", "net_benefit": -6000, "cost": 0},
    ]
    assert T.best_option(options)["id"] == "C"  # tie on benefit: the cheaper one


def test_air_freight_quote_scales_with_weight(tenant) -> None:  # type: ignore[no-untyped-def]
    ctx = T.ToolContext(FakeLake(), tenant, live_news=False)  # type: ignore[arg-type]
    small = T.quote_air_freight(ctx, "BAT-6610", 10)
    large = T.quote_air_freight(ctx, "BAT-6610", 1000)
    assert large["cost"] > small["cost"] >= tenant.transport.air_fixed_cost


def test_delay_phrase_handles_early_arrivals() -> None:
    assert _delay_phrase(30) == "retard attendu d'environ 30 h"
    assert _delay_phrase(-14.2) == "avance attendue d'environ 14 h"
    assert _delay_phrase(0.4) == "arrivée attendue à l'heure"


def test_grounding_check_flags_invented_numbers() -> None:
    tools = [{"exposure": 8276575, "stockout_h": 291}]
    assert ungrounded_numbers("Exposition de 8 276 575 € et 291 h d'arrêt.", tools) == []
    assert ungrounded_numbers("Exposition de 9 999 999 €.", tools) == ["9 999 999"]


def _opt(oid: str, net: float, cost: float, lead: float) -> dict:  # type: ignore[type-arg]
    return {
        "id": oid,
        "label": f"Option {oid}",
        "mode": "air",
        "cost": cost,
        "lead_time_h": lead,
        "residual_stockout_h": 0.0,
        "avoided_exposure": net + cost,
        "net_benefit": net,
    }


def test_distant_stockout_defers_the_spending(now) -> None:  # type: ignore[no-untyped-def]
    from tower.agents.tools import _add_deferral, best_option

    options = [_opt("C", 100_000, 28_000, 30)]
    _add_deferral(options, now, hours_to_stockout=500)
    best = best_option(options)
    assert best["id"] == "W"
    assert best["cost"] == 0
    assert best["deferred_option"] == "C"
    # Launch deadline: stock-out minus lead time minus the safety margin.
    assert best["decide_by"] == (now + timedelta(hours=500 - 30 - 12)).isoformat()


def test_imminent_stockout_acts_now(now) -> None:  # type: ignore[no-untyped-def]
    from tower.agents.tools import _add_deferral, best_option

    options = [_opt("C", 100_000, 28_000, 30)]
    _add_deferral(options, now, hours_to_stockout=60)
    assert best_option(options)["id"] == "C"


def test_no_deferral_when_no_option_pays_off(now) -> None:  # type: ignore[no-untyped-def]
    from tower.agents.tools import _add_deferral

    options = [_opt("C", -5_000, 28_000, 30)]
    _add_deferral(options, now, hours_to_stockout=500)
    assert [o["id"] for o in options] == ["C"]
