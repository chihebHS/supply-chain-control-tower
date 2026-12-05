# 4. The model filters, the agents reason, a human decides

**Status:** accepted

## Context

LLM calls are slow, costly and not deterministic. Calling them for every shipment on every
batch is neither affordable nor useful.

## Decision

1. An XGBoost classifier scores every shipment on every batch.
2. Only shipments above the company's alert threshold (70 % in the demo, about 1 % of traffic) raise an alert. Each shipment has at most one open incident, and there is a rate limit per hour.
3. The alert starts a LangGraph `StateGraph` with four specialised agents: investigator, impact, strategist and executive.
   - Each agent calls deterministic tools for its numbers.
   - The LLM explains, ranks and writes; it never computes.
   - A grounding check lists any figure in the narrative that appears in no tool output.
4. Spending above the approval threshold stops on an `interrupt`. The graph state is checkpointed in SQLite, so an approval can come hours later, even after a restart.
5. Without an LLM key, or when the LLM fails, every agent falls back to a deterministic narrative built from the same tool outputs.

## Consequences

- The demo works offline and is reproducible.
- With a Groq key, the reports read better, but the decision inputs are the same.
- The approval, the approver's name and the ERP command id are kept with the incident for audit.
