#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${HOME}/.gemini/config/plugins/antigravity-codex-orchestrator"
NO_RULES=false
FORCE=false

usage() {
  cat <<'EOF'
Usage: install.sh [--target <dir>] [--no-rules] [--force] [-h|--help]

Options:
  --target <dir>   Install directory (default: ~/.gemini/config/plugins/antigravity-codex-orchestrator)
  --no-rules       Skip installing rules/AGENTS.md (pure on-demand Skill mode)
  --force          Overwrite target directory if it already exists
  -h, --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target)
      [[ $# -ge 2 ]] || { echo "Missing value for --target" >&2; exit 2; }
      TARGET_DIR="$2"
      shift 2
      ;;
    --no-rules)
      NO_RULES=true
      shift
      ;;
    --force)
      FORCE=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -e "${TARGET_DIR}" ]]; then
  if [[ "${FORCE}" != "true" ]]; then
    echo "Target directory already exists: ${TARGET_DIR}" >&2
    echo "Re-run with --force to overwrite." >&2
    exit 1
  fi
  rm -rf "${TARGET_DIR}"
fi

mkdir -p "${TARGET_DIR}"

for item in plugin.json LICENSE README.md; do
  if [[ -f "${REPO_ROOT}/${item}" ]]; then
    cp "${REPO_ROOT}/${item}" "${TARGET_DIR}/${item}"
  fi
done

cp -R "${REPO_ROOT}/skills" "${TARGET_DIR}/skills"
find "${TARGET_DIR}/skills" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

RULES_INSTALLED=false
if [[ "${NO_RULES}" != "true" && -d "${REPO_ROOT}/rules" ]]; then
  cp -R "${REPO_ROOT}/rules" "${TARGET_DIR}/rules"
  RULES_INSTALLED=true
fi

ORCHESTRATOR_PATH="${TARGET_DIR}/skills/dual-engine/scripts/orchestrate.py"
if [[ -f "${ORCHESTRATOR_PATH}" ]]; then
  chmod +x "${ORCHESTRATOR_PATH}"
fi

echo ""
echo "Installed antigravity-codex-orchestrator successfully."
echo "  TargetDir      : ${TARGET_DIR}"
echo "  RulesInstalled : ${RULES_INSTALLED}"
echo ""
echo "Next step (verify Codex CLI discovery):"
echo "  python3 \"${ORCHESTRATOR_PATH}\" preflight"
