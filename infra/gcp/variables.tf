variable "project_id" {
  type        = string
  description = "Target Google Cloud project ID."

  validation {
    condition     = length(trimspace(var.project_id)) > 0
    error_message = "project_id must be a non-empty GCP project ID."
  }
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "GCP region for the Cloud Run Function(s) and regional GCS bucket(s)."
}

variable "name_prefix" {
  type        = string
  default     = "expense-ai"
  description = "Prefix for created GCP resources (lowercase letters, digits, hyphens)."

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,28}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 3-30 lowercase alphanumeric/hyphen characters starting with a letter."
  }
}

variable "source_zip_path" {
  type        = string
  default     = "../../build/gcp-function.zip"
  description = "Local path to the packaged Cloud Run Function zip archive (created by scripts/deploy_gcp.sh)."
}

variable "existing_bucket_name" {
  type        = string
  default     = ""
  description = "Optional existing GCS bucket name for pdfs/, criterias/, transactions/, and year_total/. Leave blank to create a new private, versioned GCS bucket."
}

variable "existing_source_bucket_name" {
  type        = string
  default     = ""
  description = "Optional existing GCS bucket name for uploading zipped Cloud Run Function source archives. Leave blank to create a dedicated source bucket."
}

variable "kms_key_name" {
  type        = string
  default     = ""
  description = "Optional Cloud KMS CryptoKey resource ID for CMEK encryption on the newly created data bucket."
}

variable "manage_project_services" {
  type        = bool
  default     = true
  description = "Enable required GCP APIs automatically (set false if APIs are pre-enabled by project admins)."
}

# Cloud Run Function compute settings (parallel to AWS Lambda settings in infra/aws/template.yaml)

variable "runtime" {
  type        = string
  default     = "python313"
  description = "Cloud Run Functions Python runtime identifier (e.g. python313, python312)."
}

variable "available_memory" {
  type        = string
  default     = "1024Mi"
  description = "Memory allocation for the Cloud Run Function (e.g. 512Mi, 1024Mi, 2Gi)."
}

variable "available_cpu" {
  type        = string
  default     = "1"
  description = "vCPU allocation for the Cloud Run Function."
}

variable "timeout_seconds" {
  type        = number
  default     = 300
  description = "HTTP Cloud Run Function execution timeout in seconds (up to 3600s)."

  validation {
    condition     = var.timeout_seconds >= 30 && var.timeout_seconds <= 3600
    error_message = "timeout_seconds must be between 30 and 3600."
  }
}

variable "max_instance_count" {
  type        = number
  default     = 3
  description = "Maximum number of concurrent Cloud Run Function instances."

  validation {
    condition     = var.max_instance_count >= 1 && var.max_instance_count <= 100
    error_message = "max_instance_count must be between 1 and 100."
  }
}

variable "min_instance_count" {
  type        = number
  default     = 0
  description = "Minimum warm Cloud Run Function instances (0 scales to zero when idle)."

  validation {
    condition     = var.min_instance_count >= 0 && var.min_instance_count <= 10
    error_message = "min_instance_count must be between 0 and 10."
  }
}

variable "ingress_settings" {
  type        = string
  default     = "ALLOW_ALL"
  description = "Ingress policy for the HTTP Cloud Run Function."

  validation {
    condition     = contains(["ALLOW_ALL", "ALLOW_INTERNAL_ONLY", "ALLOW_INTERNAL_AND_GCLB"], var.ingress_settings)
    error_message = "ingress_settings must be ALLOW_ALL, ALLOW_INTERNAL_ONLY, or ALLOW_INTERNAL_AND_GCLB."
  }
}

variable "allow_unauthenticated" {
  type        = bool
  default     = false
  description = "When false (default), requires IAM authentication to invoke the HTTP Cloud Run Function (configure invoker_members). Setting true grants roles/run.invoker to allUsers and publicly exposes financial reports and LLM triggers."
}

variable "invoker_members" {
  type        = list(string)
  default     = []
  description = "Additional IAM principals granted roles/run.invoker on the HTTP function (e.g. [\"user:you@example.com\", \"serviceAccount:scheduler@proj.iam.gserviceaccount.com\"])."
}

variable "enable_gcs_event_function" {
  type        = bool
  default     = false
  description = "When true, also deploys an Eventarc GCS-triggered Cloud Run Function (cloud_run_gcs_event_handler) that processes new PDFs uploaded under pdfs/."
}

variable "gcs_event_timeout_seconds" {
  type        = number
  default     = 300
  description = "Timeout in seconds for the optional GCS-triggered Cloud Run Function (max 540s for event-driven functions)."

  validation {
    condition     = var.gcs_event_timeout_seconds >= 30 && var.gcs_event_timeout_seconds <= 540
    error_message = "gcs_event_timeout_seconds must be between 30 and 540."
  }
}

