# Handoff

Current state, updated at every milestone.

## State
- Everything through M13 is built and green in CI. **Public launch is blocked only on the owner inputs in `BLOCKED.md`**
  (checklist verdicts: `docs/LAUNCH.md`). No milestone is in flight.
- The last three pieces of work, in order: the event log writes one object per append instead of rewriting the tail
  (M13-1: 1.03 requests per event, down from 2.02); the API's frame and export routes run on a bucket as well as a
  directory (`test_blobs_bucket.py`, presigned URLs fetched over HTTP); and the reviewer's path - `docs/ARCHITECTURE.md`,
  `make demo`, `make compare`, `make bench`, `docs/SECURITY-EVIDENCE.md`, and a test that exports at the documented
  limits (3000 frames -> 2.50 MiB, 200k events -> 1.60 MiB, both verifying against their own logs).
- M6 is feature complete and awaiting the owner's tag decision (not tagged). Fork is built but disabled in the worker:
  it cannot start from a checkpoint (B-6). Frames and export signing are a local stand-in without a bucket (B-2).
- Milestone 1 (emulator harness) and M1-close are implemented and tested. See CHANGELOG.md.
- M2 memory service implemented and tested (`labharness.memory`).
- M3 agent loop, Anthropic adapter (mock-tested only), presets, detectors implemented.
- M4 `runlog` (events, lifecycle, redaction, store, segmented log, manifest, bundle, replay/verify, client sinks) and
  `services/ingest` implemented.
- Python is pinned to 3.14 (stdlib zstd). Packages: `packages/labharness`, `packages/runlog`, `services/ingest`.
- M5: `services/egressproxy`, `services/worker`, `services/orchestrator`, `infra/docker` (images `memorylab-worker:dev`,
  `memorylab-egress:dev`; build with `infra/docker/build.sh`). Docker integration tests run when the images exist (they
  only touch `memorylab`-labelled objects).
- M6: local Supabase in `infra/supabase`, `services/api` (JWT, RLS, runs, admin, uniform signup), `ingest.pg_repository`.
  See CHANGELOG for what is built and what is not.
- M7-M12: the web app and its BFF, the launch topology (compose, dockerproxy, launch smoke), hardening and the security
  review. Each milestone's scope, changes and evidence is in `docs/CHANGELOG.md`; the decisions behind them are in
  `docs/DECISIONS.md`.

## Where to read first
`docs/ARCHITECTURE.md` (one page: the processes, the trust boundaries, the path a step takes), then `README.md` for the
commands, then `docs/SECURITY.md` with `docs/SECURITY-EVIDENCE.md` beside it (each control mapped to the test that proves
it, and the claims that have no test listed honestly). `docs/LAUNCH.md` is the deployment checklist, `BLOCKED.md` the
owner inputs, `DECISIONS.md` the reasoning, `CHANGELOG.md` the per-milestone record.

## How to run

### The five-minute path (no account, no key, no database)
```bash
uv sync --all-packages --all-groups
make demo      # record a scripted run, verify it by re-execution, record it again with memory off, compare
make compare   # what memory changes: two arms, one difference, every number read from that arm's own event log
make bench     # the recording costs the design rests on, measured again on this machine
make gate      # what CI runs: lint, types, every suite, the secret scan, the replay smoke, demo and compare
```
`make demo`, `make compare` and `make bench` need nothing but the venv; `make gate` needs the Supabase stack below.

### Everything, with the database
```bash
uv sync --all-packages --all-groups
supabase start --workdir infra -x studio,imgproxy,vector,edge-runtime,logflare,postgres-meta,supavisor   # mailpit stays on (auth tests read mail)
make gate          # needs the stack above; MEMORYLAB_REQUIRE_DB=1 is set by the target
supabase stop --workdir infra
```
`supabase db reset --workdir infra` re-applies the migrations (needed after adding one).

### Processes (M6)
All values come from the environment; secrets are never defaults. Tokens are >= 32 bytes.

