output "cloud_run_service_uri" {
  description = "HTTPS endpoint of the deployed AeroOps ADK Cloud Run service."
  value       = google_cloud_run_v2_service.aeroops_api.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege runtime service account attached to AeroOps."
  value       = google_service_account.aeroops_runtime.email
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository path for AeroOps builds."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.aeroops_images.repository_id}"
}

output "cloud_sql_connection_name" {
  description = "Cloud SQL connection name backing persistent ADK sessions."
  value       = google_sql_database_instance.sessions.connection_name
}

output "session_db_secret_name" {
  description = "Secret Manager resource ID storing the ADK session database URL."
  value       = google_secret_manager_secret.session_db_url.secret_id
}
