from __future__ import annotations

from tower.features import FEATURES
from tower.ml.dataset import generate


def test_generator_is_reproducible_and_complete() -> None:
    a = generate(400, seed=5)
    b = generate(400, seed=5)
    assert a.equals(b)
    assert set(FEATURES) <= set(a.columns)
    assert a.select(FEATURES).null_count().sum_horizontal().item() == 0


def test_breach_rate_is_realistic() -> None:
    df = generate(4000, seed=11)
    label = next(c for c in ("breached", "breach", "label") if c in df.columns)
    rate = df[label].cast(float).mean()
    assert 0.04 < rate < 0.2  # SLA breaches are the exception, not the rule
