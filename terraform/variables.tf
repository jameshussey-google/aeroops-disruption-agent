variable "project_id" {
  description = "Google Cloud project ID where AeroOps infrastructure is provisioned."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region for Cloud Run, Artifact Registry, and Cloud SQL."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment label (dev, staging, prod)."
  type        = string
  default     = "dev"
}

variable "container_image" {
  description = "Fully qualified Artifact Registry container image URI for AeroOps."
  type        = string
  default     = "us-central1-docker.pkg.dev/PROJECT_ID/aeroops-agents/aeroops-disruption-agent:latest"
}

variable "model_armor_template" {
  description = "Optional full resource name of a Google Cloud Model Armor template."
  type        = string
  default     = ""
}

variable "vertex_search_datastore_id" {
  description = "Optional Vertex AI Search datastore ID for Nimbus Air SOP manuals."
  type        = string
  default     = ""
}

variable "agent_engine_id" {
  description = "Optional Vertex AI Agent Engine ID enabling managed Session & Memory Bank."
  type        = string
  default     = ""
}
