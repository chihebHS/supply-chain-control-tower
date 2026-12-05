"""Structured outputs of the agents and the shared graph state."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field


class Cause(BaseModel):
    factor: str = Field(description="cause courte, ex. 'Grève au port de Rotterdam'")
    evidence: str = Field(description="fait observé qui la prouve, avec les chiffres des outils")
    weight: Literal["majeur", "secondaire", "mineur"]


class Investigation(BaseModel):
    """Root-cause analyst output."""

    summary: str = Field(description="2 phrases en français : retard attendu et causes principales")
    causes: list[Cause] = Field(min_length=1, max_length=5)
    confidence: float = Field(ge=0, le=1)


class ImpactAssessment(BaseModel):
    """Business impact assessor output (figures come from the tools, not from the model)."""

    criticality: Literal["CRITIQUE", "HAUTE", "MOYENNE", "FAIBLE"]
    narrative: str = Field(description="2 à 3 phrases en français, chiffres repris des outils")


class MitigationChoice(BaseModel):
    """Mitigation planner output: one of the computed options, with the reasoning."""

    recommended_option_id: str = Field(
        description="identifiant d'une option calculée par les outils (A, B, C... ou Z)"
    )
    rationale: str = Field(description="justification en français, 2 à 3 phrases")


class ExecutiveBrief(BaseModel):
    """Action & reporting agent output."""

    title: str = Field(max_length=120)
    executive_summary: str = Field(description="3 phrases maximum, pour un directeur supply chain")
    next_steps: list[str] = Field(min_length=1, max_length=5)


class TraceStep(TypedDict, total=False):
    agent: str
    status: str  # started | tool | done | fallback | waiting | error
    message: str
    tool: str
    at: str


class IncidentState(TypedDict, total=False):
    incident_id: str
    shipment_id: str
    alert: dict[str, Any]
    risk: dict[str, Any]
    investigation: dict[str, Any]
    impact: dict[str, Any]
    plan: dict[str, Any]
    report: dict[str, Any]
    decision: dict[str, Any]
    execution: dict[str, Any]
    mode: str
    trace: Annotated[list[TraceStep], operator.add]
