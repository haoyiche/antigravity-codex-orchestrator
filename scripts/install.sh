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

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -P "${SCRIPT_DIR}/.." && pwd -P)"

resolve_abs_path() {
  local raw="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import os, sys; print(os.path.realpath(os.path.abspath(sys.argv[1])))' "$raw"
    return
  fi

  local probe="$raw"
  local suffix=""
  while [[ ! -e "$probe" ]]; do
    local base
    base="$(basename "$probe")"
    local parent
    parent="$(dirname "$probe")"
    [[ "$parent" != "$probe" ]] || break
    suffix="/${base}${suffix}"
    probe="$parent"
  done

  if [[ -d "$probe" ]]; then
    local phys
    phys="$(cd -P "$probe" && pwd -P)"
    echo "${phys%/}${suffix}"
  elif [[ -e "$probe" ]]; then
    local phys_parent
    phys_parent="$(cd -P "$(dirname "$probe")" && pwd -P)"
    echo "${phys_parent%/}/$(basename "$probe")${suffix}"
  else
    echo "$raw"
  fi
}

is_owned_plugin_manifest() {
  local manifest_path="$1"
  [[ -f "$manifest_path" ]] || return 1
  command -v python3 >/dev/null 2>&1 || return 1
  python3 - "$manifest_path" <<'PY'
import json, sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = json.load(fh)
    sys.exit(0 if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"] == "antigravity-codex-orchestrator" else 1)
except Exception:
    sys.exit(1)
PY
}

REPO_ROOT="$(resolve_abs_path "${REPO_ROOT}")"
REPO_ROOT="${REPO_ROOT%/}"
TARGET_DIR="$(resolve_abs_path "${TARGET_DIR}")"
TARGET_DIR="${TARGET_DIR%/}"
[[ -n "${TARGET_DIR}" ]] || TARGET_DIR="/"

if [[ "${TARGET_DIR}" == "/" ]]; then
  echo "Refusing to install to filesystem root '/'." >&2
  exit 1
fi

if [[ "${TARGET_DIR}" == "${REPO_ROOT}" || "${REPO_ROOT}" == "${TARGET_DIR}/"* || "${TARGET_DIR}" == "${REPO_ROOT}/"* ]]; then
  echo "Target directory (${TARGET_DIR}) cannot overlap with or wrap the source repository (${REPO_ROOT})." >&2
  exit 1
fi

if [[ -e "${TARGET_DIR}" ]]; then
  if [[ "${FORCE}" != "true" ]]; then
    echo "Target directory already exists: ${TARGET_DIR}" >&2
    echo "Re-run with --force to overwrite." >&2
    exit 1
  fi
  if [[ -n "$(ls -A "${TARGET_DIR}" 2>/dev/null || true)" ]]; then
    if ! is_owned_plugin_manifest "${TARGET_DIR}/plugin.json"; then
      echo "Refusing --force overwrite because '${TARGET_DIR}' is non-empty and does not belong to antigravity-codex-orchestrator." >&2
      exit 1
    fi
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
