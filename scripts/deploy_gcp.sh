#!/usr/bin/env bash
# Package and deploy the Expense AI GCP Cloud Run Function(s) using Terraform/OpenTofu.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TF_DIR="${REPO_ROOT}/infra/gcp"
BUILD_DIR="${REPO_ROOT}/build/gcp"
ZIP_PATH="${REPO_ROOT}/build/gcp-function.zip"
VAR_FILE="${TF_DIR}/terraform.tfvars"

MODE="deploy"
AUTO_APPROVE="false"
IAC_TOOL=""
PLAN_FILE=""

cleanup() {
  if [[ -n "${PLAN_FILE}" ]]; then
    rm -f "${PLAN_FILE}"
  fi
}
trap cleanup EXIT

log() {
  printf '[deploy_gcp] %s\n' "$*"
}

die() {
  printf '[deploy_gcp] ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
Usage: scripts/deploy_gcp.sh [OPTIONS]

Packages the Expense AI GCP Cloud Run Function archive (using `uv export --no-dev --extra gcp`)
and deploys GCP infrastructure defined in `infra/gcp/` via Terraform or OpenTofu.

Options:
  --package-only        Build build/gcp-function.zip without running Terraform/OpenTofu.
  --plan-only, --dry-run
                        Package the function and run init, validate, and plan (no apply).
  --destroy             Destroy Terraform-managed GCP resources (prompts unless --auto-approve).
  --var-file PATH       Path to Terraform .tfvars file (default: infra/gcp/terraform.tfvars).
  --iac-tool TOOL       Explicitly select `terraform` or `tofu` (auto-detected by default).
  --auto-approve        Skip interactive confirmation before apply/destroy.
  -h, --help            Show this help message.

Examples:
  # 1. Build the GCP function zip only
  ./scripts/deploy_gcp.sh --package-only

  # 2. Preview infrastructure changes (dry run)
  ./scripts/deploy_gcp.sh --plan-only

  # 3. Package and deploy to GCP
  ./scripts/deploy_gcp.sh
EOF
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Required command '$1' is not installed or not on PATH."
}

detect_iac_tool() {
  if [[ -n "${IAC_TOOL}" ]]; then
    require_cmd "${IAC_TOOL}"
    return
  fi

  if command -v terraform >/dev/null 2>&1; then
    IAC_TOOL="terraform"
  elif command -v tofu >/dev/null 2>&1; then
    IAC_TOOL="tofu"
  else
    die "Neither 'terraform' nor 'tofu' (OpenTofu) was found on PATH. Install Terraform or OpenTofu, or pass --package-only to only build the archive."
  fi
}

package_function() {
  require_cmd uv
  require_cmd zip

  log "Cleaning previous GCP build artifacts..."
  rm -rf "${BUILD_DIR}" "${ZIP_PATH}"
  mkdir -p "${BUILD_DIR}/src"

  log "Exporting GCP production dependencies (--no-dev --extra gcp)..."
  (
    cd "${REPO_ROOT}"
    uv export \
      --quiet \
      --no-dev \
      --extra gcp \
      --no-emit-project \
      --no-hashes \
      -o "${BUILD_DIR}/requirements.txt"
  )

  log "Copying function source files..."
  cp "${REPO_ROOT}/main.py" "${BUILD_DIR}/main.py"
  cp -R "${REPO_ROOT}/handlers" "${BUILD_DIR}/handlers"
  cp -R "${REPO_ROOT}/src/expense_ai" "${BUILD_DIR}/src/expense_ai"
  cp -R "${REPO_ROOT}/criterias" "${BUILD_DIR}/criterias"

  # Strip Python caches and macOS metadata files before zipping
  find "${BUILD_DIR}" -name '__pycache__' -type d -exec rm -rf {} +
  find "${BUILD_DIR}" \( -name '*.pyc' -o -name '*.pyo' -o -name '.DS_Store' \) -type f -delete

  log "Creating ${ZIP_PATH}..."
  (
    cd "${BUILD_DIR}"
    zip -qr "${ZIP_PATH}" .
  )

  # Verify required archive entries exist
  for required in main.py requirements.txt handlers/cloud_run_handler.py src/expense_ai/storage/gcs.py criterias/exclusions.json criterias/categories.json; do
    if ! test -f "${BUILD_DIR}/${required}"; then
      die "Expected packaged file missing: ${required}"
    fi
  done

  local zip_size
  zip_size="$(du -h "${ZIP_PATH}" | awk '{print $1}')"
  log "Packaged ${ZIP_PATH} (${zip_size})."
}

