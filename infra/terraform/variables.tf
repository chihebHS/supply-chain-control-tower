variable "subscription_id" {
  type        = string
  description = "Azure subscription to deploy into."
}

variable "location" {
  type    = string
  default = "francecentral"
}

variable "name" {
  type        = string
  default     = "control-tower"
  description = "Base name for every resource."
}

variable "image_registry" {
  type        = string
  default     = "ghcr.io/OWNER"
  description = "Registry holding the control-tower and control-tower-web images (public GHCR by default)."
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "budget_amount" {
  type        = number
  default     = 20
  description = "Monthly budget in the subscription currency. Alerts fire at 50 %, 75 % and 100 % (10, 15 and 20 by default)."
}

variable "budget_emails" {
  type        = list(string)
  description = "Who receives the budget alerts."
}

variable "llm_api_key" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Groq (or any OpenAI-compatible) key for the agents. Empty means deterministic agents."
}

variable "slack_webhook_url" {
  type      = string
  default   = ""
  sensitive = true
}

variable "api_min_replicas" {
  type        = number
  default     = 0
  description = "0 lets the API scale to zero when nobody looks at the UI; 1 keeps the agent team listening to alerts around the clock."
}

variable "always_on" {
  type        = bool
  default     = false
  description = "false: the simulator only runs on business hours (KEDA cron scaler) and scales to zero at night and on weekends."
}

variable "business_hours" {
  type = object({ timezone = string, start = string, end = string })
  default = {
    timezone = "Europe/Paris"
    start    = "0 7 * * 1-5"
    end      = "0 20 * * 1-5"
  }
}

variable "pipeline_cron" {
  type        = string
  default     = "*/5 6-19 * * 1-5"
  description = "When the medallion pipeline job drains the bus (UTC, Container Apps job billed per run)."
}

variable "enable_azure_ml" {
  type        = bool
  default     = false
  description = "Create an Azure ML workspace and use its managed MLflow for tracking and the model registry."
}

variable "tags" {
  type = map(string)
  default = {
    project = "supply-chain-control-tower"
    owner   = "portfolio"
  }
}