| Process | Command | Environment |
|---|---|---|
| API | `uvicorn --factory api.main:build --ws-max-size 1024` (keep access logs off for `/ws/`: the ticket is in the URL) | `MEMORYLAB_JWKS_URL`, `MEMORYLAB_JWT_ISSUER` (required), `MEMORYLAB_LOG_PEPPER` (required, >= 16 chars: keys the address tags in logs), `MEMORYLAB_DB_URL` (the `memorylab_api` login role, never `postgres`), `MEMORYLAB_AUTH_URL`, `MEMORYLAB_AUTH_APIKEY`, `MEMORYLAB_ORCHESTRATOR_URL`/`_TOKEN`, `MEMORYLAB_ACCOUNTS_URL`/`_TOKEN`, `MEMORYLAB_OBJECT_STORE` (a directory, or `s3://bucket` with `MEMORYLAB_S3_ENDPOINT` and the AWS variables: an `s3://` value also switches blob URLs to presigned GETs), `MEMORYLAB_ALLOWED_ORIGINS` (comma list; empty = no WebSocket), `MEMORYLAB_TRUSTED_PROXY_HOPS` (proxies in front, else every caller shares one IP), `MEMORYLAB_FORK_ENABLED=0` switches forking off (on by default since M8), `MEMORYLAB_BLOB_SIGNING_SECRET` + `MEMORYLAB_PUBLIC_API_URL` (local frames/export only) |
| Accounts service | `uvicorn --factory accounts.main:build` (internal network only) | `MEMORYLAB_SERVICE_DB_URL` (service-role access), `MEMORYLAB_ORCHESTRATOR_URL`/`_TOKEN`, `MEMORYLAB_AUTH_URL`, `MEMORYLAB_AUTH_SERVICE_KEY`, `MEMORYLAB_ACCOUNTS_TOKEN` |
| Reaper | `python -m orchestrator.reaper` | `MEMORYLAB_SERVICE_DB_URL`, `MEMORYLAB_INGEST_URL`, `MEMORYLAB_TOKEN_SECRET` (the orchestrator's), `MEMORYLAB_ORCHESTRATOR_URL`/`_TOKEN`, optional `MEMORYLAB_REAPER_PERIOD_S` (60) |

Migrations are `infra/supabase/migrations/*` (16 so far); the local password for `memorylab_api` is set by `infra/supabase/seed.sql` (never in production). Gateway: block `/auth/v1/signup`, `/auth/v1/otp` and `/auth/v1/recover` (enumeration; use `/api/v1/auth/*`). CLI: plain http is refused except to loopback (`MEMORYLAB_ALLOW_INSECURE=1` for dev). `api_private` must never be added to PostgREST's `schemas`.

### Web app (M7)
`cd apps/web && npm ci && MEMORYLAB_PUBLISHABLE_KEY=... npm run build && npm start` (Node 22+). `make web` = ruff on the harness, eslint, tsc, vitest, build, bundle scan, Playwright (needs `supabase start`; browsers via `npx playwright install chromium`). Environment (server side only; none of it is baked into the bundle): `MEMORYLAB_API_URL` (API as the web server reaches it), `MEMORYLAB_PUBLIC_API_URL` (API as browsers reach it: signed frame/export URLs and the WebSocket; the CSP is built from it), `MEMORYLAB_AUTH_URL` (GoTrue: only `/token` and `/logout`), `MEMORYLAB_PUBLISHABLE_KEY`, `MEMORYLAB_SITE_URL` (exact web origin: CSRF check, cookie flags), `MEMORYLAB_OBJECT_ORIGIN` (only when the object store is a bucket: the origin presigned frame URLs point at, added to the CSP's img-src, https in production), `MEMORYLAB_WEB_TRUSTED_HOPS` (>= 1 in production), optional `MEMORYLAB_CSP_REPORT_URI`. In production the server refuses to start if any of those URLs is plain http to a non-loopback host. The API needs `MEMORYLAB_ALLOWED_ORIGINS=<the site origin>` and `MEMORYLAB_TRUSTED_PROXY_HOPS=1`. Keep access logs off for the API's `/ws/`.

### Whole stack (launch-ready)
```bash
supabase start --workdir infra
infra/docker/build.sh --all        # every image (the worker is labelled with its source hash)
make smoke                         # boots infra/compose.yaml + the smoke overlay, plays a run and a fork through the CLI, then removes everything it made
```
A deployment: `docker compose -p memorylab -f infra/compose.yaml --env-file <private env> up -d --wait` (variables and the secrets directory: `infra/compose.env.example`).
Processes now also include ingest (`uvicorn --factory ingest.main:build`; `MEMORYLAB_SERVICE_DB_URL`, `MEMORYLAB_TOKEN_SECRET`, `MEMORYLAB_OBJECT_STORE` (same two forms as the API)), the orchestrator (`uvicorn --factory orchestrator.main:build`; see `orchestrator/main.py` for the variables; it needs `DOCKER_HOST` pointing at `dockerproxy`, never a socket) and `dockerproxy` (`python -m dockerproxy.main --image memorylab-worker:dev --network memorylab-sandbox`). Every secret can be given as `NAME_FILE`. Launch checklist status and the deployment requirements (gateway rules, `--ws-max-size 1024`, `MEMORYLAB_WEB_TRUSTED_HOPS`, the Docker filter): `docs/LAUNCH.md`.

## Environment on this machine
- rgbds 1.0.1 at `~/.local/opt/rgbds-1.0.1` (build tool for fixture ROMs).
- gitleaks 8.30.1 at `~/.local/bin/gitleaks`.
- Docker available; gVisor (`runsc`) not installed. Supabase CLI 3.0.0 at `~/.local/bin/supabase` (DECISIONS M6-0).
- No `.env` (no model key): real-model checks are NOT RUN (BLOCKED.md B-1).

## Running the object-store contract against a real bucket

The store contract (`packages/runlog/tests/test_store_contract.py`, `test_artifacts_contract.py`) runs against an
in-process S3 server by default, so it needs no Docker and runs on every push. To run the same suite against a real
S3-compatible endpoint (MinIO, S3), point it there with credentials in the standard variables; the suite builds its
client through `make_client`, the same one a deployment uses, so the signing path is the production one:

    MEMORYLAB_S3_TEST_ENDPOINT=http://127.0.0.1:9000 AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
      uv run pytest packages/runlog/tests -q

## Gotchas
- PyBoy child is spawned: guard entry points with `if __name__ == "__main__":`.
- Changing the fixture ROM changes every hash and the golden trace; see packages/games/fixture/README.md.
