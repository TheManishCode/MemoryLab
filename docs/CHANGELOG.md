# Changelog

## The experiment summary stops being a CPU lever (M12-2)

Role: Backend Engineer. Status: Changed.

Reason: `GET /experiments/{id}` runs the per-arm statistics on every request, and a public experiment is readable by
anyone, so the sampled permutation branch (20,000 relabelings at the 50-run cap) was a cost a stranger could drive. It
was found in an adversarial pass on 14 November and the fix never landed: open PR #9 has carried it for a month, and the
code on main still ran `statistics.fmean` inside both loops.

Changes:
- `api/stats.py`: the bootstrap draws are summed instead of passed through `fmean`; the permutation statistic comes from
  the sum assigned to arm A, since arm B's sum is the total minus it, so no per-relabeling lists are built; and the
  relabeling plans are built once per `(seed, total, na)` shape and cached instead of being shuffled per request. The
  draws and their order are unchanged, which is what makes them cacheable and what keeps the numbers identical.
- `api/app.py`: the arm label serialises with `default=str`, so a variable value that is not JSON-representable
  degrades to its string instead of turning the summary into a 500.

Verification: the new implementation was compared field by field against the previous one across five arm shapes
(25+25, 12+12, 10+10, 5+5, 3+8): identical p-values, CI bounds, means and flags in every case. Cost at the 50-run cap
went from 118 ms to 18 ms of CPU here. `test_experiment_cost.py` (new) measures the public route itself at the cap
against a two-run experiment and fails if the summary costs more than 60 ms over it, so a return to a per-request
permutation loop fails the suite. `test_stats.py` and the rest of the api suite are unchanged and green in CI.

Deviations: the cost test needs the database, so it runs in CI and not in this sandbox.

## The documents are checked like code (`make docs-check`)

Role: Backend Engineer. Status: Added.

Reason: `docs/SECURITY-EVIDENCE.md` maps every control to the test that proves it, and the other documents point at files
the same way. Nothing stopped those references from rotting: rename a test and the index still reads as a claim while
pointing at nothing, which is worse than no index, because a reviewer has no way to tell. The same pass found two
references that were already wrong.

Changes:
- `scripts/check_docs.py` (new): walks every markdown file at the repository root and under `docs/`, extracts every
  backticked file reference and every `file::test` reference, and fails if a path is not in the tree or the named test is
  not in that file. A path with a directory in it resolves from the root or by its tail (`orchestrator/main.py` finds
  `services/orchestrator/src/orchestrator/main.py`); a bare name resolves by filename. Everything is reported in one run.
  Names that are not repository files - the files inside an exported bundle, the objects inside a run's log, the memory
  path quoted as a configuration value, the upstream GB Studio paths - are listed with the reason each is quoted, so the
  exceptions are visible rather than implied.
- Two references the check found and this fixes: this changelog named the API's stats test without its `services/`
  and `tests/` directories, and `docs/LAUNCH.md` row 13 still said there was no `ARCHITECTURE.md`, months after there
  was one.
- `make docs-check` runs it, and `make gate` runs `docs-check`; `make test` now also runs `scripts/tests`, which nothing
  was running before, so `test_audit_gate.py` and `test_smoke_diagnostics.py` are in the gate too.
- `scripts/tests/test_check_docs.py` (new, 6 tests): the real documents resolve; a missing file, a missing test name and a
  missing document each fail; a tail path and a bare name resolve; and one run reports every problem.

Verification: `make docs-check` reports every reference in 16 documents resolving; the suite is 6 new tests in
`scripts/tests` (13 there in total), ruff and `mypy --strict` clean.

## vite 8.3.7's fix for GHSA-p4f5-76q4-ffq7

Role: Backend Engineer. Status: Changed.

Reason: the dependency audit went red on an advisory published today: GHSA-p4f5-76q4-ffq7, CRITICAL (9.1), the Vite dev
server executing attacker-supplied module ids. It only affects a dev server exposed to the network (`--host`), and this
repository runs vite through vitest in tests and builds with Next, so it is not reachable here - but a critical advisory
in a build tool is bumped, not ignored, and an ignore entry would have to be re-justified every expiry.

Changes: `apps/web` takes `vite` as a direct dev dependency at `^8.4.4` (8.3.7 is the first fixed 8.3.x; the current
8.4.4 carries it), which moves rolldown 1.2.16 -> 1.5.1 and postcss 8.5.32 -> 8.5.35 with it. Nothing in the runtime
image or the production build depends on vite.

Verification: eslint, `tsc --noEmit`, 148 vitest tests and the production build pass locally; `npm audit --omit=dev`
reports no vulnerabilities (the eight moderate findings npm lists are dev-only glob/minimatch). The dependency audit and
the image scans in the security workflow are the CI check.

