#!/usr/bin/env bash
# Generate the shared API contract from the FastAPI/Pydantic models (the source of truth):
#   packages/shared/src/generated/api.ts       TypeScript types (openapi-typescript)
#   packages/shared/schema/scenespec.schema.json  JSON Schema for SceneSpec (request form)
#
# Usage: scripts/gen-api-types.sh            regenerate in place
#        scripts/gen-api-types.sh --check    fail if the committed files are stale
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
export PYTHONPATH="$ROOT_DIR${PYTHONPATH:+:$PYTHONPATH}"

TS_OUT="packages/shared/src/generated/api.ts"
SCHEMA_OUT="packages/shared/schema/scenespec.schema.json"

mode="${1:-write}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

AIIC_LOG_LEVEL=WARNING uv run python - "$work/openapi.json" "$work/scenespec.schema.json" <<'PY'
import json
import sys

from apps.api.main import app
from apps.api.models.scenespec import SceneSpec

with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(app.openapi(), f, indent=2, sort_keys=True)

schema = SceneSpec.model_json_schema(mode="validation")
schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
schema["$comment"] = "Generated from apps/api/models/scenespec.py by scripts/gen-api-types.sh. Do not edit."
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump(schema, f, indent=2, sort_keys=True)
    f.write("\n")
PY

pnpm exec openapi-typescript "$work/openapi.json" --output "$work/raw.ts" --alphabetize --default-non-nullable false >/dev/null
{
  echo "/**"
  echo " * Generated from the API's OpenAPI schema by scripts/gen-api-types.sh. Do not edit."
  echo " * Source of truth: the Pydantic models in apps/api/models. Regenerate with"
  echo " * \`pnpm gen:api\` after changing them; CI fails if this file is stale."
  echo " */"
  echo
  cat "$work/raw.ts"
} > "$work/api.ts"
pnpm exec prettier --stdin-filepath "$TS_OUT" < "$work/api.ts" > "$work/api.fmt.ts"
pnpm exec prettier --stdin-filepath "$SCHEMA_OUT" < "$work/scenespec.schema.json" > "$work/schema.fmt.json"

if [[ "$mode" == "--check" ]]; then
  stale=0
  for pair in "$work/api.fmt.ts:$TS_OUT" "$work/schema.fmt.json:$SCHEMA_OUT"; do
    if ! diff -q "${pair%%:*}" "${pair#*:}" >/dev/null 2>&1; then
      echo "Stale generated file: ${pair#*:}" >&2
      stale=1
    fi
  done
  if [[ $stale -ne 0 ]]; then
    echo "The API models changed without regenerating the shared types. Run: pnpm gen:api" >&2
    exit 1
  fi
  echo "Generated API types are up to date."
  exit 0
fi

mkdir -p "$(dirname "$TS_OUT")" "$(dirname "$SCHEMA_OUT")"
cp "$work/api.fmt.ts" "$TS_OUT"
cp "$work/schema.fmt.json" "$SCHEMA_OUT"
echo "Wrote $TS_OUT and $SCHEMA_OUT"
