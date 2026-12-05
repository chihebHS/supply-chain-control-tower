# FinOps: what the Azure deployment costs

Target: **15 to 20 per month**, with alerts at 10, 15 and 20 (Terraform `budget.tf`, 50 %, 75 %
and 100 % of `budget_amount`, plus a forecast alert).

The figures below are estimates from public list prices (pay-as-you-go, West Europe,
December 2026). Prices change, so check the Azure pricing calculator before relying on them.

## Design choices that keep the bill small

| Choice | Effect |
|---|---|
| Container Apps on the consumption plan, not AKS | No idle nodes. The monthly free grant (180 000 vCPU-seconds, 360 000 GiB-seconds) absorbs most of the compute. |
| API and web scale to zero (`api_min_replicas = 0`) | Paid only while someone has the UI open. |
| Simulator on business hours only (`always_on = false`) | A KEDA cron scaler starts it at 07:00 and stops it at 20:00 on weekdays. |
| Pipeline, drift and training as Container Apps jobs | Billed per execution. The pipeline drains the bus every 5 minutes during the day. |
| Delta Lake on ADLS Gen2, LRS, Bronze tiered to cool after 30 days | Storage stays under 1 a month. |
| Log Analytics capped at 0.15 GB a day | Stays inside the 5 GB monthly free allowance; logs can never surprise the bill. |
| Azure ML workspace off by default | MLflow runs go to the state share. Turn on `enable_azure_ml` only for the demo of the managed registry. |
| Deterministic agent fallback and a free Groq tier | LLM calls cost nothing. The ML model filters out about 99 % of shipments before an LLM ever runs. |

## Estimated monthly cost

| Item | Always on (24/7) | Business hours (default) |
|---|---|---|
| Event Hubs Standard, 1 throughput unit (Kafka endpoint) | ~22 | ~22 while the namespace exists |
| Container Apps: simulator, API, web | ~9 | ~2 |
| Container Apps jobs: pipeline, drift | ~5 | ~2 |
| Storage: ADLS Gen2 and Azure Files | <1 | <1 |
| Log Analytics | 0 (free allowance) | 0 |
| **Total** | **~37** | **~27 if left running all month** |

Event Hubs is the fixed floor. The Basic tier has no Kafka endpoint, and Standard is billed
for every hour the namespace exists, whether or not messages flow. Two ways to meet the target:

1. **Demo windows (recommended).** Run `deploy-azure` with `apply` before a demo and
   `destroy` after it. Two demo weeks a month come to about 12, and the free tier covers
   most of the compute.
2. **Cheaper bus.** Point the Kafka settings at a Kafka-compatible broker of your own
   (for example Redpanda as a container with a persistent volume). This trades the managed
   service for about 4 a month of compute. The code does not change, only the `TOWER_BUS__*` settings.

The budget alerts are the safety net in both cases. Left running by mistake, the environment
sends the 15 alert during the third week and the 20 alert before the month ends.

## Local and CI: zero

- The local stack uses free emulators: Redpanda, MLflow and the file system as the lake.
- The data feeds (Open-Meteo, GDELT and the AISStream free key) and Groq's free tier cost nothing.
- GitHub Actions and GHCR are free for public repositories.
