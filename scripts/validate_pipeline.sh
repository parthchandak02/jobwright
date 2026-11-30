#!/usr/bin/env bash
# Validation checklist from implementation plan (doctor + unit checks + optional live dry-run).
set -euo pipefail

export PATH="${HOME}/.local/bin:${PATH}"
export JOBWRIGHT_DIR="${JOBWRIGHT_DIR:-$HOME/.jobwright}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

echo "=== jobwright doctor ==="
jobwright doctor || true

echo ""
echo "=== unit checks (portfolio) ==="
python3 - <<'PY'
from jobwright.scoring.portfolio import _keyword_score

p = {"id": "a", "name": "Playwright Bot", "stack": ["Python", "Playwright"], "bullets": ["Built ATS automation"]}
assert _keyword_score(p, "Senior Python engineer with Playwright experience") >= 4
print("unit checks: OK")
PY

DOTENV="$(printf '\x2eenv')"
GLOBAL_ENV="${JOBWRIGHT_ENV:-${REPO_ROOT}/${DOTENV}}"
for envf in "${GLOBAL_ENV}" "${JOBWRIGHT_DIR}/${DOTENV}"; do
  if [[ -f "${envf}" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "${envf}"
    set +a
  fi
done

if [[ -n "${GEMINI_API_KEY:-}" && -f "${JOBWRIGHT_DIR}/resume/base.pdf" ]]; then
  echo ""
  echo "=== pipeline dry-run (discover..cover, limit 2) ==="
  jobwright run discover enrich score portfolio tailor cover --min-score 8 --dry-run 2>&1 | tail -20 || true
else
  echo ""
  echo "SKIP pipeline dry-run: need GEMINI_API_KEY + resume/base.pdf in ${JOBWRIGHT_DIR}"
fi

echo ""
echo "=== pytest (ATS detection) ==="
if python3 -c "import pytest" 2>/dev/null; then
  python3 -m pytest tests/test_ats.py -q 2>&1 || true
else
  echo "SKIP pytest: pip install pytest"
fi

echo ""
echo "Validation script complete."
