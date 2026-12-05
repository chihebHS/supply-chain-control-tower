# Event Hubs exposes the Kafka protocol on port 9093, so the code that talks to Redpanda
# locally runs unchanged. Kafka needs the Standard tier (Basic has no Kafka endpoint).
resource "azurerm_eventhub_namespace" "this" {
  name                          = "evhns-${var.name}-${local.suffix}"
  resource_group_name           = azurerm_resource_group.this.name
  location                      = azurerm_resource_group.this.location
  sku                           = "Standard"
  capacity                      = 1
  auto_inflate_enabled          = false
  minimum_tls_version           = "1.2"
  public_network_access_enabled = true
  tags                          = var.tags
}

resource "azurerm_eventhub" "topics" {
  for_each          = toset(local.topics)
  name              = "tower.${each.key}"
  namespace_id      = azurerm_eventhub_namespace.this.id
  partition_count   = 2
  message_retention = 1
}

resource "azurerm_eventhub_namespace_authorization_rule" "apps" {
  name                = "apps"
  namespace_name      = azurerm_eventhub_namespace.this.name
  resource_group_name = azurerm_resource_group.this.name
  listen              = true
  send                = true
  manage              = false
}
