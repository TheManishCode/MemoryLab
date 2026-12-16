# Architecture

One page on what the parts are, how a run moves through them, and the few rules the design is built around. The full
specification is the document at the repository root; the decisions behind each choice are in
[`DECISIONS.md`](DECISIONS.md); what is built and what still needs the owner is in [`LAUNCH.md`](LAUNCH.md) and
[`BLOCKED.md`](BLOCKED.md).

## The parts

| Part | What it does |
|---|---|
| `apps/web` | Next.js front end. The browser holds no tokens: a server-side proxy (`/bff/*`) keeps the session in HttpOnly cookies and adds the bearer token upstream. The CSP is built per request with a nonce. |
| `services/api` | Public API. Verifies the Supabase JWT, reads through row-level security, enforces quotas and rate limits, and issues signed URLs for frames and export bundles. |
| `services/accounts` | Signup, reset and magic link through GoTrue, answering identically for known and unknown addresses. |
| `services/orchestrator` | Starts one sandbox per run, watches it, and finalises the run when it ends. Holds no Docker socket. |
| `services/dockerproxy` | The only holder of the Docker socket: a default-deny filter that accepts exactly the calls the orchestrator makes, after checking every field. |
| `services/worker` | Runs inside the sandbox container. Holds the provider key, drives the emulator and the agent loop, and streams events, frames and checkpoints to ingest. |
| `services/egressproxy` | The sandbox network's only way out: an allow-list of ingest and the model provider. |
| `services/ingest` | The writer. Per-run token, validates and redacts, appends to the event log, stores frames and checkpoints, seals the manifest, builds the export bundle. |
| `packages/labharness` | The emulator harness: PyBoy in a child process, a deterministic memory service, the agent loop, presets, and the detectors that check what the agent claims. |
| `packages/runlog` | The record: event log format, redaction, object store (directory or bucket), manifest, export bundle, replay and verification. |
| `packages/cli` | The same operations from a terminal: log in, start a run, watch it, fork it, export and verify. |
| `infra/` | Postgres and auth (Supabase), container images, and the compose stack including the smoke launch. |

## How a run moves through it

```
 visitor ──► web ──► api ──► orchestrator ──► dockerproxy ──► worker (sandbox)
              │        │                                        │  │
              │        │                            events ─────┘  └───── frames, checkpoints
              │        │                                        │
              │        └─────────── postgres (runs, index, checkpoints, experiments)
              │                                                 │
              └── frames, export ◄── api ◄── ingest ◄───────────┘
                                            │
                                      object store (directory or bucket)
```

1. A visitor submits a configuration. The API checks the quota and the configuration, records the run, and asks the
   orchestrator to start it.
2. The orchestrator asks `dockerproxy` for a sandbox. The filter checks the request field by field and forwards a
   document it built itself, never the client's bytes. The worker starts with a per-run token and no network route
   except the egress proxy.
3. The worker loads the game bundle, gives the model its tools, and steps the emulator. Every step appends events to
   ingest, samples frames, and writes checkpoints. The model's calls go out through the egress allow-list; the provider
   key never leaves the worker.
4. Ingest redacts each payload, appends it to the run's log (one object per batch), stores frames and checkpoints, and
   keeps the index the API reads.
5. When the run ends, the orchestrator finalises it. Ingest seals the event log and the manifest; the export bundle is
   built from the sealed log on demand.
6. The API answers a frame request with a 302 to a signed URL for the nearest sampled frame, and an export request with
   the bundle's sha256 and a signed URL, after checking the stored bundle against the recorded hash and re-running the
   redaction scan over every file in it.

## The rules the design is built around

- **The lab computes the score, the agent does not report it.** The score comes from the game's own memory, so an agent
  that lies about its progress changes nothing.
- **Every run can be re-executed.** `python -m runlog verify run.zip --game <bundle>` replays the recorded actions in the
  emulator and compares the per-step RAM digests, the memory writes and the score. A forged action, digest or score is
  caught, not just a checksum.
- **Redaction runs at every ingress and again on the way out.** Provider keys are removed from what the worker sends,
  the pattern layer removes credential-shaped text at ingest, and an export bundle is re-scanned file by file before a
  URL is issued; a hit refuses the export.
- **One variable per experiment.** Runs that differ in one memory setting are compared per arm, with a bootstrap
  confidence interval and a permutation test rather than a pooled mean.
- **The sandbox is assumed hostile.** No Docker socket, no route out except an allow-list, non-root, read-only root
  filesystem, capabilities dropped, and a filter that refuses every API call it was not written for.
- **The store is a protocol with two implementations.** A directory and an S3 bucket pass the same contract suite, and
  the export, the manifest and the API's frame routes are tested on both.

## Where to read next

- `Memory Lab — Architecture, API, Wireframes & Security Plan.md` (repository root): the full specification.
- [`DECISIONS.md`](DECISIONS.md): every choice with the alternatives and how to reverse it.
- [`SECURITY.md`](SECURITY.md): the threat model and the evidence for each control.
- [`LAUNCH.md`](LAUNCH.md): deployment requirements, and the checklist a reviewer can reproduce.
- [`HANDOFF.md`](HANDOFF.md): processes, environment and how to run each part.
