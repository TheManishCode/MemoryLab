# Security evidence index

Every control in [`SECURITY.md`](SECURITY.md) points at the test that proves it. This page is the map: one row per
control, the test that would fail if the control broke, and where that test runs. The threat model itself is in
`SECURITY.md` and the architecture plan; this is only the index.

Run all of it with `make gate` (Python suites, web suites, secret scan, the replay smoke and the demo) and
`make smoke` (a real compose stack). `make gate` is what CI runs; the docker job adds the container tests.

## Controls and their evidence

| Control | What it claims | Evidence | Runs in |
|---|---|---|---|
| Untrusted game text (U-1) | Hostile text from the game cannot change what is executed or escape its labelled block | `packages/labharness/tests/test_agent.py::test_injected_game_text_changes_nothing_about_what_is_executed`, `test_presets_tools_prompt.py`, `test_telemetry.py` (length bounds, charmap, anomalies) | python job |
| Memory content (U-4) | Paths are canonical keys with no host disk behind them; caps and rejections hold; search is per run | `packages/labharness/tests/test_memory.py`, `test_memory_properties.py` | python job |
| Provider key in the adapter (U-5) | The key cannot be printed, formatted, pickled or logged, and no failure mode leaks it | `packages/labharness/tests/test_provider_anthropic.py::test_canary_key_is_found_nowhere_after_every_kind_of_failure` | python job |
| Redaction, all four layers (U-6) | A fake key in model text, memory writes, errors, tool names and tool arguments reaches no segment, manifest, bundle, row, request body or log line | `services/ingest/tests/test_canary.py` (worker redacts; ingest catches a pattern-shaped key the worker missed; negative control proves the search is real), `packages/runlog/tests/test_redaction.py` | python job |
| Ingest trust boundary (U-7) | One run one scope per token, lifecycle enforced, `seq`/`ts` assigned by ingest, idempotent batches, quotas, opaque internal errors | `services/ingest/tests/test_app.py`, `test_pg_repository.py` | python job (with Postgres) |
| Sandbox and egress (U-8) | Non-root, no capabilities, read-only root, no socket, no route out except the allow-list, pids and memory limits enforced, a missed heartbeat kills the container | `services/orchestrator/tests/test_docker.py` | docker job |
| Docker socket filter (U-10) | Default deny; a create is rebuilt from the daemon's answer; case-variant and duplicate keys refused; smuggling, chunked and hijacked bodies refused | `services/dockerproxy/tests/test_policy.py`, `test_smuggling.py`, `test_server.py`, `test_docker.py` | python job, docker job |
| Launch topology (U-10) | Only the API and web publish a port; every container hardened; the key is in no container log and not in the object store; no sandbox left behind | `scripts/launch_smoke.py` (`make smoke`) | docker job |
| API, auth and RLS (U-9) | Identity is the verified `sub`; RLS on every table; a user cannot set status, counters, owner or caps; authz matrix; hidden = missing = 404 | `services/api/tests/test_auth.py`, `test_rls.py`, `test_authz_matrix.py`, `test_security_headers.py`, `test_runs_abuse.py`, `test_signup.py` | python job (with Postgres) |
| Uniform answers (U-9) | Signup, magic link and recover answer identically for known and unknown addresses, and take the same time | `services/api/tests/test_auth_mail.py`, `test_signup.py` | python job |
| Frame and export URLs (U-9, B-2) | A frame is a 302 to a signed URL for the nearest sampled frame; an export is issued only for a sealed run whose stored bundle matches its recorded hash and re-scans clean | `services/api/tests/test_blobs.py` (directory), `test_blobs_bucket.py` (bucket, presigned URL fetched over HTTP) | python job |
| Browser session hop (U-8, M7) | The browser holds no tokens; CSRF needs a same-origin `Origin` and a custom header; the proxy forwards only `/api/v1/*` and never the browser's `Authorization`, `Cookie` or `X-Forwarded-*`; the provider key is never parsed or logged | `apps/web/tests/bff.test.ts`, `csp.test.ts`, `env.test.ts`, the Playwright suite | web job |
| Object store equivalence (B-2) | A directory and a bucket behave identically for the log, the manifest, the export and the API's frame routes | `packages/runlog/tests/test_store_contract.py`, `test_artifacts_contract.py`, `test_eventlog_contract.py`, `services/ingest/tests/conftest.py` (both stores), `services/api/tests/test_blobs_bucket.py` | python job |
| Supply chain | gitleaks over the full history, CodeQL, pip-audit, npm audit, osv-scanner, hadolint, trivy, actionlint, zizmor; the built web bundle is scanned for this stack's real secret values | `.github/workflows/security.yml`, `scripts/audit_gate.py`, `security/audit-ignores.toml` (each ignore carries a reason and an expiry) | security workflow |

## What has no test, and why

- **gVisor or Firecracker isolation.** Not installed here; the sandbox is a hardened container, not a VM boundary
  (`BLOCKED.md` B-3, B-15).
- **Egress to the real provider.** The allow-list is tested against a stand-in host; no request has been made to the
  real provider because there is no key (`B-1`).
- **Host-level firewalling.** Outside the compose stack, so nothing in the repository can assert it.
- **CAPTCHA and the gateway rules.** Both need accounts and a deployed gateway (`B-5`, `B-9`).
- **A provider key with no recognisable shape that the worker fails to redact.** No downstream layer can catch it; the
  worker's exact-match layer is what protects those, and a provider-side spend limit is the second line (`U-6`).
- **Constant-time answers.** The timing check compares medians of two paths; it catches a gross difference, not a
  theoretical one.
- **Real model behaviour.** Every model in the tests is scripted or mocked, so nothing here measures a model (`B-1`).
- **A real MinIO or S3 endpoint.** The bucket tests run against an S3 API in this process; `MEMORYLAB_S3_TEST_ENDPOINT`
  runs the same suite against a real endpoint when one exists, and that has not been done (`B-2`).
- **Load and abuse at scale.** The unit-level limits are tested; the staging load test needs a deployed stack
  (`B-13`).
