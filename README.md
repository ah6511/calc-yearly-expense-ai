# calc-yearly-expense-ai

AI-powered pipeline that extracts withdrawal transactions from bank statement PDFs using structured LLM outputs (`instructor`), filters and categorizes transactions with TypeSafe AI (`typesafe-sdk`), and aggregates monthly and yearly expenses.

## Project Layout

```text
calc-yearly-expense-ai/
├── pyproject.toml                  # Dependencies & tool configuration (uv, ruff, mypy, pytest)
├── .env.example                    # Example environment variable configuration
├── template.yaml                   # AWS CloudFormation template for Lambda, S3, IAM, DLQ, and Logs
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
│   │   ├── criteria.py             # Declarative exclusion & category criteria
│   │   └── typesafe_classifier.py  # Sync & bounded-concurrency async TypeSafe classifier
│   ├── storage/
│   │   ├── base.py                 # StorageBackend protocol
│   │   ├── local.py                # Local filesystem storage
│   │   └── s3.py                   # Amazon S3 storage (paginated listing, temp PDF cleanup)
│   ├── pipeline.py                 # End-to-end ExpensePipeline with dependency injection
│   └── cli.py                      # CLI entrypoint (`expense-ai` or `python -m expense_ai`)
├── handlers/
│   └── lambda_handler.py           # AWS Lambda handler (`handlers.lambda_handler.lambda_handler`)
└── tests/                          # Offline unit & pipeline integration tests
```

## Setup

This project uses [uv](https://docs.astral.sh/uv/) for dependency and environment management:

```bash
uv sync
cp .env.example .env
# Edit .env with your API keys
```

## PDF Storage Locations

- **Running locally (`STORAGE_BACKEND=local`)**: Statement PDFs are read from the local `pdfs/` folder.
- **Running in AWS (`STORAGE_BACKEND=s3`)**: Statement PDFs are read from the S3 bucket specified by the `BUCKET_NAME` environment variable under the `pdfs` prefix (e.g., `s3://<BUCKET_NAME>/pdfs/`).

## Outputs

- `transactions/<statement_id>.json`: Categorized withdrawals with `iso_date` (handling Dec/Jan year rollover), collision-resistant `statement_id` (e.g., `20251125-8506`), `direction`, and `statement_section`.
- `transactions_audit/<statement_id>.json` (configurable via `AUDIT_DIR`): Full classification audit trail preserving both kept and excluded transactions with exclusion reasons, confidence scores, and probability vectors.
- `year_total/<statement_id>.json`: Per-statement total JSON containing `statement_id`, `statement_total`, and the legacy `year_total` alias.
- `transactions/total_withdrawals.csv` and per-year `transactions/total_withdrawals_<YYYY>.csv`: Chronologically sorted CSVs with headers `date,description,amount,category,iso_date,statement_id,direction,statement_section`.

## Usage

Run across all statement PDFs in `pdfs/`:

```bash
uv run expense-ai
```

Run on a single statement PDF:

```bash
uv run expense-ai --pdf 20251125-statements-8506-.pdf
```

Override provider or storage backend from the CLI:

```bash
uv run expense-ai --provider claude --storage local --log-level INFO
```

Rebuild `year_total/*.json` and combined/per-year `total_withdrawals_*.csv` offline from existing local `transactions/*.json` files (no LLM/API calls; source JSONs are not modified):

```bash
uv run expense-ai --rebuild-summaries
```

### Additional Configuration

- `MAX_CONCURRENT_STATEMENTS` (default `4`): Bounds parallel statement processing in batch mode.
- `AUDIT_DIR` (default `transactions_audit`): Directory/S3 prefix for full classification audit logs.
- `INCLUDE_DEPOSITS` (default `false`): Opt-in extraction of `DEPOSITS AND ADDITIONS` with `direction="credit"` into the audit trail (automatically excluded from withdrawal totals).

### AWS Lambda (CloudFormation)

The Lambda handler entrypoint is `handlers.lambda_handler.lambda_handler`, and [template.yaml](template.yaml) provisions the Lambda function, execution role, CloudWatch log group, SQS dead-letter queue, and (optionally) an encrypted S3 data bucket.

`boto3` is declared under `[project.optional-dependencies].aws` (and `[dependency-groups].dev` for local runs/tests) and remains omitted from `--no-dev` builds because the AWS Lambda Python runtime already includes `boto3`.

`criterias/exclusions.json` and `criterias/categories.json` are bundled in `function.zip` and can also be overridden at runtime in S3 under `s3://<BUCKET_NAME>/criterias/`.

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

```bash
aws s3 cp function.zip s3://<YOUR_CODE_BUCKET>/releases/function.zip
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
  --template-file template.yaml \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    CodeS3Bucket=<YOUR_CODE_BUCKET> \
    CodeS3Key=releases/function.zip \
    ApiKeysSecretId=expense-ai/api-keys \
    LlmProvider=gemini \
    GeminiModelId=gemini-4-neon \
    GeminiThinkingLevel=MEDIUM
```

Useful optional parameters in `template.yaml`:
- `ExistingBucketName`: reuse an existing S3 bucket instead of creating a new one (`ExpenseDataBucket`).
- `LayerArn`: attach a Lambda Layer ARN if you package dependencies separately.
- `LambdaArchitecture`: `arm64` (default) or `x86_64`.
- `OpenAiReasoningEffort`, `ClaudeThinkingEffort`, `GeminiThinkingLevel`: per-provider reasoning/thinking controls.
- `SingleFileMode` / `SingleFileModePdfName`: process a single statement instead of all PDFs in `pdfs/`.

#### 5. Upload PDFs & invoke the function

Upload statement PDFs to `s3://<DataBucketName>/pdfs/` (from the stack's `DataBucketName` output), then invoke `<stack-name>-expense-ai`:

```bash
aws lambda invoke \
  --function-name expense-ai-expense-ai \
  --cli-binary-format raw-in-base64-out \
  --payload '{}' \
  response.json && cat response.json
```

> **Note on re-deploying code changes:** If you upload a new `function.zip` to the same S3 key, CloudFormation won't detect that the S3 object contents changed. Refresh the Lambda code directly with:
>
> ```bash
> aws lambda update-function-code \
>   --function-name expense-ai-expense-ai \
>   --s3-bucket <YOUR_CODE_BUCKET> \
>   --s3-key releases/function.zip
> ```

## Development & Verification

```bash
uv run ruff check .
uv run mypy
uv run pytest
```

