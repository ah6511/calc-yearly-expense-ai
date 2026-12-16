output "http_function_name" {
  description = "Deployed HTTP Cloud Run Function name."
  value       = google_cloudfunctions2_function.http.name
}

output "http_function_uri" {
  description = "HTTPS trigger URI for the Expense AI HTTP Cloud Run Function (IAM-authenticated)."
  value       = google_cloudfunctions2_function.http.service_config[0].uri
}

output "gcs_event_function_name" {
  description = "Deployed GCS Eventarc Cloud Run Function name (null when enable_gcs_event_function = false)."
  value       = var.enable_gcs_event_function ? google_cloudfunctions2_function.gcs_event[0].name : null
}

output "data_bucket_name" {
  description = "GCS bucket used for pdfs/, criterias/, transactions/, and year_total/."
  value       = local.data_bucket_name
}

output "source_bucket_name" {
  description = "GCS bucket storing uploaded Cloud Run Function source archives."
  value       = local.source_bucket_name
}

output "runtime_service_account_email" {
  description = "Least-privilege runtime service account email attached to the Cloud Run Function(s)."
  value       = google_service_account.runtime.email
}

output "build_service_account_email" {
  description = "Least-privilege build service account email used by Cloud Build."
  value       = google_service_account.build.email
}
