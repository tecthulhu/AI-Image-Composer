#!/usr/bin/env bash
set -euo pipefail

pnpm run lint:js
pnpm run typecheck:js
uv run ruff check .
