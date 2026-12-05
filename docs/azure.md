# Deploying to Azure

The deployment is manual by design: it costs money while it exists (see [finops.md](finops.md)).

## One-time setup

1. **State storage for Terraform**: a resource group, a storage account and a `tfstate` container.

   ```bash
   az group create -n rg-tfstate -l francecentral
   az storage account create -n sttfstate$RANDOM -g rg-tfstate --sku Standard_LRS --allow-blob-public-access false
   az storage container create -n tfstate --account-name <that account> --auth-mode login
   ```

2. **An identity for GitHub Actions**: an Entra ID app registration with a federated credential
   for this repository's `azure` environment.
   - Give it Contributor on the subscription.
   - Give it User Access Administrator as well; Terraform needs it to grant the apps their roles.
3. **Repository settings**, in the `azure` environment:

   | Kind | Names |
   |---|---|
   | Variables | `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `TFSTATE_RESOURCE_GROUP`, `TFSTATE_STORAGE_ACCOUNT` |
   | Variables | `BUDGET_EMAILS`, as a JSON list, for example `["ops@example.com"]` |
   | Secret (optional) | `LLM_API_KEY` |

4. **Container images**: push to `main` once. The `images` workflow publishes
   `ghcr.io/<owner>/control-tower` and `control-tower-web`. Make both packages public, or add
   registry credentials to the container apps.

## Deploy, demo, destroy

Run the **deploy-azure** workflow:

1. `plan`;
2. then `apply`;
3. and `destroy` when the demo is over.

The `web_url` output is the public address of the control tower.

From a workstation instead:

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars   # subscription, e-mails, image registry
cp backend.hcl.example backend.hcl
terraform init -backend-config=backend.hcl
terraform apply
```

The first time, train a model into the environment:

```bash
az containerapp job start -n caj-train -g rg-control-tower
```

## What gets created

| Resource | Role |
|---|---|
| Event Hubs namespace (Standard) with nine event hubs `tower.*` | Kafka bus |
| Storage account with hierarchical namespace: container `lake`, file share `state` | Delta Lake; incident store, simulator snapshot, models, reports |
| Container Apps environment | Apps `ca-world`, `ca-api` (internal), `ca-web` (public) |
| Container Apps jobs | `caj-pipeline` (cron), `caj-drift` (daily), `caj-train` (manual) |
| User-assigned identity | Blob Data Contributor on the lake, AzureML Data Scientist when Azure ML is on |
| Log Analytics workspace | Capped at 0.15 GB a day |
| Consumption budget | Alerts at 50 %, 75 % and 100 %, plus a forecast alert |
| Optional Azure ML workspace | With Key Vault and Application Insights; managed MLflow tracking and registry |
