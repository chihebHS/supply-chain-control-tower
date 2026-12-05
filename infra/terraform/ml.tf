# Optional Azure ML workspace: managed MLflow tracking server and model registry.
# Off by default; without it the jobs log MLflow runs to the state file share.

data "azurerm_client_config" "current" {}

resource "azurerm_application_insights" "ml" {
  count               = var.enable_azure_ml ? 1 : 0
  name                = "appi-${var.name}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  workspace_id        = azurerm_log_analytics_workspace.this.id
  application_type    = "other"
  tags                = var.tags
}

resource "azurerm_key_vault" "ml" {
  count                      = var.enable_azure_ml ? 1 : 0
  name                       = "kv-${local.compact}-${local.suffix}"
  resource_group_name        = azurerm_resource_group.this.name
  location                   = azurerm_resource_group.this.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  purge_protection_enabled   = false
  soft_delete_retention_days = 7
  tags                       = var.tags
}

resource "azurerm_machine_learning_workspace" "this" {
  count                   = var.enable_azure_ml ? 1 : 0
  name                    = "mlw-${var.name}"
  resource_group_name     = azurerm_resource_group.this.name
  location                = azurerm_resource_group.this.location
  application_insights_id = azurerm_application_insights.ml[0].id
  key_vault_id            = azurerm_key_vault.ml[0].id
  storage_account_id      = azurerm_storage_account.lake.id
  tags                    = var.tags

  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_role_assignment" "ml_apps" {
  count                = var.enable_azure_ml ? 1 : 0
  scope                = azurerm_machine_learning_workspace.this[0].id
  role_definition_name = "AzureML Data Scientist"
  principal_id         = azurerm_user_assigned_identity.apps.principal_id
}

locals {
  azureml_mlflow_uri = var.enable_azure_ml ? join("", [
    "azureml://${var.location}.api.azureml.ms/mlflow/v1.0",
    "/subscriptions/${var.subscription_id}",
    "/resourceGroups/${azurerm_resource_group.this.name}",
    "/providers/Microsoft.MachineLearningServices/workspaces/${azurerm_machine_learning_workspace.this[0].name}",
  ]) : ""
}
