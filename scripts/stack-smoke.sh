#!/usr/bin/env bash
# Build and start the full container stack in a throwaway compose project, run the
# directed 3-layer flow through the web container's /api proxy, and require every
# queued job to be processed successfully by the worker container.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PROJECT="${AIIC_SMOKE_PROJECT:-aiic-smoke}"
export AIIC_WEB_PORT="${AIIC_WEB_PORT:-15173}"
export AIIC_API_PORT="${AIIC_API_PORT:-18000}"
export AIIC_POSTGRES_PORT="${AIIC_POSTGRES_PORT:-15432}"
JOB_TIMEOUT_SECONDS="${AIIC_SMOKE_JOB_TIMEOUT:-300}"
BASE_URL="http://127.0.0.1:${AIIC_WEB_PORT}/api"

dc() { docker compose -f docker-compose.full.yml -p "$PROJECT" "$@"; }

cleanup() {
  local status=$?
  if [[ $status -ne 0 ]]; then
    echo "--- stack smoke failed; recent service logs ---" >&2
    dc logs --tail 40 >&2 || true
  fi
  if [[ "${AIIC_SMOKE_KEEP:-0}" != "1" ]]; then
    dc down -v --remove-orphans >/dev/null 2>&1 || true
  fi
  exit "$status"
}
trap cleanup EXIT

dc build
dc up -d --wait --wait-timeout 240

echo "[smoke] web proxy health"
curl -fsS "${BASE_URL}/health" | grep -q '"status":"ok"'

echo "[smoke] directed 3-layer flow via ${BASE_URL}"
flow_json="$(python3 -I scripts/iur_smoke.py --base-url "$BASE_URL" --scenario directed-3-layer | sed -n '/^{/,$p')"
scene_id="$(python3 -I -c 'import json,sys; print(json.loads(sys.stdin.read())["scene_id"])' <<<"$flow_json")"

echo "[smoke] waiting for worker to finish jobs for ${scene_id}"
python3 -I - "$BASE_URL" "$scene_id" "$JOB_TIMEOUT_SECONDS" <<'PY'
import collections, json, sys, time, urllib.request

base, scene_id, timeout = sys.argv[1], sys.argv[2], float(sys.argv[3])
deadline = time.monotonic() + timeout

def get(path):
    with urllib.request.urlopen(f"{base}{path}", timeout=10) as resp:
        return resp.status, resp.read()

while True:
    jobs = json.loads(get(f"/jobs?scene_id={scene_id}")[1])
    counts = collections.Counter(job["status"] for job in jobs)
    print(f"  {dict(counts)}", flush=True)
    if not counts.get("QUEUED") and not counts.get("RUNNING"):
        break
    if time.monotonic() > deadline:
        sys.exit(f"timed out with jobs still pending: {dict(counts)}")
    time.sleep(3)

bad = [j for j in jobs if j["status"] != "SUCCEEDED"]
for job in bad:
    print(f"  {job['job_type']} {job['status']}: {(job.get('error') or '')[:200]}")
if bad or not jobs:
    sys.exit(f"{len(bad)} of {len(jobs)} jobs did not succeed")

renders = [j for j in jobs if j["job_type"] == "OBJECT_RENDER"]
composite = next(j for j in jobs if j["job_type"] == "FINAL_COMPOSITE")
expected = f"Composited {len(renders)} object artifact(s)"
if expected not in composite["logs"]:
    sys.exit(f"composite ran before its renders finished; logs: {composite['logs']}")
print(f"  composite waited for all {len(renders)} object renders")

artifact_ids = [a for j in jobs for a in (j.get("output_artifact_ids") or [])]
status, body = get(f"/artifacts/{artifact_ids[-1]}")
if status != 200 or body[:8] != b"\x89PNG\r\n\x1a\n":
    sys.exit("artifact download via proxy did not return a PNG")
print(f"  {len(jobs)} jobs succeeded, {len(artifact_ids)} artifacts, PNG served via proxy")
PY

echo "[smoke] full stack OK"
