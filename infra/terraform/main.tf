locals {
  # Storage accounts: 3-24 lowercase letters and digits, globally unique.
  compact = substr(replace(lower(var.name), "/[^a-z0-9]/", ""), 0, 14)
  suffix  = substr(sha1(azurerm_resource_group.this.id), 0, 6)
  topics  = ["ais.positions", "weather.observations", "geo.events", "erp.cdc", "control.scenarios", "erp.commands", "risk.scores", "risk.alerts", "dlq"]
}

resource "azurerm_resource_group" "this" {
  name     = "rg-${var.name}"
  location = var.location
  tags     = var.tags
}

# Container Apps need a Log Analytics workspace. Capped so logs can never blow the budget.
resource "azurerm_log_analytics_workspace" "this" {
  name                = "log-${var.name}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.15 # about 4.5 GB a month, inside the 5 GB free allowance
  tags                = var.tags
}

resource "azurerm_user_assigned_identity" "apps" {
  name                = "id-${var.name}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  tags                = var.tags
}
