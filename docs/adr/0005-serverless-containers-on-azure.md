# 5. Container Apps and jobs rather than AKS on Azure

**Status:** accepted

## Context

The budget is 15 to 20 a month. An AKS cluster costs more than that in idle nodes alone, while
the workload is one always-on simulator, an API used occasionally and periodic batch work.

## Decision

- Long-running roles are Container Apps on the consumption plan:
  - the API and the web front end scale to zero;
  - the simulator follows a business-hours cron scaler.
- The pipeline, drift and training are Container Apps jobs: billed per run.
- Kubernetes manifests (Kustomize) are kept for clusters that already exist, and for local testing on kind.

## Consequences

- The same image runs everywhere; the command picks the role.
- Scheduled micro-batches every 5 minutes replace the 10-second loop in the cloud. That is enough latency for a delay horizon counted in hours.
