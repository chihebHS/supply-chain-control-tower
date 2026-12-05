# Serverless compute: Container Apps on the consumption plan. Long-running roles are apps;
# the medallion pipeline, drift and training are jobs that only bill while they run.

locals {
  image_app = "${var.image_registry}/control-tower:${var.image_tag}"
  image_web = "${var.image_registry}/control-tower-web:${var.image_tag}"

  mlflow_uri = var.enable_azure_ml ? local.azureml_mlflow_uri : "file:///data/state/mlruns"

  env = {
    TOWER_ENV                            = "azure"
    TOWER_BUS__BOOTSTRAP_SERVERS         = "${azurerm_eventhub_namespace.this.name}.servicebus.windows.net:9093"
    TOWER_BUS__SECURITY_PROTOCOL         = "SASL_SSL"
    TOWER_BUS__SASL_USERNAME             = "$ConnectionString"
    TOWER_LAKE__ROOT                     = "abfss://${azurerm_storage_container.lake.name}@${azurerm_storage_account.lake.name}.dfs.core.windows.net"
    TOWER_STATE_DIR                      = "/data/state"
    TOWER_MLFLOW__TRACKING_URI           = local.mlflow_uri
    TOWER_MLFLOW__FALLBACK_PATH          = "/data/state/models/champion"
    AZURE_CLIENT_ID                      = azurerm_user_assigned_identity.apps.client_id
    MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR = "false"
  }

  # Secret name -> value. Empty optional secrets are left out.
  secrets = merge(
    {
      "bus-password" = azurerm_eventhub_namespace_authorization_rule.apps.primary_connection_string
      "lake-options" = jsonencode({
        account_name = azurerm_storage_account.lake.name
        account_key  = azurerm_storage_account.lake.primary_access_key
      })
    },
    var.llm_api_key == "" ? {} : { "llm-key" = var.llm_api_key },
    var.slack_webhook_url == "" ? {} : { "slack-webhook" = var.slack_webhook_url },
  )

  secret_env = merge(
    { TOWER_BUS__SASL_PASSWORD = "bus-password", TOWER_LAKE__STORAGE_OPTIONS = "lake-options" },
    var.llm_api_key == "" ? {} : { TOWER_LLM__API_KEY = "llm-key" },
    var.slack_webhook_url == "" ? {} : { TOWER_AGENTS__SLACK_WEBHOOK_URL = "slack-webhook" },
  )

  workers = {
    world = { args = ["tower", "world"], cpu = 0.25, memory = "0.5Gi" }
  }
  jobs = {
    pipeline = { args = ["tower", "pipeline", "--once"], cron = var.pipeline_cron, cpu = 0.5, memory = "1Gi", timeout = 600 }
    drift    = { args = ["tower", "drift"], cron = "15 3 * * *", cpu = 0.5, memory = "1Gi", timeout = 900 }
  }
}

resource "azurerm_container_app_environment" "this" {
  name                       = "cae-${var.name}"
  resource_group_name        = azurerm_resource_group.this.name
  location                   = azurerm_resource_group.this.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id
  tags                       = var.tags
}

resource "azurerm_container_app_environment_storage" "state" {
  name                         = "state"
  container_app_environment_id = azurerm_container_app_environment.this.id
  account_name                 = azurerm_storage_account.lake.name
  share_name                   = azurerm_storage_share.state.name
  access_key                   = azurerm_storage_account.lake.primary_access_key
  access_mode                  = "ReadWrite"
}

# --- long-running roles ------------------------------------------------------------------

