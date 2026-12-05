from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from tower.contracts import validate_message
from tower.contracts.models import CONTRACTS
from tower.contracts.validation import export_json_schemas

POSITION = {
    "mmsi": "227000467",
    "name": "Vega Express",
    "lat": 51.9,
    "lon": 4.1,
    "sog_kn": 14.2,
    "cog_deg": 270.0,
    "nav_status": "under_way",
    "observed_at": "2026-12-01T12:00:00+00:00",
    "source": "market-sim",
}


def test_valid_position_passes() -> None:
    out = validate_message("ais.positions", POSITION)
    assert out.ok
    assert out.dead_letter is None


def test_out_of_range_latitude_goes_to_dead_letter() -> None:
    out = validate_message("ais.positions", {**POSITION, "lat": 123.4})
    assert not out.ok
    assert out.dead_letter is not None
    assert out.dead_letter.topic == "ais.positions"
    assert "lat" in out.dead_letter.error
    assert json.loads(out.dead_letter.payload)["lat"] == 123.4


def test_unknown_fields_are_rejected() -> None:
    assert not validate_message("ais.positions", {**POSITION, "speed": 3}).ok


def test_naive_timestamps_are_rejected() -> None:
    assert not validate_message("ais.positions", {**POSITION, "observed_at": "2026-12-01T12:00:00"}).ok


def test_unknown_topic_is_rejected() -> None:
    out = validate_message("not.a.topic", POSITION)
    assert out.dead_letter is not None
    assert "no contract" in out.dead_letter.error


def test_malformed_json_is_rejected() -> None:
    assert not validate_message("ais.positions", b"{not json").ok


def test_cdc_update_needs_after_image() -> None:
    event = {
        "op": "u",
        "source": {"connector": "erp", "tenant": "demo", "table": "inventory", "lsn": 1},
        "ts_ms": int(datetime.now(UTC).timestamp() * 1000),
        "before": {"on_hand": 3},
        "after": None,
    }
    assert not validate_message("erp.cdc", event).ok
    row = {
        "site_id": "PLT-DUI",
        "sku": "BAT-6610",
        "on_hand": 2,
        "daily_consumption": 90.0,
        "updated_at": "2026-12-01T12:00:00+00:00",
    }
    assert validate_message("erp.cdc", {**event, "before": None, "after": row}).ok
    assert not validate_message("erp.cdc", {**event, "before": None, "after": {**row, "on_hand": -5}}).ok


def test_cdc_delete_needs_before_image() -> None:
    event = {
        "op": "d",
        "source": {"connector": "erp", "tenant": "demo", "table": "shipments", "lsn": 9},
        "ts_ms": 1,
        "before": None,
    }
    assert not validate_message("erp.cdc", event).ok


def test_json_schema_export(tmp_path: Path) -> None:
    files = export_json_schemas(tmp_path)
    assert len(files) == len(CONTRACTS)
    schema = json.loads((tmp_path / "ais.positions.v1.schema.json").read_text())
    assert schema["$id"] == "urn:control-tower:contract:ais.positions:v1"
    assert schema["properties"]["lat"]["maximum"] == 90
