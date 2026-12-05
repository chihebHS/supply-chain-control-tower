"""Gatekeeping: parse and validate a raw message against the contract of its topic."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from tower.contracts.models import CONTRACTS, Contract, DeadLetter


@dataclass(frozen=True)
class ValidationOutcome:
    message: Contract | None
    dead_letter: DeadLetter | None

    @property
    def ok(self) -> bool:
        return self.message is not None


def validate_message(topic: str, payload: dict[str, Any] | str | bytes) -> ValidationOutcome:
    """``topic`` is the logical name (``ais.positions``), without the deployment prefix."""
    raw = payload if isinstance(payload, str | bytes) else json.dumps(payload, default=str)
    raw_text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    model = CONTRACTS.get(topic)
    if model is None:
        return _reject(topic, f"no contract for topic {topic!r}", raw_text)
    try:
        return ValidationOutcome(model.model_validate_json(raw_text), None)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in exc.errors()
        )
        return _reject(topic, errors[:2000], raw_text)


def _reject(topic: str, error: str, raw: str) -> ValidationOutcome:
    return ValidationOutcome(
        None,
        DeadLetter(topic=topic, error=error, payload=raw[:10000], received_at=datetime.now(UTC)),
    )


def export_json_schemas(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for topic, model in CONTRACTS.items():
        schema = model.model_json_schema()
        schema["$id"] = f"urn:control-tower:contract:{topic}:v1"
        schema["x-topic"] = topic
        path = directory / f"{topic}.v1.schema.json"
        path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written
