# Memory Lab

[![CI](https://github.com/TheManishCode/MemoryLab/actions/workflows/ci.yml/badge.svg)](https://github.com/TheManishCode/MemoryLab/actions/workflows/ci.yml)
[![Security](https://github.com/TheManishCode/MemoryLab/actions/workflows/security.yml/badge.svg)](https://github.com/TheManishCode/MemoryLab/actions/workflows/security.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/TheManishCode/MemoryLab/badge)](https://scorecard.dev/viewer/?uri=github.com/TheManishCode/MemoryLab)

A security-first, multi-tenant platform for benchmarking how LLM agents use **memory** while playing a game. Visitors launch, watch, fork and
compare game-playing agent runs that differ in **one** memory variable; every run is fully logged and replayable, and scores are computed by the
lab from the game's own memory, never reported by the agent.

> **Status: not publicly deployed.** Everything runs locally; there is no hosted instance. What is built, what is verified and what still needs
> the owner is in [`docs/LAUNCH.md`](docs/LAUNCH.md) and [`docs/BLOCKED.md`](docs/BLOCKED.md). No licence has been chosen yet (BLOCKED B-16), so
> until one is added all rights are reserved.

## What is in the repository

| Part | Where |
|---|---|
| Emulator harness (PyBoy, deterministic, checkpoints, memory service, agent loop, dream job) | `packages/labharness` |
| Event log, redaction, export bundles, replay verification | `packages/runlog` |
| Ingest, egress proxy, sandbox worker, orchestrator, Docker filter | `services/ingest`, `egressproxy`, `worker`, `orchestrator`, `dockerproxy` |
| Public API (RLS-backed, JWT) and the accounts service | `services/api`, `services/accounts` |
| Web app (Next.js, 13 screens, httpOnly-cookie session proxy, CSP nonces) | `apps/web` |
| Command line | `packages/cli` |
| Database, containers, compose stack | `infra/` |

**Start with [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**: one page on the parts, how a run moves through them, and
the rules the design is built around. The full specification (architecture, API, wireframes, security plan) is the long
document at the repository root. Design decisions are in [`docs/DECISIONS.md`](docs/DECISIONS.md), the security design
and its evidence in [`docs/SECURITY.md`](docs/SECURITY.md).

## Quickstart

You need Linux, Docker, [uv](https://docs.astral.sh/uv/), Node 24, the [Supabase CLI](https://supabase.com/docs/guides/cli) and
[gitleaks](https://github.com/gitleaks/gitleaks).

```bash
uv sync --all-packages --all-groups                       # one venv for every Python package (Python 3.14)
supabase start --workdir infra -x studio,imgproxy,vector,edge-runtime,logflare,postgres-meta,supavisor
make gate                                                  # lint, types, every test suite, web build + Playwright, bundle scan, secret scan
make launch                                                # build every image, boot the whole compose stack, play a run and a fork through the CLI
supabase stop --workdir infra
```

`make gate` and `make launch` are what CI runs (see below). Nothing in them needs a model key: the launch smoke scripts the model's answers and
everything else is the production code path. Real model calls are not exercised until a capped key exists (BLOCKED B-1).

## The CLI

```bash
export MEMORYLAB_API_URL=http://127.0.0.1:8000 MEMORYLAB_AUTH_URL=http://127.0.0.1:54321/auth/v1 MEMORYLAB_PUBLISHABLE_KEY=<publishable key>
.venv/bin/memorylab login --email you@example.org
.venv/bin/memorylab runs new --config run.json        # the provider key comes from a hidden prompt, --api-key-stdin or MEMORYLAB_PROVIDER_KEY, never an argument
.venv/bin/memorylab runs watch <run-id>
.venv/bin/memorylab runs checkpoints <run-id>
.venv/bin/memorylab fork <run-id> --checkpoint <id> --max-steps 50 --max-tokens 100000 --max-wall-s 600
.venv/bin/memorylab --help
```

### Try a replay without an account

One command, no account, no key and no services:

```bash
make demo
```

It records a scripted run in the bundled game, verifies it by re-executing the recorded actions, records the same run
with memory switched off, and prints the comparison: reads, writes, rejected calls and score for each. The two archives
land in `build/demo/`. The same steps by hand:

```bash
.venv/bin/python -m runlog demo --game packages/games/fixture --out demo.zip
.venv/bin/python -m runlog verify demo.zip --game packages/games/fixture
```

This records two scripted turns in the bundled game and verifies the result by
running the actions again. The script writes a route note on turn one and reads
it on turn two. Open `memory/history.jsonl` and `memory/final.json` in the ZIP to
inspect the note. The script follows fixed actions, so this is not a model
benchmark. It needs no service or API key. The demo command prints the ZIP's SHA-256 and will not overwrite an
existing file.

To see what the memory switch changes, run the same demo with `--no-memory`
and a different output path. Its archive has no memory history and records
both memory calls as rejected. Both scripts make the same game moves and can
reach the same score. This checks the memory feature; it does not measure
whether memory helps a model play better. To see the two verified summaries
side by side, use:

```bash
.venv/bin/python -m runlog demo --game packages/games/fixture --out no-memory.zip --no-memory
.venv/bin/python -m runlog compare-demo demo.zip no-memory.zip
```

The comparison requires one archive from each mode and the same game, settings
and game actions. It reports reads, writes, rejections and score for each.

### What memory changes

`make demo` runs the same script in both modes, so both arms make the same moves. To see memory change what the agent
does, run:

```bash
make compare
```

It records one scenario twice on the same two-step budget. The only difference is memory: the second arm is offered no
memory tools and gets nothing injected into its prompt. On the first step the agent walks to the marked tile and writes
down how it got there. On the second it either reads that note and walks east into the next map, or, with nothing to
recall, repeats the search it already ran and the budget runs out on the tile it already reached. The target prints the
two arms side by side, and every number in the table is read from that arm's own event log.

It also fails when the arms stop differing, so a memory regression turns the gate red instead of printing a table that
no longer says anything. Scripted arms demonstrate the memory path, not model performance.

### The numbers behind the design

Three decisions in `docs/DECISIONS.md` rest on measurements: what a recorded step costs a bucket in requests, how big
an export of a long run is against the 64 MiB object cap, and how long an append takes. `make bench` makes each
measurement again on this machine and prints what it got, so none of those numbers has to be taken on trust:

```bash
make bench
```

It records a 2000-step run on the fixture for the bundle size, the frames and the append cost on the local store, and a
120-step run against an S3 API in this process for the request cost, the puts and gets and the append cost on a bucket.
It needs the development dependencies and is not part of the gate: it is slower than the rest and it is evidence, not a
check.

### The documents are checked too

Every file and `file::test` reference in the markdown at the root and under `docs/` has to resolve:

```bash
make docs-check
```

It is part of `make gate`. If a test is renamed, the document that claimed it is proof fails the build rather than
quietly pointing at nothing.

### Verify a downloaded run

`memorylab runs export <run-id>` prints the archive's checked SHA-256. Use that
value from a trusted source to verify another copy offline:

```bash
.venv/bin/python -m runlog verify run.zip --sha256 "$EXPECTED_SHA256"
```

Without `--sha256`, verification checks internal consistency, not who produced
the archive. The JSON `checks` field reports `true` for a passed check, `false`
for a failed check, and `null` for one that did not run. It distinguishes an
expected digest match, internal archive verification, and emulator replay.
Add `--game packages/games/fixture` to re-execute a run recorded
with that fixture. A fork's archive can be checked without `--game`, but this
command cannot reconstruct its parent checkpoint.

## CI and supply chain

Every pull request and push to `main` runs three workflows; none needs a repository secret.

- **CI** (`.github/workflows/ci.yml`): Python lint, types and tests against the Supabase CLI's local stack; the web app (lint, types, unit tests,
  build, bundle scan, Playwright); the images, sandbox and Docker-filter tests and the compose launch smoke. The single required check is `gate`.
- **Security** (`.github/workflows/security.yml`): gitleaks over the full history, CodeQL (security-extended), pip-audit, npm audit and
  osv-scanner, hadolint, trivy (Dockerfiles and every image), actionlint and zizmor on the workflows. The single required check is `security`.
- **Scorecard** and **Release**: OpenSSF Scorecard weekly; on a `v*` tag, images are built, published to GHCR with an SBOM, a keyless cosign
  signature and a provenance attestation. Nothing is deployed.

Actions are pinned to commit SHAs and kept current by Dependabot. Details and the repository settings the owner must turn on:
[`docs/SECURITY.md`](docs/SECURITY.md#ci-and-supply-chain).

## Contributing and security

Read [`CONTRIBUTING.md`](CONTRIBUTING.md). **Report vulnerabilities privately**, not in an issue: see [`SECURITY.md`](SECURITY.md).
