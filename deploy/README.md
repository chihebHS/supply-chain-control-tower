# Kubernetes

```
deploy/k8s/
  base/                  app workloads: world, pipeline, api, web, drift and train jobs, ingress
  components/platform/   in-cluster Redpanda and MLflow (local only)
  overlays/local/        kind, minikube or Docker Desktop
  overlays/prod/         managed cluster against Event Hubs, ADLS Gen2 and GHCR images
```

## Local cluster (kind)

```bash
docker build -t control-tower:local .
docker build -t control-tower-web:local frontend
kind create cluster --name tower
kind load docker-image control-tower:local control-tower-web:local --name tower
kubectl apply -f https://kind.sigs.k8s.io/examples/ingress/deploy-ingress-nginx.yaml
kubectl create namespace control-tower
kubectl -n control-tower create secret generic tower-secrets --from-env-file=.env   # optional
kubectl apply -k deploy/k8s/overlays/local
kubectl -n control-tower port-forward svc/web 3030:3030
```

Then train a first model inside the cluster:

```bash
kubectl -n control-tower create job train-now --from=cronjob/train
```

Until it finishes, the API serves the baked-in model copied to the volume by the `seed-model` init container.

## Design notes

- **Singletons.** `world`, `pipeline` and `api` run one replica with the `Recreate` strategy.
  - The world owns the simulation state.
  - The pipeline is the only writer of each Delta table.
  - The API keeps agent checkpoints in SQLite.
  - The `web` front end is stateless and runs two replicas.
- **Shared volume.** All Python workloads mount `tower-data` at `/data`.
  - On a single node, ReadWriteOnce is enough.
  - The prod overlay switches to ReadWriteMany on Azure Files. With `TOWER_LAKE__ROOT` on `abfss://`, the lake itself lives in ADLS Gen2.
- **Security.**
  - Non-root user 10001, no privilege escalation, all capabilities dropped, `RuntimeDefault` seccomp.
  - Read-only root file system for the web pods.
  - Secrets come from the optional `tower-secrets` Secret, never from the manifests.
- **Live updates.** The ingress turns proxy buffering off, so server-sent events reach the browser immediately.
