#!/usr/bin/env bash
set -euo pipefail

pnpm run lint:js
pnpm run typecheck:js
uv run ruff check .
./scripts/gen-api-types.sh --check
