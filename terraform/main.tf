locals {
  service_name = "aeroops-disruption-agent"

  required_apis = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudtrace.googleapis.com",
    "discoveryengine.googleapis.com",
    "dlp.googleapis.com",
    "logging.googleapis.com",
    "modelarmor.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "sqladmin.googleapis.com",
  ])

  runtime_iam_roles = toset([
    "roles/aiplatform.user",
    "roles/cloudsql.client",
    "roles/cloudtrace.agent",
    "roles/discoveryengine.viewer",
    "roles/dlp.user",
    "roles/logging.logWriter",
    "roles/modelarmor.user",
    "roles/secretmanager.secretAccessor",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each = local.required_apis

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# Least-privilege runtime identity for the AeroOps ADK Cloud Run service
resource "google_service_account" "aeroops_runtime" {
  account_id   = "aeroops-agent-sa"
  display_name = "AeroOps Disruption Agent Runtime Service Account"
  description  = "Least-privilege identity for Nimbus Air AeroOps ADK multi-agent system."
}

resource "google_project_iam_member" "aeroops_runtime_roles" {
  for_each = local.runtime_iam_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.aeroops_runtime.email}"

  depends_on = [google_project_service.enabled_apis]
}

# Artifact Registry repository for container builds
resource "google_artifact_registry_repository" "aeroops_images" {
  location      = var.region
  repository_id = "aeroops-agents"
  description   = "Container registry for AeroOps ADK-Python images"
  format        = "DOCKER"

  depends_on = [google_project_service.enabled_apis]
}

# Secret Manager containers (secret versions are populated out-of-band; never committed to Git)
resource "google_secret_manager_secret" "session_db_url" {
  secret_id = "aeroops-session-db-url"

  replication {
    auto {}
  }

  labels = {
    app         = local.service_name
    environment = var.environment
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret" "ops_api_token" {
  secret_id = "aeroops-ops-api-token"

  replication {
    auto {}
  }

  labels = {
    app         = local.service_name
    environment = var.environment
  }

  depends_on = [google_project_service.enabled_apis]
}

# Persistent Cloud SQL PostgreSQL instance for ADK DatabaseSessionService
resource "google_sql_database_instance" "sessions" {
  name                = "aeroops-sessions-${var.environment}"
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.environment == "prod"

  settings {
    tier = "db-f1-micro"

    backup_configuration {
      enabled = true
    }

    ip_configuration {
      ipv4_enabled = true
    }
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_sql_database" "aeroops_sessions_db" {
  name     = "aeroops_sessions"
  instance = google_sql_database_instance.sessions.name
}

# Cloud Run v2 deployment hosting the ADK API server with Secret Manager & OTel enabled
resource "google_cloud_run_v2_service" "aeroops_api" {
  name     = "${local.service_name}-${var.environment}"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.aeroops_runtime.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.sessions.connection_name]
      }
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "TRUE"
      }
      env {
        name  = "AEROOPS_USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name  = "AEROOPS_ENABLE_CLOUD_TRACE"
        value = "true"
      }
      env {
        name  = "AEROOPS_ENABLE_CLOUD_DLP"
        value = "true"
      }
      env {
        name  = "AEROOPS_FAST_MODEL"
        value = "gemini-2.5-flash"
      }
      env {
        name  = "AEROOPS_REASONING_MODEL"
        value = "gemini-2.5-pro"
      }
      env {
        name  = "AEROOPS_MODEL_ARMOR_TEMPLATE"
        value = var.model_armor_template
      }
      env {
        name  = "AEROOPS_VERTEX_SEARCH_DATASTORE_ID"
        value = var.vertex_search_datastore_id
      }
      env {
        name  = "AEROOPS_AGENT_ENGINE_ID"
        value = var.agent_engine_id
      }
      env {
        name = "AEROOPS_SESSION_DB_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_iam_member.aeroops_runtime_roles,
    google_secret_manager_secret.session_db_url,
    google_sql_database.aeroops_sessions_db,
  ]
}
