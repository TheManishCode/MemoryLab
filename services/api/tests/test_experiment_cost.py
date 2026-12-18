"""The cost of the experiment summary, measured through the route a stranger can call.

`GET /experiments/{id}` runs the per-arm statistics on every request, and a public experiment is readable without
being its owner. The sampled permutation branch is the expensive part: it relabels a 50-run experiment 20,000 times.
This holds the route's own cost at the 50-run cap, measured as the difference against a two-run experiment so the
database work (which both do) cancels out and the assertion is about the summary, not the machine.
"""

import statistics
import time
from typing import Any

from conftest import Env
from test_experiments import arm, get, post_ok

PRESETS = ["general@1", "none@1", "failures_only@1", "read_first_test_theories@1"]
CEILING_MS = 60.0          # the summary's own cost at the cap: about 20 ms measured, about 150 ms before the fix


def _median_ms(call: Any, rounds: int = 3) -> float:
    call()                                                     # warm-up: the first call pays for imports and caches
    timings = []
    for _ in range(rounds):
        started = time.perf_counter()
        call()
        timings.append((time.perf_counter() - started) * 1000)
    return statistics.median(timings)


def test_a_public_experiment_at_the_run_cap_does_not_pay_a_permutation_loop(env: Env) -> None:
    owner, game = env.user(), env.game()
    small = [arm(env, owner, game, "general@1", score=10), arm(env, owner, game, "none@1", score=20)]
    small_id = post_ok(env, owner, small, visibility="public")
    big = [arm(env, owner, game, PRESETS[i % 2], score=i) for i in range(50)]
    big_id = post_ok(env, owner, big, visibility="public")

    small_ms = _median_ms(lambda: get(env, None, small_id))    # unauthenticated: the stranger's path
    big_ms = _median_ms(lambda: get(env, None, big_id))
    assert get(env, None, big_id).status_code == 200
    assert big_ms - small_ms < CEILING_MS, (
        f"a 50-run summary costs {big_ms - small_ms:.0f} ms more than a 2-run one ({big_ms:.0f} ms against "
        f"{small_ms:.0f} ms); the permutation loop is being paid per request again"
    )