variable "gcs_event_retry_policy" {
  type        = string
  default     = "RETRY_POLICY_DO_NOT_RETRY"
  description = "Eventarc retry policy for the GCS-triggered function (RETRY_POLICY_DO_NOT_RETRY recommended to avoid repeated LLM charges on bad PDFs)."

  validation {
    condition     = contains(["RETRY_POLICY_DO_NOT_RETRY", "RETRY_POLICY_RETRY"], var.gcs_event_retry_policy)
    error_message = "gcs_event_retry_policy must be RETRY_POLICY_DO_NOT_RETRY or RETRY_POLICY_RETRY."
  }
}

# Application / LLM settings (parallel to infra/aws/template.yaml)

variable "llm_provider" {
  type        = string
  default     = "gemini"
  description = "Active LLM provider for statement transaction extraction."

  validation {
    condition     = contains(["openai", "claude", "gemini"], var.llm_provider)
    error_message = "llm_provider must be one of: openai, claude, gemini."
  }
}

variable "max_retries" {
  type        = number
  default     = 3
  description = "Maximum structured-output validation retries per statement."

  validation {
    condition     = var.max_retries >= 0 && var.max_retries <= 10
    error_message = "max_retries must be between 0 and 10."
  }
}

variable "max_tokens" {
  type        = number
  default     = 16384
  description = "Maximum output tokens per LLM completion."

  validation {
    condition     = var.max_tokens >= 256 && var.max_tokens <= 65536
    error_message = "max_tokens must be between 256 and 65536."
  }
}

variable "openai_model_id" {
  type        = string
  default     = "gpt-4o-mini"
  description = "OpenAI model ID when llm_provider = \"openai\"."
}

variable "openai_reasoning_effort" {
  type        = string
  default     = ""
  description = "Optional OpenAI reasoning effort (none | minimal | low | medium | high | xhigh)."

  validation {
    condition     = contains(["", "none", "minimal", "low", "medium", "high", "xhigh"], var.openai_reasoning_effort)
    error_message = "Invalid openai_reasoning_effort value."
  }
}

variable "claude_model_id" {
  type        = string
  default     = "claude-sonnet-4-6"
  description = "Anthropic model ID when llm_provider = \"claude\"."
}

variable "claude_thinking_effort" {
  type        = string
  default     = ""
  description = "Optional adaptive thinking effort for Claude 4.6+ (low | medium | high | max)."

  validation {
    condition     = contains(["", "low", "medium", "high", "max"], var.claude_thinking_effort)
    error_message = "Invalid claude_thinking_effort value."
  }
}

variable "gemini_model_id" {
  type        = string
  default     = "gemini-4-neon"
  description = "Google Gemini model ID when llm_provider = \"gemini\"."
}

variable "gemini_thinking_level" {
  type        = string
  default     = ""
  description = "Optional Gemini thinking level (MINIMAL | LOW | MEDIUM | HIGH | XHIGH)."

  validation {
    condition     = contains(["", "MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"], var.gemini_thinking_level)
    error_message = "Invalid gemini_thinking_level value."
  }
}

variable "typesafe_default_model" {
  type        = string
  default     = "jev-latest"
  description = "TypeSafe AI System One model name."
}

variable "typesafe_max_concurrency" {
  type        = number
  default     = 5
  description = "Maximum concurrent TypeSafe classification requests per statement."

  validation {
    condition     = var.typesafe_max_concurrency >= 1 && var.typesafe_max_concurrency <= 50
    error_message = "typesafe_max_concurrency must be between 1 and 50."
  }
}

variable "single_file_mode" {
  type        = bool
  default     = false
  description = "Process only single_file_mode_pdf_name when true."
}

variable "single_file_mode_pdf_name" {
  type        = string
  default     = "20251125-statements-8506-.pdf"
  description = "Target PDF filename/key when single_file_mode = true."
}

variable "log_level" {
  type        = string
  default     = "INFO"
  description = "Application log verbosity."

  validation {
    condition     = contains(["DEBUG", "INFO", "WARNING", "ERROR"], var.log_level)
    error_message = "log_level must be DEBUG, INFO, WARNING, or ERROR."
  }
}

# Secret Manager secret IDs (store secret values out-of-band in Secret Manager — never in tfvars)

variable "typesafe_api_key_secret_id" {
  type        = string
  description = "Secret Manager secret ID holding TYPESAFE_API_KEY."

  validation {
    condition     = length(trimspace(var.typesafe_api_key_secret_id)) > 0
    error_message = "typesafe_api_key_secret_id is required."
  }
}

variable "gemini_api_key_secret_id" {
  type        = string
  default     = ""
  description = "Optional Secret Manager secret ID holding GEMINI_API_KEY (required when llm_provider = \"gemini\")."
}

variable "anthropic_api_key_secret_id" {
  type        = string
  default     = ""
  description = "Optional Secret Manager secret ID holding ANTHROPIC_API_KEY (required when llm_provider = \"claude\")."
}

variable "openai_api_key_secret_id" {
  type        = string
  default     = ""
  description = "Optional Secret Manager secret ID holding OPENAI_API_KEY (required when llm_provider = \"openai\")."
}