## An export at the documented limits (the ceiling run)

Role: Backend Engineer. Status: Added.

Reason: the per-run limits - 200k events, 256 MiB of event data, 3000 frames (M4-10 and the ingest service) - are
enforced one at a time in unit tests, and nothing recorded a run that fills those budgets and exported it. The claim a
launch rests on is exactly that one: a maximum-length run still produces an export the store accepts and that verifies
against its own log, frames and score.

Changes:
- `test_export_at_the_limits.py` (new): records at the frame budget with a frame captured every step (3000 frames) and
  exports it, and writes a log to the event budget (200,004 events) in the ingest service's own batch size and exports
  that. Both go through the same store, export and verification path a real run takes, and both hold the measured size
  under the 64 MiB object cap with a quarter-of-the-cap bound that fails if the export grows into it.
- The event-ceiling log is built from the exact event records a real run emits, repeated to the budget, so the shapes,
  the score computation and the reader are the production ones.

Verification: a run at the 3000-frame ceiling exports 2.50 MiB and verifies; a log at the 200,004-event ceiling exports
1.60 MiB and verifies. Both are about 3-4% of the cap, which is what the architecture's estimate said they would be, now
measured. runlog 278 passed (the two ceiling tests add about a minute to the suite), ruff and `mypy --strict` clean.

Deviations: the event-ceiling log repeats a real run's event records rather than running 67,000 emulator steps, because
the ceiling being tested is the log and export path, not the emulator; the frame-ceiling run is a real 2999-step run.

## The measurements, made again by a target (`make bench`)

Role: Backend Engineer. Status: Added.

Reason: the request cost of an append, the size of an export against the 64 MiB object cap and the cost of an append on
a bucket are the evidence behind M13-1 and the object-store notes, and all three were measured by hand. A number that
only exists in a commit message or a decision record is a number nobody can check, and a reader who cannot check it has
to take the design on trust.

Changes:
- `runlog/bench.py` (new): records a 2000-step run on the fixture for the bundle size, the frames in the export and the
  append cost on the local store, then a 120-step run against an S3 API in this process (moto's server, the same one the
  contract suite uses) for the request count, its breakdown and the append cost on a bucket. Frames go in at the key the
  ingest API writes, so the bundle measured here is the bundle a real run produces.
- `runlog bench --game DIR [--steps N] [--bucket-steps N] [--json]` prints the table; `make bench` runs it. It is not in
  the gate: it takes about twelve seconds and it is evidence, not a check.
- `test_bench.py` (new, 5 tests) checks the numbers against the runs they came from: events and appends against the log,
  the request total against its own breakdown, and a longer run costing more than a short one, which is what separates a
  measurement from a constant.

Verification: on this machine, `make bench` reports 2000 steps and 6008 events in 7.2 s, 402 frames at about 1478 bytes
each, a 0.46 MiB export against the 64 MiB cap (241 bytes per step), a local append median of 0.10 ms, and on a bucket
451 requests over 120 steps (3.76 per step, 1.23 per event, of which 26 frame uploads) with an append median of 3.3 ms.
The earlier hand figures for the same quantities were about 1.5 KB per frame and about 4.5 ms per append on loopback;
the bucket number is the one that moved, and it is measured, not estimated.

Deviations: the bucket arm runs against an S3 API in this process, not a real MinIO or S3 endpoint (B-2), and the model
is scripted, so these are the costs of recording, not of a model.

## The two arms of the memory question, in one command (`make compare`)

Role: Backend Engineer. Status: Added.

Reason: `make demo` records both memory modes but runs the same script in each, so the two arms make the same moves and
reach the same score. That proves the memory tools are wired and that a run replays, and it leaves the project's actual
claim untested by anything a reader can run: that what the agent remembers changes what it does next.

Changes:
- `runlog/compare_arms.py` (new): one scenario, recorded twice on the same step budget. The scripted agent branches on
  what it is given: with memory it writes a route note on step 1, reads it on step 2 and walks east into map 2; without
  memory it never sees the note, repeats the search it already ran, and ends on the tile it already reached.
- `runlog compare-arms --game DIR --out DIR [--json]` records both arms, verifies both, and prints them side by side.
  Every number (steps, score, milestones with the step each was reached, tool calls per step, memory reads, writes and
  rejections, prompt injections and their character count, model calls, tokens, events) is read from that arm's own
  event log; the comparison refuses to print if the log and the arm's own verification disagree.
- `record_scripted_run` in `demo.py` is now shared by both paths, and takes an `inject_path` so the remembered note is
  the one injected into the prompt.
- `make compare` runs it into `build/compare/`; the gate now runs `compare` next to `demo`.
- The comparison fails, non-zero, if the two arms run the same actions or the same score. That is the regression guard:
  a change that quietly stops memory from mattering turns the gate red.

