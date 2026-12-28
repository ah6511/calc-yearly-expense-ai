locals {
  create_data_bucket   = trimspace(var.existing_bucket_name) == ""
  create_source_bucket = trimspace(var.existing_source_bucket_name) == ""

  data_bucket_name = (
    local.create_data_bucket
    ? google_storage_bucket.expense_data[0].name
    : trimspace(var.existing_bucket_name)
  )

  source_bucket_name = (
    local.create_source_bucket
    ? google_storage_bucket.source_code[0].name
    : trimspace(var.existing_source_bucket_name)
  )

  base_apis = [
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudfunctions.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
  ]

  event_apis = var.enable_gcs_event_function ? [
    "eventarc.googleapis.com",
    "pubsub.googleapis.com",
  ] : []

  required_apis = var.manage_project_services ? toset(concat(local.base_apis, local.event_apis)) : toset([])

  raw_secret_env_vars = {
    TYPESAFE_API_KEY  = trimspace(var.typesafe_api_key_secret_id)
    GEMINI_API_KEY    = trimspace(var.gemini_api_key_secret_id)
    ANTHROPIC_API_KEY = trimspace(var.anthropic_api_key_secret_id)
    OPENAI_API_KEY    = trimspace(var.openai_api_key_secret_id)
  }

  secret_env_vars = {
    for env_key, secret_id in local.raw_secret_env_vars :
    env_key => secret_id if secret_id != ""
  }

  common_env_vars = {
    RUN_ENV                   = "cloud"
    CLOUD_PROVIDER            = "gcp"
    GCS_BUCKET_NAME           = local.data_bucket_name
    GCP_PROJECT               = var.project_id
    LLM_PROVIDER              = var.llm_provider
    MAX_RETRIES               = tostring(var.max_retries)
    MAX_TOKENS                = tostring(var.max_tokens)
    OPENAI_MODEL_ID           = var.openai_model_id
    OPENAI_REASONING_EFFORT   = var.openai_reasoning_effort
    CLAUDE_MODEL_ID           = var.claude_model_id
    CLAUDE_THINKING_EFFORT    = var.claude_thinking_effort
    GEMINI_MODEL_ID           = var.gemini_model_id
    GEMINI_THINKING_LEVEL     = var.gemini_thinking_level
    TYPESAFE_DEFAULT_MODEL    = var.typesafe_default_model
    TYPESAFE_MAX_CONCURRENCY  = tostring(var.typesafe_max_concurrency)
    SINGLE_FILE_MODE          = tostring(var.single_file_mode)
    SINGLE_FILE_MODE_PDF_NAME = var.single_file_mode_pdf_name
    LOG_LEVEL                 = var.log_level
  }
}

resource "random_id" "bucket_suffix" {
  byte_length = 4
}

