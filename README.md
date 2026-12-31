# calc-yearly-expense-ai

AI-powered pipeline that extracts withdrawal transactions from bank statement PDFs using structured LLM outputs (`instructor`), filters and categorizes transactions with TypeSafe AI (`typesafe-sdk`), and aggregates monthly and yearly expenses.

## Project Layout

```text
calc-yearly-expense-ai/
├── pyproject.toml                  # Dependencies & tool configuration (uv, ruff, mypy, pytest)
├── .env.example                    # Example environment variable configuration
├── .gcloudignore                   # Excludes secrets, local PDFs, and build artifacts from GCP deploys
├── main.py                         # Root GCP Cloud Run Functions entrypoint (re-exports handlers/cloud_run_handler.py)
├── criterias/
│   ├── exclusions.json             # Exclusion criteria loaded by TypeSafe classifier
│   └── categories.json             # Expense category criteria loaded by TypeSafe classifier
├── src/expense_ai/
│   ├── config.py                   # Centralized Pydantic Settings (loads .env)
│   ├── logging_config.py           # Structured logging configuration
│   ├── models.py                   # Domain models (Transaction, CategorizedTransaction, ClassifiedRecord, enums, ISO date resolution)
│   ├── pdf.py                      # PDF text extraction
│   ├── prompts/
│   │   └── extract_transactions.md # Versioned extraction system prompt
│   ├── llm/
│   │   ├── base.py                 # LLMClient protocol
│   │   └── factory.py              # Instructor client for OpenAI, Claude, Bedrock, and Gemini
│   ├── classification/
│   │   ├── criteria.py             # Declarative criteria loading, enum-drift validation, hashing
│   │   ├── rules.py                # Two-tier merchant rule overrides & classification cache
│   │   └── typesafe_classifier.py  # Sync & bounded-concurrency async TypeSafe classifier
│   ├── analytics/
│   │   ├── merchants.py            # Merchant normalization, payment-rail parsing, PII redaction
│   │   ├── loader.py               # Canonical statement selection (deduplicates legacy bare dates)
│   │   ├── insights.py             # Yearly summary, recurring series, review queue, forecast
│   │   ├── store.py                # PII-redacted SQLite store & read-only SQL query guardrails
│   │   └── runner.py               # Storage-agnostic analytics artifact runner
│   ├── visuals/
│   │   ├── charts.py               # Pure-Python SVG charts (Sankey, heatmap, category monthly, treemap, forecast)
│   │   ├── ai_cards.py             # Spending Persona, hybrid google-genai cards, printable broadsheet
│   │   ├── dashboard.py            # Single-file zero-CDN interactive HTML explorer
│   │   └── runner.py               # Storage-agnostic visual report artifact runner
│   ├── storage/
│   │   ├── base.py                 # StorageBackend protocol
│   │   ├── local.py                # Local filesystem storage
│   │   ├── s3.py                   # Amazon S3 storage (paginated listing, temp PDF cleanup)
│   │   └── gcs.py                  # Google Cloud Storage
│   ├── pipeline.py                 # End-to-end ExpensePipeline with dependency injection
│   └── cli.py                      # CLI entrypoint (`expense-ai` or `python -m expense_ai`)
├── handlers/
│   ├── lambda_handler.py           # AWS Lambda handler (`handlers.lambda_handler.lambda_handler`)
│   └── cloud_run_handler.py        # GCP Cloud Run Functions handlers (`cloud_run_handler`, `cloud_run_gcs_event_handler`)
├── infra/
│   ├── aws/
│   │   └── template.yaml           # AWS CloudFormation template for Lambda, S3, IAM, DLQ, and Logs
│   └── gcp/                        # Terraform IaC for GCP Cloud Run Functions, GCS, IAM, and Secret Manager
├── scripts/
│   └── deploy_gcp.sh               # Bash script to package and deploy GCP Cloud Run Functions via Terraform/OpenTofu
└── tests/                          # Offline unit & pipeline integration tests
```

## Setup

