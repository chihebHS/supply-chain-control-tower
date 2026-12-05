# 1. One Kafka protocol from laptop to cloud

**Status:** accepted

## Context

The platform must run for free on a laptop and deploy to Azure without code changes. Azure
Event Hubs speaks the Kafka protocol, and Redpanda is a single-binary Kafka broker that starts
in seconds.

## Decision

Every producer and consumer uses aiokafka against a Kafka endpoint. Only the settings differ
between environments:

- **Local:** Redpanda, PLAINTEXT.
- **Azure:** Event Hubs on port 9093, SASL_SSL, with `$ConnectionString` as the user name.

Topic names carry a prefix (`tower.`). Terraform creates one event hub per topic.

## Consequences

- The same integration path is exercised locally and in the cloud.
- Event Hubs Standard is required, because Basic has no Kafka endpoint. It is the largest fixed cost; see [finops.md](../finops.md).
- Topic administration (`ensure_topics`) only runs locally. In Azure, Terraform owns the topics.