Verification: `test_compare_arms.py` (new, 8 tests) checks the arms reach different milestones on the same budget
(score 2 against 1), that every printed number matches an independent count over the arm's events and the arm's own
verification summary, that the table shows both arms, that only memory differs, and the four refusals (same setting,
different inputs, identical actions, and a demo that is not a compare arm). `make compare` prints 2 against 1 on the
fixture, with 7 tool calls against 4 and 77 prompt characters injected against 0.

Deviations: the arms are scripted, so this demonstrates the memory path, not model performance; the printed note says
so. A real two-arm comparison still needs a provider key (B-1).

Format per milestone: scope, changes, tests/evidence, deviations, tag.

## The event log stops rewriting its tail (ii)

Role: Backend Engineer. Status: Changed.

Reason: a bucket paid a read-concat-write for every step of a run. `S3ObjectStore.append` read the whole unsealed tail
and wrote it back with one more line, which is 2.02 requests per event, all of them against an object that grows as the
run goes. It works in a test and dominates a long run.

Changes:
- `eventlog.py`: the unsealed part of a segment is one object per append, `runs/{id}/events/{segment:06d}/{batch:06d}.jsonl`,
  written with a single conditional put. Sealing compresses the writer's in-memory buffer (bounded by `segment_size`)
  and deletes the batches. A batch that would cross the segment boundary is split, so a segment still holds exactly
  `segment_size` events.
- `ObjectStore` gains `delete_many` (a loop locally, one `DeleteObjects` per 1000 keys on a bucket) and loses `append`,
  with its `If-Match` retry, per-key lock cache and backoff.
- The reader accepts both shapes: the per-batch objects, and the single tail object a run written before this has. A
  resumed writer adopts a legacy tail as one batch.

Verification: `test_s3_request_cost.py` measures 561 requests for 546 events, 1.03 per event, down from 1105 and 2.02,
with 6 GETs instead of 552; the test holds the bound at 1.2 per event and separately asserts almost nothing is read
back. `test_eventlog_contract.py` (new) pins the seal boundary, a restart, the legacy shape and the sealed checksum on
both stores. runlog 258 passed, ingest 123, api 31, cli 93, ruff and `mypy --strict` clean.

Deviations: none.

## The export path and the browser end of a bucket (B-2 follow-up, after slices 1-5)

Role: Backend Engineer + Frontend Engineer + Release Engineer. Status: Added / Changed.

Reason: with a second store implementation, the parts that hold an `ObjectStore` had only ever run against a
directory. The export bundle, the manifest and the API's frame routes all build a key prefix by concatenation, and none
of them had been exercised on a bucket.

Changes:
- `S3ObjectStore.list` strips a trailing slash before validating, matching `LocalObjectStore`: `list("runs/a/")` raised
  `BadKey` on a bucket, which broke every read of a run's log (`runs/{id}/events/`), the export's frame collection, the
  API's frame route and the WebSocket frame URL. Pinned in the store contract.
- `tests/test_artifacts_contract.py` (new): a run recorded by the real harness loop, exported and verified on both
  stores: manifest seal/load/write-once, bundle build and checksum, idempotent rebuild, four exporters racing on one
  run, and frames that are missing or misnamed staying out. A bundle that grows by more than an order of magnitude from
  the measured size fails the suite.
- `bundle.py` records the measured bundle size next to the `put` the store's object cap applies to: 120 bytes per step
  of compressed log and about 1.5 KB per frame, so a maximum-length run is roughly 1 MiB of bundle against a 64 MiB cap.
- Web CSP: `MEMORYLAB_OBJECT_ORIGIN` adds the bucket's origin to `img-src`. Without it, a frame request's 302 to a
  presigned URL was blocked and the run view rendered empty.
- Dependencies: numpy 2.5.5, httpx 0.29.0, fastapi 0.168.1 by hand, floors raised; Dependabot's uv updater cannot
  resolve this workspace even though `uv lock` does, so the group PR cannot open. `requires-python` gained an upper
  bound (`>=3.14,<3.15`) in all ten members, which removed the 3.15+ resolution split the updater was failing on.

Also in this block: the ingest suite is parametrised over both stores (123 tests, including the redaction canary, which
now reads the store instead of walking the filesystem); `S3ObjectStore`'s per-key append locks are bounded, and the
cost of an append is measured in its docstring (about 4.5 ms on loopback, two round trips per step, so roughly two
minutes of appends for a 2000-step run over a 30 ms WAN); the contract suite builds its client through the production
factory and takes credentials from the environment, so `MEMORYLAB_S3_TEST_ENDPOINT` runs it against a real bucket.

