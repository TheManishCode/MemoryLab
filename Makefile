# Local gate commands. Everything runs on this machine; nothing is deployed.
BIN := $(CURDIR)/.venv/bin
PKGS := packages/labharness packages/runlog services/ingest services/egressproxy services/dockerproxy services/worker services/orchestrator services/api services/accounts packages/cli

.PHONY: sync test lint secrets gate web images smoke replay-smoke launch demo compare bench docs-check
sync:
	uv sync --all-packages --all-groups

test:
	@for p in $(PKGS); do echo "== test $$p"; (cd $$p && $(BIN)/python -m pytest tests -q -p no:cacheprovider) || exit 1; done
	@echo "== test scripts"; $(BIN)/python -m pytest scripts/tests -q -p no:cacheprovider

lint:
	$(BIN)/ruff check packages services scripts
	@for p in $(PKGS); do echo "== mypy $$p"; (cd $$p && $(BIN)/mypy src) || exit 1; done

secrets:
	gitleaks git --no-banner
	gitleaks dir --no-banner .

# Web: lint (incl. the no-raw-html rule), types, unit tests, production build, the built-bundle secret scan (also against this stack's
# real secret keys), then the browser tests (Playwright + axe + Lighthouse) against that build and the full local stack.
SUPABASE := $(HOME)/.local/bin/supabase
web:
	$(BIN)/ruff check apps/web/e2e
	cd apps/web && npm run lint && npm run typecheck && npm test && MEMORYLAB_PUBLISHABLE_KEY=build-placeholder npm run build
	cd apps/web && MEMORYLAB_SCAN_FORBIDDEN="$$($(SUPABASE) status --workdir $(CURDIR)/infra -o env 2>/dev/null | grep -E '^(SECRET_KEY|SERVICE_ROLE_KEY|JWT_SECRET)=' | cut -d= -f2- | tr -d '"' | paste -sd,)" npm run scan
	cd apps/web && npx playwright test

gate: export MEMORYLAB_REQUIRE_DB=1
gate: lint test web secrets replay-smoke demo compare docs-check  # demo, compare and docs-check are the reviewer's path: if any rots, the gate says so

# Launch readiness (docs/LAUNCH.md): build every image, then boot the whole stack from infra/compose.yaml and play a scripted run and a
# fork through the CLI, with the header, hardening and key-leak checks. Needs `supabase start --workdir infra` and Docker.
images:
	infra/docker/build.sh --all

smoke:
	$(BIN)/python scripts/launch_smoke.py

replay-smoke:
	$(BIN)/python scripts/replay_smoke.py

launch: images smoke

# The five-minute path: no services, no account, no key. Records a scripted run in the bundled game, verifies it by
# re-executing the recorded actions in the emulator, records the same run with memory switched off, and compares the
# two. Writes into build/demo/, which is gitignored.
demo:
	@test -x $(BIN)/python || { echo "no venv yet: run 'uv sync --all-packages --all-groups' first"; exit 1; }
	@mkdir -p build/demo && rm -f build/demo/*.zip
	$(BIN)/python -m runlog demo --game packages/games/fixture --out build/demo/run.zip
	$(BIN)/python -m runlog verify build/demo/run.zip --game packages/games/fixture
	$(BIN)/python -m runlog demo --game packages/games/fixture --out build/demo/no-memory.zip --no-memory
	$(BIN)/python -m runlog compare-demo build/demo/run.zip build/demo/no-memory.zip
	@echo "wrote build/demo/run.zip and build/demo/no-memory.zip"

# What memory changes: the same scenario twice on the same step budget, memory on and off, compared from each arm's own
# event log. Fails if the arms stop differing, so a memory regression turns the gate red. Writes into build/compare/.
compare:
	@test -x $(BIN)/python || { echo "no venv yet: run 'uv sync --all-packages --all-groups' first"; exit 1; }
	@mkdir -p build/compare && rm -f build/compare/*.zip
	$(BIN)/python -m runlog compare-arms --game packages/games/fixture --out build/compare

# The numbers the store's design rests on, measured again on this machine: what a step costs a bucket in requests, the
# size of an export against the 64 MiB object cap, and the cost of an append. Not in the gate: it is slower than the
# rest and it is evidence, not a check.
bench:
	@test -x $(BIN)/python || { echo "no venv yet: run 'uv sync --all-packages --all-groups' first"; exit 1; }
	$(BIN)/python -m runlog bench --game packages/games/fixture

# The documents are part of the reviewer's path, so they are checked like code: every file and `file::test` reference in
# every markdown file has to resolve, and a renamed test fails the build instead of leaving a claim pointing at nothing.
docs-check:
	@test -x $(BIN)/python || { echo "no venv yet: run 'uv sync --all-packages --all-groups' first"; exit 1; }
	$(BIN)/python scripts/check_docs.py