resource "azurerm_container_app" "worker" {
  for_each                     = local.workers
  name                         = "ca-${each.key}"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  dynamic "secret" {
    for_each = local.secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  template {
    min_replicas = var.always_on ? 1 : 0
    max_replicas = 1
    dynamic "custom_scale_rule" {
      for_each = var.always_on ? [] : [1]
      content {
        name             = "business-hours"
        custom_rule_type = "cron"
        metadata = {
          timezone        = var.business_hours.timezone
          start           = var.business_hours.start
          end             = var.business_hours.end
          desiredReplicas = "1"
        }
      }
    }
    container {
      name   = each.key
      image  = local.image_app
      args   = each.value.args
      cpu    = each.value.cpu
      memory = each.value.memory
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
      volume_mounts {
        name = "state"
        path = "/data/state"
      }
    }
    volume {
      name         = "state"
      storage_type = "AzureFile"
      storage_name = azurerm_container_app_environment_storage.state.name
    }
  }
}

resource "azurerm_container_app" "api" {
  name                         = "ca-api"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  dynamic "secret" {
    for_each = local.secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  ingress {
    external_enabled = false # only the web front end talks to it
    target_port      = 8040
    transport        = "http"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.api_min_replicas
    max_replicas = 1 # the incident store is SQLite on a file share: one writer
    container {
      name   = "api"
      image  = local.image_app
      args   = ["tower", "api", "--host", "0.0.0.0", "--port", "8040"]
      cpu    = 0.5
      memory = "1Gi"
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
      readiness_probe {
        transport = "HTTP"
        port      = 8040
        path      = "/api/health"
      }
      volume_mounts {
        name = "state"
        path = "/data/state"
      }
    }
    volume {
      name         = "state"
      storage_type = "AzureFile"
      storage_name = azurerm_container_app_environment_storage.state.name
    }
  }
}

resource "azurerm_container_app" "web" {
  name                         = "ca-web"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  tags                         = var.tags

  ingress {
    external_enabled = true
    target_port      = 3030
    transport        = "auto"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0
    max_replicas = 2
    container {
      name   = "web"
      image  = local.image_web
      cpu    = 0.25
      memory = "0.5Gi"
      env {
        name  = "API_URL"
        value = "http://${azurerm_container_app.api.name}"
      }
    }
    http_scale_rule {
      name                = "http"
      concurrent_requests = "50"
    }
  }
}

# --- jobs: pay per execution ---------------------------------------------------------------

resource "azurerm_container_app_job" "scheduled" {
  for_each                     = local.jobs
  name                         = "caj-${each.key}"
  resource_group_name          = azurerm_resource_group.this.name
  location                     = azurerm_resource_group.this.location
  container_app_environment_id = azurerm_container_app_environment.this.id
  replica_timeout_in_seconds   = each.value.timeout
  replica_retry_limit          = 0
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  schedule_trigger_config {
    cron_expression          = each.value.cron
    parallelism              = 1
    replica_completion_count = 1
  }

  dynamic "secret" {
    for_each = local.secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  template {
    container {
      name   = each.key
      image  = local.image_app
      args   = each.value.args
      cpu    = each.value.cpu
      memory = each.value.memory
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
      volume_mounts {
        name = "state"
        path = "/data/state"
      }
    }
    volume {
      name         = "state"
      storage_type = "AzureFile"
      storage_name = azurerm_container_app_environment_storage.state.name
    }
  }
}

# Retraining on demand: az containerapp job start -n caj-train -g rg-control-tower
resource "azurerm_container_app_job" "train" {
  name                         = "caj-train"
  resource_group_name          = azurerm_resource_group.this.name
  location                     = azurerm_resource_group.this.location
  container_app_environment_id = azurerm_container_app_environment.this.id
  replica_timeout_in_seconds   = 1800
  replica_retry_limit          = 0
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  dynamic "secret" {
    for_each = local.secrets
    content {
      name  = secret.key
      value = secret.value
    }
  }

  template {
    container {
      name   = "train"
      image  = local.image_app
      args   = ["tower", "train"]
      cpu    = 1
      memory = "2Gi"
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name        = env.key
          secret_name = env.value
        }
      }
      volume_mounts {
        name = "state"
        path = "/data/state"
      }
    }
    volume {
      name         = "state"
      storage_type = "AzureFile"
      storage_name = azurerm_container_app_environment_storage.state.name
    }
  }
}
