output "web_url" {
  value = "https://${azurerm_container_app.web.ingress[0].fqdn}"
}

output "event_hubs_namespace" {
  value = azurerm_eventhub_namespace.this.name
}

output "lake_root" {
  value = local.env.TOWER_LAKE__ROOT
}

output "mlflow_tracking_uri" {
  value = local.mlflow_uri
}