This project uses [uv](https://docs.astral.sh/uv/) for dependency and environment management:

```bash
uv sync
cp .env.example .env
# Edit .env with your API keys
```

## Runtime & Storage

The pipeline runs either **locally** (`RUN_ENV=local`) or **in the cloud** (`RUN_ENV=cloud`, with `CLOUD_PROVIDER=aws` or `CLOUD_PROVIDER=gcp`). Storage is derived automatically from the runtime environment:

- **Local (`RUN_ENV=local`)**: Always uses local filesystem storage — reads statement PDFs from `pdfs/`, loads criteria from `criterias/`, and writes outputs to `transactions/` and `year_total/`.
- **AWS (`RUN_ENV=cloud`, `CLOUD_PROVIDER=aws`)**: Uses Amazon S3 (`S3_BUCKET_NAME`) — reads PDFs from `s3://<S3_BUCKET_NAME>/pdfs/`, optionally overrides criteria from `s3://<S3_BUCKET_NAME>/criterias/`, and writes outputs to `transactions/` and `year_total/`.
- **GCP (`RUN_ENV=cloud`, `CLOUD_PROVIDER=gcp`)**: Uses Google Cloud Storage (`GCS_BUCKET_NAME`) — reads PDFs from `gs://<GCS_BUCKET_NAME>/pdfs/`, optionally overrides criteria from `gs://<GCS_BUCKET_NAME>/criterias/`, and writes outputs to `transactions/` and `year_total/`. Authentication uses Application Default Credentials (e.g., `gcloud auth application-default login`, an attached GCP service account, or `GOOGLE_APPLICATION_CREDENTIALS`), with an optional `GCP_PROJECT` / `GCS_PROJECT` / `GOOGLE_CLOUD_PROJECT` override. For production GCP builds (without dev dependencies), install the optional `gcp` extra: `uv sync --no-dev --extra gcp` (or `uv export --no-dev --extra gcp`).

## Outputs

- `transactions/<statement_id>.json`: Categorized withdrawals with `iso_date` (handling Dec/Jan year rollover), collision-resistant `statement_id` (e.g., `20251125-8506`), `direction`, and `statement_section`.
- `transactions_audit/<statement_id>.json` (configurable via `AUDIT_DIR`): Full classification audit trail preserving both kept and excluded transactions with exclusion reasons, confidence scores, and probability vectors.
- `year_total/<statement_id>.json`: Per-statement total JSON containing `statement_id`, `statement_total`, and the legacy `year_total` alias.
- `transactions/total_withdrawals.csv` and per-year `transactions/total_withdrawals_<YYYY>.csv`: Chronologically sorted CSVs with headers `date,description,amount,category,iso_date,statement_id,direction,statement_section`.
- `analytics/` (configurable via `ANALYTICS_DIR`, generated by `--analyze`):
  - `merchants.json`: Canonical normalized merchant registry with payment rails (`ach`, `zelle`, `card`, `check`, `atm`, `other`) and spend stats.
  - `yearly_summary.json`: Per-year category/month breakdowns and audit cash-flow summary when audit logs exist.
  - `recurring_series.json`: Category-level detected recurring cadences (`monthly`, `quarterly`, `biannual`, `annual`) and duplicate/missed cycle flags.
  - `needs_review.json`: Prioritized review queue combining robust MAD outliers, `other`/high-value items, low-confidence audit records, and numeric `529` substring traps.
  - `forecast.json`: 12-month rolling baseline forecast with min/max bands and actual-vs-baseline variance.
  - `expenses.db`: PII-redacted SQLite analytical store with `statements`, `transactions`, `classification_audit`, `merchants`, `recurring_series` tables and `v_monthly_spending`, `v_yearly_category_summary`, `v_merchant_summary` views.
- `reports/` (configurable via `REPORTS_DIR`, generated by `--visualize` / `--ai-visuals` or `mode="visualize"`):
  - `cashflow_sankey.svg`, `calendar_heatmap.svg`, `category_monthly.svg`, `category_treemap.svg`, `monthly_forecast.svg`: Pure-Python accessible vector charts.
  - `expense_wrapped_<YYYY>.svg` & `persona_badge_<YYYY>.svg`: Hybrid shareable recap cards combining exact vector metrics with procedural or cached PII-free `google-genai` editorial backdrops.
  - `annual_broadsheet_<YYYY>.html`: Printable (`@media print`) annual summary broadsheet.
  - `dashboard.html`: Single-file offline interactive HTML explorer.

## Usage

Run across all statement PDFs in `pdfs/`:

```bash
uv run expense-ai
```

Run on a single statement PDF:

```bash
uv run expense-ai --pdf 20251125-statements-8506-.pdf
```

Override provider, runtime environment, or cloud provider from the CLI:

```bash
uv run expense-ai --provider claude --run-env local --log-level INFO
uv run expense-ai --provider gemini --run-env cloud --cloud-provider gcp --log-level INFO
uv run expense-ai --provider claude --run-env cloud --cloud-provider aws --log-level INFO
```

Rebuild `year_total/*.json` and combined/per-year `total_withdrawals_*.csv` offline from existing local `transactions/*.json` files (no LLM/API calls; source JSONs are not modified):

```bash
uv run expense-ai --rebuild-summaries
```

Compute analytics artifacts (yearly summary, recurring series detection, review queue, 12-month forecast, merchant registry, and PII-redacted `analytics/expenses.db`) offline with no API calls:

```bash
uv run expense-ai --analyze
```

Run a read-only SQL query (`SELECT` / `WITH` only) against `analytics/expenses.db`:

```bash
uv run expense-ai --query "SELECT calendar_year, COUNT(*) AS tx_count, ROUND(SUM(amount), 2) AS total FROM transactions GROUP BY calendar_year ORDER BY calendar_year"
```

### Additional Configuration

- `MAX_CONCURRENT_STATEMENTS` (default `4`): Bounds parallel statement processing in batch mode.
- `AUDIT_DIR` (default `transactions_audit`): Directory/S3 prefix for full classification audit logs.
- `ANALYTICS_DIR` (default `analytics`): Local directory for analytics JSONs, SQLite database, and classification cache.
- `RULES_FILENAME` (default `rules.json`): Optional merchant rule override/alias file inside `criterias/`.
- `ENABLE_RULE_CACHE` (default `true`): Wraps `TypeSafeClassifier` with Tier 1 deterministic rules (`criterias/rules.json`) and Tier 2 criteria-hashed cache (`analytics/classification_cache.json`).
- `INCLUDE_DEPOSITS` (default `false`): Opt-in extraction of `DEPOSITS AND ADDITIONS` with `direction="credit"` into the audit trail (automatically excluded from withdrawal totals).

### AWS Lambda (CloudFormation)

The Lambda handler entrypoint is `handlers.lambda_handler.lambda_handler`, and [infra/aws/template.yaml](infra/aws/template.yaml) provisions the Lambda function, execution role, CloudWatch log group, SQS dead-letter queue, and (optionally) an encrypted S3 data bucket.

`boto3` is declared under `[project.optional-dependencies].aws` and `[dependency-groups].dev` and remains omitted from `--no-dev` builds because the AWS Lambda runtime includes it. `google-cloud-storage` is installed for local development and tests, and when opting into the `gcp` extra via `--extra gcp`.

`criterias/exclusions.json` and `criterias/categories.json` are bundled in `function.zip` and can also be overridden at runtime in S3 under `s3://<S3_BUCKET_NAME>/criterias/`.

#### 1. Package `function.zip` with `uv`

Build a Linux `arm64` deployment package for Python 3.13 (use `--python-platform x86_64-manylinux_2_28` and `LambdaArchitecture=x86_64` if targeting x86_64):

```bash
rm -rf build/lambda function.zip
mkdir -p build/lambda

uv export --no-dev --no-emit-project --no-hashes -o build/requirements.txt
uv pip install \
  --target build/lambda \
  --python-platform aarch64-manylinux_2_28 \
  --python-version 3.13 \
  --only-binary :all: \
  -r build/requirements.txt

cp -r src/expense_ai build/lambda/
cp -r handlers build/lambda/
cp -r criterias build/lambda/
find build/lambda -name '__pycache__' -type d -exec rm -rf {} +
(cd build/lambda && zip -qr ../../function.zip .)
```

#### 2. Upload `function.zip` to S3

Upload using a content-hashed key so every changed build gets a distinct `CodeS3Key`. This prevents CloudFormation from updating environment variables while leaving stale Lambda code deployed:

```bash
CODE_S3_KEY="releases/function-$(shasum -a 256 function.zip | cut -c1-12).zip"
aws s3 cp function.zip "s3://<YOUR_CODE_BUCKET>/${CODE_S3_KEY}"
```

#### 3. Store API keys in AWS Secrets Manager

Create a JSON secret containing all four keys (use `""` for providers you are not using):

```bash
aws secretsmanager create-secret \
  --name expense-ai/api-keys \
  --secret-string '{
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "GEMINI_API_KEY": "<your-gemini-key>",
    "TYPESAFE_API_KEY": "<your-typesafe-key>"
  }'
```

#### 4. Deploy with CloudFormation

```bash
aws cloudformation deploy \
  --stack-name expense-ai \
  --template-file infra/aws/template.yaml \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    CodeS3Bucket=<YOUR_CODE_BUCKET> \
    CodeS3Key="${CODE_S3_KEY}" \
    ApiKeysSecretId=expense-ai/api-keys \
    LlmProvider=gemini \
    GeminiModelId=gemini-4-neon \
    GeminiThinkingLevel=MEDIUM
```

Useful optional parameters in `infra/aws/template.yaml`:

- `ExistingBucketName`: reuse an existing S3 bucket instead of creating a new one (`ExpenseDataBucket`).
- `CodeS3ObjectVersion`: S3 object version ID for `CodeS3Key` so CloudFormation redeploys Lambda code when overwriting the same key on a versioned bucket.
- `LayerArn`: attach a Lambda Layer ARN if you package dependencies separately.
- `LambdaArchitecture`: `arm64` (default) or `x86_64`.
- `OpenAiReasoningEffort`, `ClaudeThinkingEffort`, `GeminiThinkingLevel`: per-provider reasoning/thinking controls.
- `SingleFileMode` / `SingleFileModePdfName`: process a single statement instead of all PDFs in `pdfs/`.

#### 5. Upload PDFs & invoke the function

Upload statement PDFs to `s3://<DataBucketName>/pdfs/` (from the stack's `DataBucketName` output), then invoke `<stack-name>-expense-ai`:

```bash
# Run normal pipeline (batch mode, default)
aws lambda invoke \
  --function-name expense-ai-expense-ai \
  --cli-binary-format raw-in-base64-out \
  --payload '{"mode": "calculate"}' \
  response.json && cat response.json

# Run analyze mode against S3 transactions/ and upload analytics/ artifacts + expenses.db
aws lambda invoke \
  --function-name expense-ai-expense-ai \
  --cli-binary-format raw-in-base64-out \
  --payload '{"mode": "analyze", "confidence_threshold": 0.8}' \
  response.json && cat response.json

# Run visualize mode against S3 transactions/ and upload reports/ SVGs, cards, broadsheet, and dashboard.html
aws lambda invoke \
  --function-name expense-ai-expense-ai \
  --cli-binary-format raw-in-base64-out \
  --payload '{"mode": "visualize", "year": "2025", "enable_ai_images": false}' \
  response.json && cat response.json
```

> **Note on re-deploying code changes:** CloudFormation only updates Lambda code when `CodeS3Bucket`, `CodeS3Key`, or `CodeS3ObjectVersion` changes—overwriting a fixed key like `releases/function.zip` updates environment variables without redeploying the function code. If you prefer reusing a static key, either:
> - Pass `CodeS3ObjectVersion=<VERSION_ID>` (when the code bucket has S3 versioning enabled) to `aws cloudformation deploy`, **or**
> - Refresh the Lambda code directly after uploading:
>
> ```bash
> aws lambda update-function-code \
>   --function-name expense-ai-expense-ai \
>   --s3-bucket <YOUR_CODE_BUCKET> \
>   --s3-key releases/function.zip
>
> aws lambda wait function-updated --function-name expense-ai-expense-ai
> ```

### GCP Cloud Run Functions

The GCP Cloud Run Functions handlers live in [handlers/cloud_run_handler.py](handlers/cloud_run_handler.py) and are re-exported at the repository root in [main.py](main.py) (the default Python source file for Google Cloud Buildpacks):

- **`cloud_run_handler` (HTTP trigger)**: Supports `mode="calculate"` (default: full-year batch or single-file mode via `SINGLE_FILE_MODE` or `pdf`/`pdf_name`), `mode="analyze"` (computes analytics JSONs and `expenses.db` in GCS, with optional `confidence_threshold` in `[0.0, 1.0]`), and `mode="visualize"` (returns `annual_broadsheet_<year>.html` as `text/html` by default, with optional `report="dashboard"` or `format="json"`). Accepts parameters via JSON body (takes precedence) or query string.
- **`cloud_run_gcs_event_handler` (GCS CloudEvent trigger)**: Processes newly finalized `.pdf` objects under `gs://<GCS_BUCKET_NAME>/pdfs/` and ignores non-PDF or output objects (`transactions/`, `year_total/`) to prevent recursive trigger loops.

`functions-framework` and `google-cloud-storage` are declared under the optional `gcp` extra (`[project.optional-dependencies].gcp`) so AWS Lambda `--no-dev` builds stay lean while GCP builds include only what GCP needs.

#### 1. Export GCP production dependencies

Generate `requirements.txt` with the `gcp` extra before deploying from source (or install with `uv sync --no-dev --extra gcp` in a container build):

```bash
uv export --no-dev --extra gcp --no-emit-project --no-hashes -o requirements.txt
```

#### 2. Run and test locally with `functions-framework`

```bash
uv run functions-framework --source=handlers/cloud_run_handler.py --target=cloud_run_handler --port=8080
```

In another terminal:

```bash
# Run full-year batch (or SINGLE_FILE_MODE from .env)
curl -X POST http://localhost:8080 -H "Content-Type: application/json" -d '{}'

# Run a single statement PDF
curl -X POST http://localhost:8080 \
  -H "Content-Type: application/json" \
  -d '{"mode": "calculate", "pdf": "20251125-statements-8506-.pdf"}'

# Run analyze mode (JSON body or query param)
curl -X POST http://localhost:8080 \
  -H "Content-Type: application/json" \
  -d '{"mode": "analyze", "confidence_threshold": 0.8}'
curl "http://localhost:8080?mode=analyze"

# Run visualize mode (returns annual_broadsheet_<year>.html as text/html by default)
curl -X POST http://localhost:8080 \
  -H "Content-Type: application/json" \
  -d '{"mode": "visualize", "year": "2025", "enable_ai_images": false}'
curl "http://localhost:8080?mode=visualize&year=2025"

# Return the interactive dashboard HTML or JSON summary instead
curl -X POST http://localhost:8080 \
  -H "Content-Type: application/json" \
  -d '{"mode": "visualize", "report": "dashboard"}'
curl -X POST http://localhost:8080 \
  -H "Content-Type: application/json" \
  -d '{"mode": "visualize", "format": "json"}'
```

#### 3. Deploy to GCP with Terraform (`infra/gcp/`) and `scripts/deploy_gcp.sh`

The [infra/gcp/](infra/gcp/) Terraform configuration mirrors [infra/aws/template.yaml](infra/aws/template.yaml) for GCP and provisions:

- Required GCP APIs (optional via `manage_project_services`)
- A private, versioned GCS data bucket (or reuses `existing_bucket_name`) and a source archive bucket
- Dedicated least-privilege runtime (`roles/storage.objectUser` on the data bucket, `roles/secretmanager.secretAccessor` scoped to configured API key secrets, `roles/logging.logWriter`) and build service accounts
- An HTTP Cloud Run Function (`cloud_run_handler`) with configurable public access (`allow_unauthenticated = false` by default for IAM-only authentication via `invoker_members`; set `true` only if public access is explicitly desired)
- An optional Eventarc GCS-triggered Cloud Run Function (`cloud_run_gcs_event_handler`) when `enable_gcs_event_function = true`

Configure variables and deploy using [scripts/deploy_gcp.sh](scripts/deploy_gcp.sh):

```bash
# 1. Create your Terraform vars file (never commit terraform.tfvars or plaintext API keys)
cp infra/gcp/terraform.tfvars.example infra/gcp/terraform.tfvars
# Edit infra/gcp/terraform.tfvars with your project_id, Secret Manager secret IDs, and invoker_members

# 2. Build the GCP function zip and preview the Terraform plan (dry run)
./scripts/deploy_gcp.sh --plan-only

# 3. Package and apply to GCP (supports both Terraform and OpenTofu)
./scripts/deploy_gcp.sh
```

Other useful script flags:

- `./scripts/deploy_gcp.sh --package-only`: build `build/gcp-function.zip` without running Terraform.
- `./scripts/deploy_gcp.sh --auto-approve`: non-interactive apply for CI/CD.
- `./scripts/deploy_gcp.sh --destroy`: tear down Terraform-managed GCP resources.

Note: Store API keys out-of-band in Google Cloud Secret Manager before applying (referenced by secret ID in `terraform.tfvars`). [.gcloudignore](.gcloudignore) prevents local `.env`, `pdfs/`, `transactions/`, `year_total/`, `build/`, `infra/`, `scripts/`, and `function.zip` files from being uploaded if deploying directly from source.

## Development & Verification

```bash
uv run ruff check .
uv run mypy
uv run pytest
```
