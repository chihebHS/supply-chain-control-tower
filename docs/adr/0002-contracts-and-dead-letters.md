# 2. Data contracts at the edge, with a dead-letter queue

**Status:** accepted

## Context

Four sources of very different quality feed the lake: crowd-sourced AIS, a weather API, news
and ERP change events. A single malformed position, such as a latitude of 123.4, must not
poison features, models or dashboards.

## Decision

- Every topic has a Pydantic v2 model with strict fields (`extra="forbid"`), ranges and timezone-aware timestamps.
- CDC events are checked twice: their Debezium envelope, then the row image of the table they change.
- Validation happens when a message is published and again when it is consumed. Failures are written to the `dlq` topic and the `silver.dead_letters` table, with the error and the raw payload.
- The JSON Schemas are generated into `contracts/`, and CI fails if they drift from the code.

## Consequences

- Downstream code can trust its inputs.
- The simulator deliberately injects 0.2 % of defects, so the dead-letter path is always exercised and visible in the UI.