# 1. Enable required GCP APIs (never disabled on destroy to protect shared project services)
resource "google_project_service" "required" {
  for_each = local.required_apis

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# 2. Private, versioned GCS data bucket (parallel to ExpenseDataBucket in infra/aws/template.yaml)
resource "google_storage_bucket" "expense_data" {
  count = local.create_data_bucket ? 1 : 0

  name                        = "${var.name_prefix}-data-${random_id.bucket_suffix.hex}"
  project                     = var.project_id
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  dynamic "encryption" {
    for_each = trimspace(var.kms_key_name) != "" ? [1] : []
    content {
      default_kms_key_name = trimspace(var.kms_key_name)
    }
  }

  depends_on = [google_project_service.required]
}

# 3. Private GCS bucket for Cloud Run Function source archives
resource "google_storage_bucket" "source_code" {
  count = local.create_source_bucket ? 1 : 0

  name                        = "${var.name_prefix}-source-${random_id.bucket_suffix.hex}"
  project                     = var.project_id
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  versioning {
    enabled = true
  }

  lifecycle_rule {
    condition {
      age = 30
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.required]
}

# Upload packaged function archive with content hash so code updates always trigger redeploy
resource "google_storage_bucket_object" "function_source" {
  name   = "releases/gcp-function-${filemd5(var.source_zip_path)}.zip"
  bucket = local.source_bucket_name
  source = var.source_zip_path
}

# 4. Dedicated least-privilege runtime service account
resource "google_service_account" "runtime" {
  account_id   = "${var.name_prefix}-runtime"
  display_name = "Expense AI Cloud Run Function Runtime SA"
  project      = var.project_id
}

resource "google_storage_bucket_iam_member" "runtime_data_bucket" {
  bucket = local.data_bucket_name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_secret_manager_secret_iam_member" "runtime_secrets" {
  for_each = local.secret_env_vars

  project   = var.project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"

  depends_on = [google_project_service.required]
}

resource "google_project_iam_member" "runtime_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

# 5. Dedicated least-privilege build service account (avoids broad default Compute SA)
resource "google_service_account" "build" {
  account_id   = "${var.name_prefix}-build"
  display_name = "Expense AI Cloud Run Function Build SA"
  project      = var.project_id
}

resource "google_project_iam_member" "build_builder" {
  project = var.project_id
  role    = "roles/cloudbuild.builds.builder"
  member  = "serviceAccount:${google_service_account.build.email}"
}

resource "google_storage_bucket_iam_member" "build_source_reader" {
  bucket = local.source_bucket_name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.build.email}"
}

# 6. Primary HTTP Cloud Run Function (parallel to ExpenseAiFunction in infra/aws/template.yaml)
resource "google_cloudfunctions2_function" "http" {
  name        = "${var.name_prefix}-http"
  location    = var.region
  project     = var.project_id
  description = "Extracts, classifies, and sums bank statement expenses from GCS (HTTP trigger)."

  build_config {
    runtime         = var.runtime
    entry_point     = "cloud_run_handler"
    service_account = google_service_account.build.id

    source {
      storage_source {
        bucket = local.source_bucket_name
        object = google_storage_bucket_object.function_source.name
      }
    }
  }

  service_config {
    max_instance_count             = var.max_instance_count
    min_instance_count             = var.min_instance_count
    available_memory               = var.available_memory
    available_cpu                  = var.available_cpu
    timeout_seconds                = var.timeout_seconds
    ingress_settings               = var.ingress_settings
    all_traffic_on_latest_revision = true
    service_account_email          = google_service_account.runtime.email
    environment_variables          = local.common_env_vars

    dynamic "secret_environment_variables" {
      for_each = local.secret_env_vars
      content {
        key        = secret_environment_variables.key
        project_id = var.project_id
        secret     = secret_environment_variables.value
        version    = "latest"
      }
    }
  }

  depends_on = [
    google_project_service.required,
    google_storage_bucket_iam_member.runtime_data_bucket,
    google_secret_manager_secret_iam_member.runtime_secrets,
    google_project_iam_member.runtime_log_writer,
    google_project_iam_member.build_builder,
    google_storage_bucket_iam_member.build_source_reader,
  ]
}

# Public unauthenticated access for the HTTP function when allow_unauthenticated = true
resource "google_cloud_run_service_iam_member" "http_public_invoker" {
  count = var.allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = google_cloudfunctions2_function.http.location
  service  = google_cloudfunctions2_function.http.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Explicit IAM invokers for the HTTP function
resource "google_cloud_run_service_iam_member" "http_invokers" {
  for_each = toset([
    for member in var.invoker_members : member
    if !(var.allow_unauthenticated && member == "allUsers")
  ])

  project  = var.project_id
  location = google_cloudfunctions2_function.http.location
  service  = google_cloudfunctions2_function.http.name
  role     = "roles/run.invoker"
  member   = each.value
}

# 7. Optional Eventarc GCS-triggered Cloud Run Function (processes new PDFs under pdfs/)
data "google_storage_project_service_account" "gcs" {
  count   = var.enable_gcs_event_function ? 1 : 0
  project = var.project_id
}

resource "google_project_iam_member" "gcs_pubsub_publisher" {
  count = var.enable_gcs_event_function ? 1 : 0

  project = var.project_id
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${data.google_storage_project_service_account.gcs[0].email_address}"

  depends_on = [google_project_service.required]
}

resource "google_project_iam_member" "eventarc_receiver" {
  count = var.enable_gcs_event_function ? 1 : 0

  project = var.project_id
  role    = "roles/eventarc.eventReceiver"
  member  = "serviceAccount:${google_service_account.runtime.email}"

  depends_on = [google_project_iam_member.gcs_pubsub_publisher]
}

resource "google_cloudfunctions2_function" "gcs_event" {
  count = var.enable_gcs_event_function ? 1 : 0

  name        = "${var.name_prefix}-gcs-event"
  location    = var.region
  project     = var.project_id
  description = "Processes newly uploaded bank statement PDFs in GCS via Eventarc."

  build_config {
    runtime         = var.runtime
    entry_point     = "cloud_run_gcs_event_handler"
    service_account = google_service_account.build.id

    source {
      storage_source {
        bucket = local.source_bucket_name
        object = google_storage_bucket_object.function_source.name
      }
    }
  }

  service_config {
    max_instance_count             = var.max_instance_count
    min_instance_count             = 0
    available_memory               = var.available_memory
    available_cpu                  = var.available_cpu
    timeout_seconds                = var.gcs_event_timeout_seconds
    ingress_settings               = "ALLOW_INTERNAL_ONLY"
    all_traffic_on_latest_revision = true
    service_account_email          = google_service_account.runtime.email
    environment_variables          = local.common_env_vars

    dynamic "secret_environment_variables" {
      for_each = local.secret_env_vars
      content {
        key        = secret_environment_variables.key
        project_id = var.project_id
        secret     = secret_environment_variables.value
        version    = "latest"
      }
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.storage.object.v1.finalized"
    retry_policy          = var.gcs_event_retry_policy
    service_account_email = google_service_account.runtime.email

    event_filters {
      attribute = "bucket"
      value     = local.data_bucket_name
    }
  }

  depends_on = [
    google_project_service.required,
    google_storage_bucket_iam_member.runtime_data_bucket,
    google_secret_manager_secret_iam_member.runtime_secrets,
    google_project_iam_member.runtime_log_writer,
    google_project_iam_member.build_builder,
    google_storage_bucket_iam_member.build_source_reader,
    google_project_iam_member.eventarc_receiver,
  ]
}

resource "google_cloud_run_service_iam_member" "gcs_event_invoker" {
  count = var.enable_gcs_event_function ? 1 : 0

  project  = var.project_id
  location = google_cloudfunctions2_function.gcs_event[0].location
  service  = google_cloudfunctions2_function.gcs_event[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.runtime.email}"
}
