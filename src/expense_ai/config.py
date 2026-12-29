"""Centralized application settings loaded from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed and validated application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "expense-ai"
    log_level: str = Field(default="INFO", validation_alias="LOG_LEVEL")

    # Provider & Model Configuration
    llm_provider: Literal["openai", "claude", "bedrock", "gemini"] = Field(
        default="claude",
        validation_alias="LLM_PROVIDER",
    )
    # temperature: float = Field(default=0.0, validation_alias="TEMPERATURE")
    max_retries: int = Field(default=3, validation_alias="MAX_RETRIES")
    # 16384 fits a busy monthly statement (~100+ rows of structured JSON, plus thinking
    # tokens when enabled) and stays within every supported model's output limit
    # (gpt-4o-mini caps at 16384).
    max_tokens: int = Field(default=16384, ge=256, validation_alias="MAX_TOKENS")

    # OpenAI
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_model_id: str = Field(default="gpt-4o-mini", validation_alias="OPENAI_MODEL_ID")
    openai_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None = (
        Field(
            default=None,
            validation_alias="OPENAI_REASONING_EFFORT",
        )
    )

    # Anthropic / Claude
    claude_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"),
    )
    claude_model_id: str = Field(default="claude-sonnet-4-6", validation_alias="CLAUDE_MODEL_ID")
    claude_thinking_effort: Literal["low", "medium", "high", "max"] | None = Field(
        default=None,
        validation_alias="CLAUDE_THINKING_EFFORT",
    )

    # AWS / Bedrock / S3
    aws_region: str = Field(default="us-east-1", validation_alias="AWS_REGION")
    aws_access_key_id: str | None = Field(default=None, validation_alias="AWS_ACCESS_KEY_ID")
    aws_secret_access_key: SecretStr | None = Field(
        default=None, validation_alias="AWS_SECRET_ACCESS_KEY"
    )
    aws_session_token: SecretStr | None = Field(
        default=None, validation_alias="AWS_SESSION_TOKEN"
    )
    bedrock_model_id: str = Field(
        default="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        validation_alias="BEDROCK_MODEL_ID",
    )
    bedrock_embedding_model_id: str = Field(
        default="amazon.titan-embed-text-v2:0",
        validation_alias="BEDROCK_EMBEDDING_MODEL_ID",
    )

    # Google / Gemini / Cloud Storage
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )
    gemini_model_id: str = Field(
        default="gemini-4-neon",
        validation_alias="GEMINI_MODEL_ID",
    )
    gemini_thinking_level: Literal["MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"] | None = Field(
        default=None,
        validation_alias="GEMINI_THINKING_LEVEL",
    )
    gemini_image_model_id: str = Field(
        default="gemini-2.5-flash-image",
        validation_alias="GEMINI_IMAGE_MODEL_ID",
    )
    gcp_project: str | None = Field(
        default=None,
        validation_alias=AliasChoices("GCS_PROJECT", "GCP_PROJECT", "GOOGLE_CLOUD_PROJECT"),
    )
    google_application_credentials: str | None = Field(
        default=None,
        validation_alias="GOOGLE_APPLICATION_CREDENTIALS",
    )

    # TypeSafe AI
    typesafe_api_key: SecretStr | None = Field(default=None, validation_alias="TYPESAFE_API_KEY")
    typesafe_model: str = Field(default="jev-latest", validation_alias="TYPESAFE_DEFAULT_MODEL")
    typesafe_max_concurrency: int = Field(
        default=5, ge=1, validation_alias="TYPESAFE_MAX_CONCURRENCY"
    )
    typesafe_max_retries: int = Field(default=3, ge=0, validation_alias="TYPESAFE_MAX_RETRIES")
    typesafe_retry_base_delay: float = Field(
        default=1.0, ge=0.0, validation_alias="TYPESAFE_RETRY_BASE_DELAY"
    )

    # Runtime & Cloud Storage Configuration
    run_env: Literal["local", "cloud"] = Field(default="local", validation_alias="RUN_ENV")
    cloud_provider: Literal["aws", "gcp"] | None = Field(
        default=None, validation_alias="CLOUD_PROVIDER"
    )
    s3_bucket_name: str | None = Field(default=None, validation_alias="S3_BUCKET_NAME")
    gcs_bucket_name: str | None = Field(default=None, validation_alias="GCS_BUCKET_NAME")

    # Storage Directories / Prefixes
    base_dir: Path = Field(default_factory=Path.cwd)
    pdf_dir: str = Field(default="pdfs", validation_alias="PDF_DIR")
    criterias_dir: str = Field(default="criterias", validation_alias="CRITERIAS_DIR")
    transactions_dir: str = Field(default="transactions", validation_alias="TRANSACTIONS_DIR")
    audit_dir: str = Field(default="transactions_audit", validation_alias="AUDIT_DIR")
    analytics_dir: str = Field(default="analytics", validation_alias="ANALYTICS_DIR")
    reports_dir: str = Field(default="reports", validation_alias="REPORTS_DIR")
    rules_filename: str = Field(default="rules.json", validation_alias="RULES_FILENAME")
    enable_rule_cache: bool = Field(default=True, validation_alias="ENABLE_RULE_CACHE")
    year_total_dir: str = Field(default="year_total", validation_alias="YEAR_TOTAL_DIR")

    # Execution Mode
    max_concurrent_statements: int = Field(
        default=4, ge=1, validation_alias="MAX_CONCURRENT_STATEMENTS"
    )
    include_deposits: bool = Field(default=False, validation_alias="INCLUDE_DEPOSITS")
    single_file_mode: bool = Field(default=False, validation_alias="SINGLE_FILE_MODE")
    single_file_mode_pdf_name: str = Field(
        default="20251125-statements-8506-.pdf",
        validation_alias="SINGLE_FILE_MODE_PDF_NAME",
    )

    @field_validator("gemini_thinking_level", mode="before")
    @classmethod
    def _normalize_gemini_thinking_level(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped.upper() if stripped else None
        return v

    @field_validator("run_env", mode="before")
    @classmethod
    def _normalize_run_env(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped.lower() if stripped else "local"
        return v

    @field_validator(
        "openai_reasoning_effort", "claude_thinking_effort", "cloud_provider", mode="before"
    )
    @classmethod
    def _normalize_lowercase_optional(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped.lower() if stripped else None
        return v

    @field_validator(
        "s3_bucket_name",
        "gcs_bucket_name",
        "gcp_project",
        "google_application_credentials",
        mode="before",
    )
    @classmethod
    def _normalize_blank_optional_str(cls, v: object) -> object:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped if stripped else None
        return v

    @model_validator(mode="after")
    def _validate_runtime_config(self) -> "Settings":
        if self.run_env == "cloud" and self.cloud_provider is None:
            raise ValueError(
                "CLOUD_PROVIDER ('aws' or 'gcp') must be configured when RUN_ENV is 'cloud'."
            )
        return self

    @property
    def is_local(self) -> bool:
        """Return True when running in local environment."""
        return self.run_env == "local"

    @property
    def is_cloud(self) -> bool:
        """Return True when running in a cloud environment."""
        return self.run_env == "cloud"

    @property
    def storage_backend(self) -> Literal["local", "s3", "gcs"]:
        """Derive storage backend strictly from run_env and cloud_provider."""
        if self.run_env == "local":
            return "local"
        if self.cloud_provider == "aws":
            return "s3"
        if self.cloud_provider == "gcp":
            return "gcs"
        raise ValueError(
            "CLOUD_PROVIDER ('aws' or 'gcp') must be configured when RUN_ENV is 'cloud'."
        )

    @property
    def resolved_s3_bucket_name(self) -> str | None:
        """Return normalized AWS S3 bucket name from S3_BUCKET_NAME."""
        if not self.s3_bucket_name:
            return None
        cleaned = self.s3_bucket_name.strip()
        if cleaned.startswith("s3://"):
            cleaned = cleaned[len("s3://") :]
        cleaned = cleaned.strip("/")
        return cleaned or None

    @property
    def resolved_gcs_bucket_name(self) -> str | None:
        """Return normalized Google Cloud Storage bucket name from GCS_BUCKET_NAME."""
        if not self.gcs_bucket_name:
            return None
        cleaned = self.gcs_bucket_name.strip()
        if cleaned.startswith("gs://"):
            cleaned = cleaned[len("gs://") :]
        cleaned = cleaned.strip("/")
        return cleaned or None

    @property
    def active_model_id(self) -> str:
        """Return the model ID corresponding to the active LLM provider."""
        match self.llm_provider:
            case "openai":
                return self.openai_model_id
            case "claude":
                return self.claude_model_id
            case "bedrock":
                return self.bedrock_model_id
            case "gemini":
                return self.gemini_model_id


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
