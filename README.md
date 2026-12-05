# Supply Chain Control Tower

Predicts which ocean shipments will miss their delivery SLA, measures what that would cost the
factories waiting for them, and lets a team of four AI agents investigate and prepare the fix,
with a human approving the money before anything reaches the ERP.

The pipeline runs end to end on a laptop at no cost. It uses free data feeds and local
emulators of the Azure services. The same code deploys to Azure on a serverless design
with budget alerts.

```
AIS positions ─┐                                         ┌─ risk > 70 % ─▶ 4 LangGraph agents
Marine weather ├─▶ Kafka ─▶ contracts ─▶ Bronze ─▶ Silver ─▶ Gold ─▶ XGBoost ─┤                     │
GDELT news ────┤      (DLQ for bad messages)       (Delta Lake, H3)            └─ live map, Next.js   ▼
ERP CDC ───────┘                                                                        human approval
     ▲                                                                                       │
     └──────────────────────────── transfer order written back to the ERP ◀──────────────────┘
```

## What it does

1. **Ingests** four streams onto a Kafka bus:
   - vessel positions from [AISStream](https://aisstream.io), or a simulated fleet without a key;
   - wave height and wind from [Open-Meteo Marine](https://open-meteo.com) on an H3 grid along the shipping lanes;
   - strikes, port closures and canal blockages from [GDELT](https://www.gdeltproject.org);
   - Debezium-style change events from a simulated ERP (shipments, plant stock, transfer orders).
2. **Validates** every message against a Pydantic data contract. Anything that fails goes to a
   dead-letter topic and table instead of corrupting the lake. The JSON Schemas are in [`contracts/`](contracts).
3. **Builds a medallion lakehouse** on Delta Lake (delta-rs, no Spark), every 10 seconds:
   - Bronze keeps the raw payloads;
   - Silver deduplicates, merges CDC with `MERGE` on the log sequence number, and indexes positions and weather with Uber H3;
   - Gold joins vessel, weather ahead on the route, port congestion and events, and plant stock into one feature row per shipment.
4. **Scores** each shipment with two models:
   - an XGBoost classifier gives P(delay > 24 h);
   - a regressor gives the expected delay in hours.
   - Each prediction comes with its drivers (per-feature contributions).
   - The champion is served from the MLflow registry; a new version is promoted only if it beats the champion's PR-AUC on the same test set.
5. **Prices the risk**: hours of plant stock left, line-stop cost per hour and customer penalties give the money at stake if the ship is late.
   - Only the stoppage the delay causes counts as value at risk.
   - A shortage that would happen even with an on-time ship is reported apart as a structural shortage. It is a planning problem, not a transport one.
6. **Wakes the agents** when the risk crosses the company's threshold (about 1 % of shipments):

   | Agent | Job | Tools |
   |---|---|---|
   | Investigator | Why is this ship going to be late? | route weather, live GDELT search, port history |
   | Impact | Will a line stop, and what will it cost? | read-only DuckDB SQL over Gold, impact model |
   | Logistics strategist | Truck from a nearby warehouse, air freight, or do nothing | stock search, road distances, freight quotes |
   | Executive & compliance | Report, ERP transfer order, approval request | order drafting, Slack webhook |

   The graph pauses on a LangGraph `interrupt`. A manager approves or rejects the plan in the UI, with their name kept in the audit trail. The approved order goes back to the ERP over Kafka, which closes the loop. Every step can be traced in LangSmith. Without an LLM key, the agents run the same tools and numbers with a templated narrative. Each LLM answer is also checked for figures that appear in no tool output.
7. **Watches itself**:
   - Evidently compares live features with the training data;
   - real arrivals are scored against the last prediction to measure live ROC-AUC;
   - both are logged to MLflow.

## Interface

A Next.js 16 app in French, on a light nautical-chart theme. A complete user guide in French is in [`docs/mode-emploi.md`](docs/mode-emploi.md). It has six pages:

| Page | What you see |
|---|---|
| **Carte** | Live map (MapLibre, OpenFreeMap tiles) with vessels as chevrons oriented by course, H3 weather hexes, and a sonar pulse on critical ships. It also shows a watchlist, a live feed over server-sent events, and buttons to inject a storm, a dock strike or a Suez closure. |
| **Cargaisons** | Every shipment in transit, with a detail drawer: route map, risk trajectory, prediction drivers and a "mobilise the agents" button. |
| **Incidents** | The agent timeline, animated with GSAP as steps stream in, followed by causes, impact, the costed options and the approval form. |
| **Modèle** | Holdout metrics, feature importance, calibration curve, the Evidently drift analysis and live performance. |
| **Données** | Bus throughput, micro-batch timings, the medallion tables with their Delta versions, and rejected messages. |
| **Entreprise** | The company profile: decision rules, plant stock coverage, plants, customers, carriers and SKUs. |

## Built for any company

Everything specific to the company lives in one YAML file. The demo uses `config/tenants/demo-industrie.yaml`, a fictitious manufacturer called Nordvale Industries. The file holds:

- plants, with their line-stop cost per hour;
- warehouses and the SKUs they hold;
- daily consumption;
- which supply lanes feed which plant;
- carriers with their reliability;
- customers with their penalties;
- transport rates;
- the three decision rules: SLA breach hours, agent threshold, and the approval threshold for spending.

To onboard another company, copy that file and set `TOWER_TENANT`. The models, agents and UI read everything from it. They contain no company names or numbers in code.

## Run it locally

Requirements: Docker, Python 3.11 with [uv](https://docs.astral.sh/uv/), Node 24.

```bash
docker compose -f docker/compose.yaml up -d --wait   # Redpanda (Kafka), Redpanda Console, MLflow
uv sync
uv run tower train                                    # trains v1 and registers it as champion
uv run tower world                                    # terminal 1: fleet, weather, news, ERP
uv run tower pipeline                                 # terminal 2: Bronze → Silver → Gold → scores
uv run tower api                                      # terminal 3: FastAPI on :8040
npm --prefix frontend install && npm --prefix frontend run dev   # UI on http://localhost:3030
```

Everything in one command, built from the Dockerfiles:

```bash
docker compose -f docker/compose.yaml --profile app up -d --build
```

Optional keys go in `.env` (see [`.env.example`](.env.example)):

- `TOWER_LLM__API_KEY`: a free [Groq](https://console.groq.com) key for LLM agents;
- `TOWER_SOURCES__AISSTREAM_API_KEY`: real AIS traffic;
- `LANGSMITH_*`: agent tracing;
- a Slack webhook for approval requests.

Useful commands:

| Command | What it does |
|---|---|
| `tower scenario strike --port NLRTM` | Injects a disruption; the same buttons are on the map page. |
| `tower drift` | Runs the Evidently drift report. |
| `tower contracts` | Regenerates the JSON Schemas. |
| `tower lake maintain` | Runs Delta optimize and vacuum. |
| `tower reset` | Starts the world over. |

UIs:

| Service | Address |
|---|---|
| Control tower | http://localhost:3030 |
| API docs | http://localhost:8040/docs |
| MLflow | http://localhost:5000 |
| Redpanda Console | http://localhost:8088 |

## Deploy

- **Kubernetes**: Kustomize base and overlays in [`deploy/k8s`](deploy/k8s).
  - `local` runs everything in-cluster, Redpanda and MLflow included.
  - `prod` targets Event Hubs, ADLS Gen2 and GHCR images.
  - See [`deploy/README.md`](deploy/README.md).
- **Azure, serverless**: Terraform in [`infra/terraform`](infra/terraform).
  - Event Hubs carries the bus (Kafka protocol, so no code change).
  - ADLS Gen2 holds the lake; Azure Files holds state.
  - Container Apps run the simulator and API with scale to zero. Container Apps jobs run the pipeline, drift and training, billed per run.
  - Azure ML (managed MLflow) is optional.
  - Budget alerts fire at 10, 15 and 20 €.
  - See [`docs/azure.md`](docs/azure.md) and the cost breakdown in [`docs/finops.md`](docs/finops.md).
- **CI/CD** (GitHub Actions):
  - `ci` runs ruff, mypy and pytest, checks the contracts are current, then runs the frontend lint, type check and build. It also validates the Kubernetes manifests with kubeconform and runs `terraform validate`.
  - `images` builds both images, scans them with Trivy and pushes them to GHCR.
  - `deploy-azure` is a manual plan, apply or destroy through OIDC, with no stored cloud credentials.

## Stack

| Layer | Choice |
|---|---|
| Bus | Kafka API: Redpanda locally, Azure Event Hubs in the cloud; aiokafka with an idempotent producer |
| Data quality | Pydantic v2 contracts, dead-letter topic and table, JSON Schema export |
| Lakehouse | Delta Lake (delta-rs) and Polars, `MERGE` for CDC, H3 spatial joins, DuckDB for agent SQL |
| ML | XGBoost, scikit-learn, MLflow tracking and registry with a champion/challenger gate, Evidently |
| Agents | LangGraph (`StateGraph`, SQLite checkpoints, `interrupt` for human approval), LangSmith, Groq (gpt-oss) |
| API | FastAPI, server-sent events |
| UI | Next.js 16, React 19, Tailwind 4, MapLibre GL, GSAP |
| Ops | Docker, Kubernetes (Kustomize), Terraform (azurerm), GitHub Actions, Trivy |

## Repository layout

```
src/tower/
  contracts/   data contracts and validation
  bus/         Kafka client
  world/       simulated fleet, ERP and sea conditions
  ingestion/   AISStream, Open-Meteo and GDELT connectors
  lakehouse/   Bronze, Silver, Gold and the pipeline loop
  ml/          dataset, training, serving and drift
  agents/      tools, LangGraph graph and incident service
  api/         FastAPI app and live state
  features.py  feature code shared by training and serving (no skew)
  impact.py    business impact model
frontend/      Next.js control tower
config/        company configuration files
contracts/     generated JSON Schemas
deploy/k8s/    Kubernetes manifests
infra/         Terraform for Azure
docs/          architecture decisions, Azure and FinOps notes
tests/         unit tests
```

## Honest limits

- The carriers' fleet and the ERP are simulated so the demo works without accounts. Real AIS positions replace the fleet when a key is set.
- The model is trained on data generated by the same physics as the simulator:
  - weather slows ships, strikes and closures add waiting time, and carriers keep their own pace.
  - Its scores are therefore good on simulated traffic. On real traffic it should be retrained on real outcomes, which `shipment_outcomes` collects.
  - The drift page shows the gap honestly: live Open-Meteo weather does not look like the synthetic training weather.
- The API runs one replica, because the agent checkpoints live in SQLite. A Postgres checkpointer would allow more.

Architecture decisions are recorded in [`docs/adr`](docs/adr).