Verification: runlog 253 passed, labharness 531, cli 93, ingest 123, api 31, orchestrator 100, worker 45, dockerproxy
278, egressproxy 45; web eslint, tsc, 148 vitest, production build; ruff and `mypy --strict` clean in all ten packages;
`uv lock --check` clean.

Deviations: none. The object cap is not a launch risk at the documented run limits, which is now measured rather than
assumed.

## S3 object store backend and signed URLs (B-2, slices 1-5)

Role: Backend Engineer + Application Security Engineer. Status: Added.

Reason: the object store, the export bundle and the manifest all hold an `ObjectStore`, and the only implementation was
a local directory, so the deployment story (BLOCKED B-2) was "a bucket, someday". The protocol existed; the second
implementation did not, and nothing proved the two were interchangeable. Signed URLs had the same gap: an HMAC token
served by the API, with no way to hand a browser a URL for a private bucket.

Changes:
- `packages/runlog/src/runlog/s3store.py` (new): `S3ObjectStore`, the same protocol over an S3 API. Immutable put is a
  conditional put (`If-None-Match: *`); `append` is a read-concat-write under `If-Match` on the ETag, retried, plus a
  per-key in-process lock; `list` keeps the local store's path meaning rather than S3's string-prefix meaning; a bad
  bucket or endpoint fails at construction (`head_bucket`).
- `s3signing.py` (new): `S3UrlSigner`, presigned GET URLs, V4 signature pinned, seven-day ceiling, `check_key` first.
- `storefactory.py` (new): `open_store` / `open_signer` read one value, `MEMORYLAB_OBJECT_STORE` (a directory path, or
  `s3://bucket`), plus `MEMORYLAB_S3_ENDPOINT` and the standard AWS variables; a value that is neither is refused at
  start. `ingest` and `api` entrypoints both go through it; the local path is unchanged and does not import boto3.
- `tests/test_store_contract.py` (new): the shared behaviour stated once and parametrised over both stores, including
  eight threads appending to one key. `tests/test_s3store.py`, `tests/test_s3signing.py`, `tests/test_storefactory.py`
  (new) cover the S3-only cases; `tests/test_store.py` keeps what has no meaning for a bucket.
- `moto[server]` added as a runlog dev dependency: the contract suite runs against an S3 API in-process, so it needs no
  Docker and runs on every push. `MEMORYLAB_S3_TEST_ENDPOINT` points the same suite at a real MinIO or S3.

Verification: runlog 235 passed (contract suite 14, S3 store 11, signer 9, factory 14), `ruff` and `mypy --strict`
clean, ingest 75 passed, api 31 passed (767 skipped without Supabase), `uv lock --check` clean, osv-scanner clean on
`uv.lock`. The signer test fetches its presigned URL over HTTP and compares the bytes.

Deviations: no MinIO container in CI. The registry APIs for `minio/minio` answer 401 and 404 from here, so the image
cannot be pinned or confirmed; the in-process S3 server is used instead, which is why the suite can run on every push
rather than only in the docker job. Recorded in `docs/BLOCKED.md` B-2. Writing the signer test found a real defect in
its first version: botocore's default signs us-east-1 presigned URLs with the legacy V2 query signature, which MinIO
and R2 refuse, so the shared client now pins `s3v4`.

## Experiment statistics (branch `ccr-cdce2714-sgcqry`, after M11)

Role: Data/Backend Engineer + Frontend Engineer. Status: Added.

Reason: an experiment is a one-variable A/B, but its summary pooled all arms into one mean/stdev, which cannot answer "does changing this variable change the score?". A testing lab's output has to be statistically defensible. (DECISIONS M12-1.)

Changes:
- `services/api/src/api/stats.py` (new, dependency-free): `summarize` (n/mean/median/stdev/min/max + percentile-bootstrap 95% CI) and `compare` (two-sided permutation test — exact or seeded-sample — with a bootstrap CI for the difference, a significance flag, and an underpowered flag). Deterministic (fixed seed).
- `experiment_view` now reports per-arm statistics (grouped by the normalised variable value) and, for a two-arm experiment, an A/B `comparison`; the overall summary gains `median` and `ci95` and keeps its existing fields. Arm configs read via the existing `api_private.run_config` (one `LEFT JOIN LATERAL`; no new DB object); best-effort, degrades to the pooled summary.
- Web `experiment-view.tsx`: a per-arm table (n, mean, 95% CI, median, range) and an honest comparison banner (difference, CI, permutation p, caveats).

Verification: `services/api/tests/test_stats.py` 11 pure unit tests (exact values, determinism, exact vs sampled permutation); `test_experiments.py` +2 DB-gated tests (two-arm significant verdict; underpowered flag). `ruff` + `mypy --strict` clean; web `typecheck`/`lint`/`build`/`vitest` (110) green.

