#!/usr/bin/env bash
set -euo pipefail

./scripts/secrets-check.sh

pnpm audit --audit-level=high
# Reviewed, time-limited exceptions live in .pip-audit-ignore (ID, expiry, reason).
ignore_args=()
today="$(date -u +%F)"
if [[ -f .pip-audit-ignore ]]; then
  while read -r vuln_id expires reason; do
    [[ -z "${vuln_id}" || "${vuln_id}" == \#* ]] && continue
    if [[ ! "${expires}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
      echo "[scan] .pip-audit-ignore: ${vuln_id} has no valid expiry date" >&2
      exit 1
    fi
    if [[ "${today}" > "${expires}" ]]; then
      echo "[scan] .pip-audit-ignore: exception for ${vuln_id} expired on ${expires}; re-review it" >&2
      exit 1
    fi
    echo "[scan] ignoring ${vuln_id} until ${expires}: ${reason}"
    ignore_args+=(--ignore-vuln "${vuln_id}")
  done < .pip-audit-ignore
fi
uv run pip-audit "${ignore_args[@]}"

python_targets=()
for target in apps packages scripts; do
  if [[ -d "$target" ]]; then
    python_targets+=("$target")
  fi
done

if [[ ${#python_targets[@]} -gt 0 ]]; then
  uv run bandit -q -c pyproject.toml -r "${python_targets[@]}"
else
  echo "No Python source directories found for Bandit scan; skipping."
fi
