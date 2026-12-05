from __future__ import annotations

import random
from datetime import UTC, datetime

import polars as pl
import pytest

from tower.tenant import Tenant, get_tenant


@pytest.fixture(scope="session")
def tenant() -> Tenant:
    return get_tenant()


@pytest.fixture
def rng() -> random.Random:
    return random.Random(7)


@pytest.fixture
def now() -> datetime:
    return datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class FakeLake:
    """In-memory stand-in for the Delta Lake: {(layer, table): DataFrame}."""

    def __init__(self, tables: dict[tuple[str, str], pl.DataFrame] | None = None) -> None:
        self.tables = tables or {}

    def read(self, layer: str, table: str) -> pl.DataFrame | None:
        return self.tables.get((layer, table))