Removed/Reverted: None.

## Dependency consolidation + Windows support (branch `ccr-cdce2714-sgcqry`, after CI)

Role: Release Engineer + Backend/Frontend Engineer + Application Security Engineer. Status: Changed / Added.

Reason: six PRs stood open against `main` — one feature (Windows support, from a fork) and five Dependabot updates — individually mergeable but colliding pairwise on `uv.lock` and the web lockfile, so they could not be merged cleanly in sequence. Consolidated into one branch with coherent, regenerated lockfiles (DECISIONS M11-1).

Changes:
- **Windows cross-platform support** (#6, authorship preserved): POSIX-only surfaces (`resource`, unix sockets, `os.fchmod`/file-mode checks) guarded behind `sys.platform`; `.gitattributes` forces LF so sha256-pinned bundles verify on Windows; POSIX-only tests skipped there. No Linux behaviour change.
- **Python deps** (#5, #4): `pyjwt[crypto]>=2.15.1` (security fixes), `psycopg[binary,pool]>=3.3.8`; `uv.lock` regenerated once (pyjwt 2.15.1, psycopg 3.3.8, psycopg-pool 3.3.3).
- **Web deps** (#2): `eslint ^9.39.5 -> ^10.14.0` (resolves to 10.15.0); `apps/web/package-lock.json` regenerated.
- **Base image** (part of #1): web `node:24-slim -> node:26-slim`.
- **CI fix** (surfaced on the first real workflow run, not from the six PRs): added a 7-day `cooldown` to each Dependabot ecosystem, clearing the `security` gate's `dependabot-cooldown` zizmor findings (DECISIONS M11-6).

Removed/Held (not adopted, with reasons — DECISIONS M11-4, M11-5):
- **TypeScript 7** (#3) held: no released `typescript-eslint` supports it (peers `typescript <6.1.0`); adopting it would break the `lint` gate. TypeScript stays `^6.0.3`. PR #3 left open.
- **Python 3.15 base** (part of #1) held: pinned `pyboy==2.9.0` (determinism contract, M1-10) has no cp315 wheel and the slim images have no compiler, so worker/service images fail to build on 3.15. Base stays 3.14. PR #1 left open.

CI health (first real GitHub run, surfaced by the hosted runners — DECISIONS M11-6, M11-7):
- Dependabot `cooldown` added (zizmor `security` gate).
- dockerproxy: allowlist `OnBuild` (must be empty) for newer Docker CLIs; the integration test derives the daemon API version instead of hardcoding `/v1.56/`. No security rule loosened.
- labharness: `test_memory_limit_is_enforced_in_the_child` now tests the `apply_limits` mechanism deterministically (an over-cap allocation is refused) instead of relying on a PyBoy import footprint.
- web image: `apt-get --only-upgrade zlib1g` (the `node:26-slim` Debian 13 base lags `deb13u1`: CVE-2026-76844, CVE-2026-85091), matching the Python images.
- `ci.yml`: the `python` job now symlinks `~/.local/bin/supabase` (as the `web` and `docker` jobs already do), so the DB-backed `api`/`accounts` suites find the stack instead of erroring with `KeyError: 'API_URL'`.

Verification (this machine): `ruff` clean; `mypy --strict` clean (10/10 packages); Python suites pass (the former lone failure `test_memory_limit_is_enforced_in_the_child` now passes deterministically). dockerproxy unit suite 138 passed. Web: `lint`, `typecheck`, `build`, `npm ci`, `vitest` (110) all green; no new npm advisories vs `main`; Next.js build runs under node 26.13.1. Docker image builds and the zlib remedy confirmed against `node:26-slim`'s `trixie-security` source; full image builds and the Supabase/Docker-gated suites run in CI.

## CI and supply chain (branch `ci`, after `m9-done`)

- `.github/workflows`: `ci.yml` (python, web, docker, `gate`), `security.yml` (gitleaks history, CodeQL, pip-audit/npm audit/osv-scanner, hadolint, trivy config and images, actionlint, zizmor, `security`), `scorecard.yml`, `release.yml` (GHCR, SPDX SBOM, cosign, provenance); `dependabot.yml`.
- `.gitleaks.toml` allowlists exact fake values instead of files; `security/audit-ignores.toml` + `scripts/audit_gate.py` (ignores need a reason and an expiry).
- Images: no pip/npm in runtime images, zlib security update, hadolint justifications; `build.sh --only NAME`.
- Root `SECURITY.md`, `CONTRIBUTING.md`, `.github/CODEOWNERS`, PR template, issue forms; README rewritten; BLOCKED B-16 (licence). docs/SECURITY.md "CI and supply chain" lists the owner-side repository settings. Nothing has run on GitHub yet.

## Launch readiness (branch `launch-ready`, after `m8-done`)

- Entrypoints for ingest and the orchestrator; Dockerfiles for ingest, api, accounts, orchestrator (with the Docker CLI), reaper, web and the Docker filter; `infra/docker/build.sh --all`.
- `infra/compose.yaml` (the full stack, hardened containers, internal networks, secrets as files, only api and web published), `infra/compose.smoke.yaml`, `scripts/launch_smoke.py` (`make images`, `make smoke`, `make launch`).
- `services/dockerproxy`: the orchestrator has no Docker socket; the filter allows our hardened sandboxes only. `runlog.envfile`: secrets from `NAME_FILE`.
- API: security headers on every response including 500; `user_busy`/`ip_busy` is the active-run answer, not a 502. Web: robots, sitemap, favicon, OG, `MEMORYLAB_INTERNAL_HTTP_HOSTS`.
- Docker tests fail on a stale worker image (`memorylab.src` label).
- Docs: `docs/LAUNCH.md` (every checklist item DONE / PARTIAL / NOT RUN / BLOCKED with evidence), `BLOCKED.md` B-7..B-15, `SECURITY.md` U-10, `DECISIONS.md` M9-1..M9-8.
- Review fix (critical): the Docker filter now refuses duplicate/case-variant keys, allowlists every level exactly, forwards a rebuilt body, refuses bodies off the create route and pins API versions (M9-9). Tests: `services/dockerproxy`; the rest of the added tests are in `runlog`, `ingest`, `orchestrator` (entrypoints, secrets from files, stale image), the API (headers, busy codes), web (vitest and Playwright `seo.spec.ts`); the compose smoke is `make smoke`. Suite totals are in the report that accompanies the final commit.

## M8: sessions, dream and resume (on branch `m7-web`)

### M8 review fixes 1-3

- Per-run checkpoint quota: migration 20261108000019 (`run_ingest_state.checkpoints`), `Limits.max_checkpoints_per_run=200`, counted per distinct step at upload time (orphans count, an idempotent re-upload is free, a different blob for the same step is still a 409), 429 `quota_exceeded` beyond it.
- API fork end to end (`services/api/tests/test_fork_e2e.py`, 3 tests): public fork through API, orchestrator, worker and ingest; private is a 404 and creates nothing; an invisible run's checkpoint is unusable.
- Worker: `_control` tolerates a closed stdin and `main` joins the heartbeat thread, which removes the "I/O operation on closed file" warning; unraisable/thread exceptions are errors in the orchestrator and worker suites.
- Sandbox image staleness: `infra/docker/build.sh` labels the worker image `memorylab.src` (hash from `scripts/image_src_hash.py` over the labharness, runlog and worker sources); `test_docker` fails, not skips, when the label differs from the tree (+2 tests). The Docker tests had run against an 11 h old image.

- labharness: `session_len` boundaries (context dropped, emulator and memory kept, capped inject file only), the dream job (own token cap counted in the run total, memory tools only, `dream.*` events with diffs), checkpoints at boundaries and every `checkpoint_every` steps with the model context stored, and resume. runlog/ingest: dream rows are memory mutations; `dream_ops` apart from `memory_ops`.
- Checkpoints in ingest (state + context blobs, `checkpoints` rows) and the worker/orchestrator resume path: B-6 closed, forking on by default. Web: dream changes before/after side by side in the memory panel, dream events in the log; CLI: `memorylab runs dream`.
- Tests: labharness +22 (sessions), runlog +6, ingest +17, orchestrator +5 (incl. 1 Docker fork test with two real sandboxes), web +11 vitest and 2 Playwright, CLI +2.

## M7: web (branch `m7-web`, in progress)

- `apps/web`: Next.js 16 App Router, strict TypeScript, Tailwind with our own tokens. All 13 screens: landing, auth (sign in, sign up, reset, magic link), new run (4 steps + review), live run and replay (one screen, scrub with `?at=`), memory drawer, fork modal, experiment compare, leaderboard, my runs, account, admin, legal drafts and 404. Every listed state: queued, starting, running, session boundary, dreaming, stopping, ended with reason, disconnected/resuming (then polling), capacity_full, key_rejected, n < 5, runs still running, breaker banner.
- Security: nonce CSP without unsafe-inline/eval, HSTS, Referrer/Permissions policy, no tokens in the browser (httpOnly cookie session behind a same-origin proxy with CSRF checks, path allowlist and trusted-hop client address), `no-raw-html` lint rule, built-bundle secret scan, production config guard. See SECURITY.md U-8.
- Tests: 94 vitest, 35 Playwright (real stack: GoTrue, Postgres, accounts, a scripted orchestrator): launch to export, XSS corpus in memory/summaries/titles/reports, axe on every screen (light and dark), keyboard-only flow, 360 px, enumeration, security headers and network, state tests, Lighthouse. `make gate` runs all of it (`make web`).
- Found by the tests: Radix inline styles vs the CSP (replaced), `upgrade-insecure-requests` on http, sign-in rate limit tripping the suite, a tab layout rule lost to `[hidden]`, an unlayered base style overriding utilities.

## CLI (branch `cli`, after M6)

- `packages/cli` (`memorylab`): login (password or magic link), logout [--everywhere], signup, me, delete-account, games, presets, models, runs new/list/show/stop/delete/patch/watch/events/checkpoints/score/frame/export/memory, fork, experiments, leaderboard, admin. `--json` everywhere, stable exit codes, provider key only from stdin/env/hidden prompt, session file 0600 with automatic refresh, WebSocket tail with resume and polling fallback, export verified by sha256, control characters escaped in all server text.
- Tests: 25 unit + 46 against the real API served over HTTP/WS with real GoTrue and the accounts service.
- Found and fixed: the API's DB session committed *after* the response was sent, so a client that read right after a write (a stream ticket, then connecting) could miss it; the session dependency now has `scope="function"`.

## M6: API and auth (branch `m6-api`; complete, awaiting final review, not tagged)

- Local Supabase (CLI 3.0.0, Docker), 16 migrations: core schema with forced RLS, soft delete, ingest state, `api_private` write functions, login role `memorylab_api`, link-only unlisted runs and experiments, account erasure and tombstone, fork support, bundle reader, stream tickets, experiments, admin moderation, audit outcomes, hidden `experiments.run_ids`.
- `services/api`: JWT verification, RLS-backed reads, one visibility dependency (404 for missing/hidden/deleted), runs (validate, create, list, get, patch, stop, delete, events, score, memory, checkpoints, report, fork [disabled], frames, export, stream ticket), WebSocket `/ws/runs/{id}`, experiments (create, get, patch, list, compare), leaderboard, `DELETE /me`, admin (runs, kill, breaker, reports, unverify) with live session re-check and an audit row (with outcome) for every action, uniform signup, per-user/IP limits, strict caps, NUL-byte rejection.
- `services/accounts` (new): account erasure under the service role (kill runs, anonymise verified public runs to a tombstone, soft-delete the rest, delete the auth user). `orchestrator.reaper` (new): fails stale queued/starting/active runs, ends logged runs through ingest, kills non-queued ones. Orchestrator submit is idempotent per run id. `ingest.pg_repository`: Postgres `RunRepository`.
- Tests at the last gate: API 666, orchestrator 113, accounts 12, runlog 154, labharness 510, ingest 63, worker 44, egressproxy 45. Real PostgREST and real GoTrue tests for the write paths, listing leaks, tombstone, erased tokens. Every new check carries a test that fails when the check is removed (mutation results are in the commit messages).
- Review rounds 1-4 fixed: direct PostgREST inserts bypassing every API check; orphan queued rows and burned quota; 500s on malformed input; unlimited write routes; superuser DB role; child tables listing unlisted runs; ScrubFilter breaking `%d`; ambiguous submits abandoned; stuck active runs locking users out; tombstone breaking GoTrue; erased tokens writing; experiment run ids readable; fork costing quota; WS resume bypassing limits; unaudited failed admin calls.
- Not built / NOT RUN: fork from a checkpoint end to end (B-6), signed URLs from a real bucket (B-2), provider key validation (B-4), CAPTCHA and gateway rules (B-5), real-model runs (B-1).
- Deviations/findings: DECISIONS M6-1..M6-19.
## M5: sandbox and orchestrator (branch `m5-sandbox`, tag `m5-done`)

- Egress allowlist proxy, worker (stdin job, heartbeats, graceful stop), orchestrator (validation against server maxima, queue/TTL/limits/breaker, hardened container per run, heartbeat/wall kill, finalisation, audit), Dockerfiles with lockfile-hashed deps and pruned SDL libraries.
- Ingest: per-scope batch numbering, status endpoint, auth before body parsing.
- Tests: real-container probes (hardening, no egress, no key in inspect/top/environ, pids/memory limits, heartbeat kill). DEVIATION: Docker, not gVisor (M5-1).
- NOT RUN: gVisor; real provider egress.
- Provenance: a prior session ended without a state note and left 24 uncommitted files (modified docs, labharness agent/provider, ingest, Makefile, lockfile, plus the new egressproxy, worker, orchestrator and infra trees). They were reviewed and committed as M5 work. The review found `elif False:` in place of the heartbeat-timeout check in `orchestrator/sandbox.py`; it was restored and a real-clock regression test added (fails when the check is stubbed out).

## M4: event log, manifest, replay, export, ingest, redaction (branch `m4-runlog`, tag `m4-done`)

- `packages/runlog`: strict event model, run lifecycle state machine with writer roles, redaction (exact key + encodings + patterns), object store protocol + local implementation, zstd-segmented gapless event log with checksums and crash recovery, write-once sealed manifest, deterministic export bundle with credential scan, replay/verification (log integrity, detector recomputation, **re-execution of recorded actions against the emulator**), worker sinks (redacting, local, HTTP with idempotent batches).
- `services/ingest` (FastAPI): per-run HMAC tokens, scope separation, quotas, body limits, frame validation, manifest sealing, close + export.
- Loop changes: `action` events carry the validated action (enables re-execution), `content_filter` for memory writes, `frame_sink`.
- Python pinned to 3.14.
- Tests: 193 new (runlog 143, ingest 53 less overlap; gate total in HANDOFF); 12 deliberate mutations caught.
- Found and fixed by tests: full-tail resume bug, base64-alignment redaction gap, events accepted after a final state, validation errors echoing input, chunked-body 413, verifier crash on malformed bundles.
- Deviations: see DECISIONS M4-*.

## M3: agent loop and provider adapter (branch `m3-agent`, tag `m3-done`)

- Provider interface (`providers.base`), Anthropic adapter over httpx (retries, backoff, error mapping, no redirects, canary-key tested), `SecretKey`, `FakeProvider`, provider/model allowlist.
- Agent loop with hard caps on steps, tokens (provider-reported usage), wall time and frames; user stop; detectors (position loop, failed actions, memory/play ratio, churn, stale-note read, cap rejections) computed from events; closed game tool schemas; memory tools absent in the no-memory arm.
- Presets `none`, `general`, `failures_only`, `read_first_test_theories` (version 1, labelled adaptation, text hashes pinned); frozen base prompt; rolling context with API-valid structure.
- Untrusted game text handling (SECURITY.md U-1, U-5).
- Tests: 148 new (481 total in the gate): adapter 56, prompt/tools/presets 40, detectors and loop 52; all with the fake provider or a mock transport; 11 deliberate mutations caught.
- NOT RUN: any live model call (BLOCKED.md B-1).

## M2: memory service (branch `m2-memory`, tag `m2-done`)

- Versioned-row virtual filesystem (`labharness.memory`, `memory_paths`): five closed-schema tools, caps (files, per-file, total, history), `mem.read/write/delete/reject` events with full diff, copy-on-write snapshots by `rev`, forks, per-step tree view, version diff.
- Tests: 87 (unit, hostile-input property tests against an independent reference, stateful model test with snapshot-immutability invariants, no-host-disk proof, 8-thread concurrency); 10 deliberate mutations all caught.
- Deviations: M2-2 (rev + content in events), M2-5 (history budget). See DECISIONS.md.

## M1-close: Milestone 1 close-out (branch `m1-close`)

- `release_frames` per game in `bundle.json` (harness 0.2.0, semantics hash updated, golden regenerated; RAM digests per step unchanged).
- Cartridge RAM banks included in the trace digest; probe ROM `probe_sram.gb`; PyBoy bank-slice quirk handled.
- `labharness run` / `labharness calibrate` CLI (`python -m labharness`).
- Tests: `tick()` ended (real QUIT + wrapped ticks), behavioural idle-frame boundary test (+ negative control), RAM-layout parsing, CLI success/failure paths.
- Licence audit (THIRD_PARTY.md, scripts/licence_audit.py); SECURITY.md U-1..U-3; README notes; HANDOFF.md, BLOCKED.md.
- Repo: uv workspace, Makefile (`make gate`), gitleaks.

## Milestone 1: headless emulator step loop and deterministic RAM state reader (branch `milestone-1-emulator`)

Added `packages/labharness` (emulator layer only: no provider, memory service, or agent loop)
and `packages/games/fixture` (test-only ROM, CC0).

- Emulator client running PyBoy 2.9.0 headless in a child process (timeouts, rlimits, kill-on-hang).
- Closed-schema actions (`press`, `wait`) with sequence semantics; `RELEASE_FRAMES = 7` measured and frozen.
- Versioned, validated state map; normalised telemetry (core + per-game extras).
- Session: scripted execution, per-step RAM/telemetry trace, score tracker, screenshot policy, frame/step caps.
- Checkpoint/restore at step boundaries with integrity checks.
- Game bundle loader (sha256-pinned ROM, start state, state map; PyBoy version pinned).
- Tests: see docs/MILESTONE-1.md.

Harness version `0.1.0`. Findings recorded in docs/DECISIONS.md (M1-6, M1-10) and docs/GBSTUDIO_SYMBOLS.md.