run_iac() {
  detect_iac_tool

  if [[ ! -f "${VAR_FILE}" ]]; then
    die "Terraform variables file not found: ${VAR_FILE}
Copy ${TF_DIR}/terraform.tfvars.example to ${VAR_FILE} and fill in your GCP project_id and Secret Manager secret IDs."
  fi

  local abs_var_file
  abs_var_file="$(cd "$(dirname "${VAR_FILE}")" && pwd)/$(basename "${VAR_FILE}")"

  log "Using ${IAC_TOOL} with var file: ${abs_var_file}"
  "${IAC_TOOL}" -chdir="${TF_DIR}" init -input=false

  if [[ "${MODE}" == "destroy" ]]; then
    # Ensure source_zip_path exists so Terraform can evaluate filemd5() during destroy
    if [[ ! -f "${ZIP_PATH}" ]]; then
      package_function
    fi

    local destroy_args=(
      "-chdir=${TF_DIR}"
      "destroy"
      "-var-file=${abs_var_file}"
      "-var=source_zip_path=${ZIP_PATH}"
    )
    if [[ "${AUTO_APPROVE}" == "true" ]]; then
      destroy_args+=("-auto-approve")
    fi
    "${IAC_TOOL}" "${destroy_args[@]}"
    return
  fi

  "${IAC_TOOL}" -chdir="${TF_DIR}" validate

  local tmp_dir="${TMPDIR:-/tmp}"
  tmp_dir="${tmp_dir%/}"
  # Keep XXXXXX at the end for macOS (BSD mktemp) and Linux (GNU mktemp) compatibility
  PLAN_FILE="$(mktemp "${tmp_dir}/expense-ai-gcp.tfplan.XXXXXX")"

  log "Generating execution plan..."
  "${IAC_TOOL}" -chdir="${TF_DIR}" plan \
    -input=false \
    -var-file="${abs_var_file}" \
    -var="source_zip_path=${ZIP_PATH}" \
    -out="${PLAN_FILE}"

  if [[ "${MODE}" == "plan" ]]; then
    log "Dry run complete (--plan-only). No changes were applied."
    return
  fi

  if [[ "${AUTO_APPROVE}" != "true" ]]; then
    printf '\nApply this Terraform plan to GCP? [y/N]: '
    read -r reply
    case "${reply}" in
      y|Y|yes|YES) ;;
      *)
        log "Deployment cancelled by user."
        exit 0
        ;;
    esac
  fi

  log "Applying Terraform plan..."
  "${IAC_TOOL}" -chdir="${TF_DIR}" apply -input=false "${PLAN_FILE}"

  log "Deployment complete. Outputs:"
  "${IAC_TOOL}" -chdir="${TF_DIR}" output
}

# Parse CLI arguments
while [[ $# -gt 0 ]]; do
  case "$1" in
    --package-only)
      MODE="package"
      shift
      ;;
    --plan-only|--dry-run)
      MODE="plan"
      shift
      ;;
    --destroy)
      MODE="destroy"
      shift
      ;;
    --var-file)
      [[ $# -ge 2 ]] || die "--var-file requires a path argument."
      VAR_FILE="$2"
      shift 2
      ;;
    --iac-tool)
      [[ $# -ge 2 ]] || die "--iac-tool requires an argument ('terraform' or 'tofu')."
      case "$2" in
        terraform|tofu) IAC_TOOL="$2" ;;
        *) die "Unsupported --iac-tool '$2'. Use 'terraform' or 'tofu'." ;;
      esac
      shift 2
      ;;
    --auto-approve)
      AUTO_APPROVE="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown option: $1 (run with --help for usage)"
      ;;
  esac
done

case "${MODE}" in
  package)
    package_function
    ;;
  plan|deploy)
    package_function
    run_iac
    ;;
  destroy)
    run_iac
    ;;
esac
