# 3. Delta Lake with delta-rs and Polars instead of Spark

**Status:** accepted

## Context

A few hundred messages per second, and tables of thousands to millions of rows. A Spark
cluster would dominate both the cost and the start-up time without being needed.

## Decision

- Delta Lake tables are written with delta-rs (`deltalake`), and transformed with Polars.
- Silver applies CDC with `MERGE` keyed on the business id, ordered by the log sequence number, with a delete flag.
- Spatial joins use H3 cell ids:
  - weather at resolution 2 along the lanes;
  - vessels at resolution 7, with their resolution 2 parent, so the vessel-to-weather join is an equality join.
- The agents query Gold through DuckDB, read-only and SELECT only.

## Consequences

- The pipeline runs in one small container, with micro-batches of 0.3 to 1.5 seconds.
- The tables stay readable by Spark, Fabric or Databricks if the volume ever justifies them.
- Each table has a single writer, the pipeline. Concurrent writers would need a locking provider.
