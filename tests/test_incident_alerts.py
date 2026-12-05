from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tower.agents.service import is_repeat_alert

T0 = datetime(2026, 12, 5, 12, tzinfo=UTC)


def _alert(p: float, hours_later: float = 0.0) -> dict:  # type: ignore[type-arg]
    return {"shipment_id": "SHP-1", "p_breach": p, "as_of": (T0 + timedelta(hours=hours_later)).isoformat()}


def test_first_alert_is_never_a_repeat() -> None:
    assert not is_repeat_alert(None, _alert(0.8), 24, 0.1)


def test_same_risk_soon_after_is_a_repeat() -> None:
    previous = {"alert": _alert(0.72)}
    assert is_repeat_alert(previous, _alert(0.74, hours_later=3), 24, 0.1)


def test_risk_jump_reopens_the_investigation() -> None:
    previous = {"alert": _alert(0.72)}
    assert not is_repeat_alert(previous, _alert(0.95, hours_later=3), 24, 0.1)


def test_cooldown_expires() -> None:
    previous = {"alert": _alert(0.72)}
    assert not is_repeat_alert(previous, _alert(0.73, hours_later=30), 24, 0.1)


def test_unreadable_previous_alert_does_not_block() -> None:
    assert not is_repeat_alert({"alert": {}}, _alert(0.8), 24, 0.1)


class _Store:
    def __init__(self, docs: list[dict]) -> None:  # type: ignore[type-arg]
        self.docs = docs

    def list(self, limit: int = 100) -> list[dict]:  # type: ignore[type-arg]
        return self.docs

    def save(self, doc: dict) -> None:  # type: ignore[type-arg]
        pass


def _deferred(deadline_h: float) -> dict:  # type: ignore[type-arg]
    return {
        "id": "INC-1",
        "shipment_id": "SHP-1",
        "status": "monitoring",
        "report": {
            "recommended_option": {"id": "W", "decide_by": (T0 + timedelta(hours=deadline_h)).isoformat()}
        },
    }


def _service(docs):  # type: ignore[no-untyped-def]
    from tower.agents.service import IncidentService

    svc = IncidentService.__new__(IncidentService)
    svc.store = _Store(docs)  # type: ignore[assignment]
    svc.calls = []  # type: ignore[attr-defined]

    async def handle_alert(alert, manual=False, trigger=None):  # type: ignore[no-untyped-def]
        svc.calls.append((alert["shipment_id"], trigger))  # type: ignore[attr-defined]
        return {"id": "INC-2"}

    svc.handle_alert = handle_alert  # type: ignore[method-assign]
    return svc


ROW = {"p_breach": 0.8, "expected_delay_h": 40.0, "value_at_risk": 1000.0, "model_version": "v2"}


def test_deferred_plan_waits_until_its_deadline_nears() -> None:
    import asyncio

    doc = _deferred(deadline_h=100)
    svc = _service([doc])
    assert asyncio.run(svc.follow_up_deferred(T0, {"SHP-1": ROW})) == 0
    assert "followed_up_by" not in doc


def test_deferred_plan_is_reopened_before_its_deadline() -> None:
    import asyncio

    doc = _deferred(deadline_h=20)
    svc = _service([doc])
    assert asyncio.run(svc.follow_up_deferred(T0, {"SHP-1": ROW})) == 1
    assert svc.calls == [("SHP-1", "follow_up")]
    assert doc["followed_up_by"] == "INC-2"
    # Only once.
    assert asyncio.run(svc.follow_up_deferred(T0, {"SHP-1": ROW})) == 0


def test_deferred_plan_of_an_arrived_shipment_is_closed() -> None:
    import asyncio

    doc = _deferred(deadline_h=20)
    svc = _service([doc])
    assert asyncio.run(svc.follow_up_deferred(T0, {})) == 0
    assert doc["followed_up_by"] == "arrived"
