# Full Containerization Runbook

This runbook starts the complete containerized stack: `postgres`, a one-shot `migrate` job, `api`, `worker` and `web`.

## 1) Build images

```bash
docker compose -f docker-compose.full.yml build
```

## 2) Start stack

```bash
docker compose -f docker-compose.full.yml up -d --wait
```

Start-up order is enforced by health checks: `postgres` becomes healthy, `migrate` applies Alembic migrations (`upgrade head`) and exits, then `api` starts, then `worker` and `web`. No manual migration step is needed; re-running `up` applies any new migrations.

Services (bound to `127.0.0.1` only):

- Web: `http://localhost:${AIIC_WEB_PORT:-5173}`. nginx serves the app and proxies `/api/*` to the API, stripping the prefix, the same way the Vite dev server does.
- API: `http://localhost:${AIIC_API_PORT:-8000}/health`
- Postgres: `localhost:${AIIC_POSTGRES_PORT:-55432}`

## 3) Verify end to end

```bash
make stack-smoke
```

This builds and starts the stack in a separate, throwaway compose project (ports 15173/18000/15432 by default), runs the directed 3-layer flow through the web proxy, waits for the worker to process every job, checks that an artifact downloads as a PNG, and then removes the project and its volumes. Set `AIIC_SMOKE_KEEP=1` to leave it running for inspection. CI runs the same script.

## 4) Stop stack

```bash
docker compose -f docker-compose.full.yml down
```

## Configuration

- API and worker share the `artifacts_data` volume. The images create `/app/.artifacts` owned by the unprivileged `appuser`, so a new volume is writable. A volume created by an older image is owned by root: remove it with `docker compose -f docker-compose.full.yml down -v` (this deletes stored artifacts).
- `AIIC_POSTGRES_PASSWORD` overrides the default `postgres` password for the database and every service that connects to it.
- Real-model adapters stay off by default (the fake adapters are used). To use an Automatic1111-compatible SD WebUI running on the host, set `A1111_BASE_URL=http://host.docker.internal:7860`. See `docs/MODEL_ADAPTER_SETUP.MD`.
- The web proxy accepts request bodies up to 25 MB (artifact uploads).
- Environment defaults are sourced from `.env`/`.env.example`.
- For production hardening, set:
  - `AIIC_ENV=production`
  - `AIIC_APP_SECRET_KEY=<strong secret>`
  - `AIIC_POSTGRES_PASSWORD=<strong password>`
