"""`make bench` reports numbers it measured, so the tests check the numbers against the runs they came from."""

from pathlib import Path

import pytest

from runlog.bench import measure_bucket, measure_long_run, render, run_bench

GAME = Path(__file__).resolve().parents[2] / "games" / "fixture"


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> dict:
    return run_bench(GAME, steps=6, bucket_steps=5)


def test_the_local_arm_reports_what_the_run_it_made_contained(small) -> None:
    local = small["local"]
    assert local["steps"] == 6
    assert local["events"] > local["steps"]           # every step emits more than one event
    assert local["bundle_bytes"] > 0
    assert local["appends"] > 0
    assert local["append_ms_median"] >= 0 and local["append_ms_p95"] >= local["append_ms_median"]
    assert local["frames"] > 0                        # the default policy captures every fifth step
    assert local["bytes_per_frame"] > 0
    assert small["bundle_percent_of_cap"] == pytest.approx(
        100 * local["bundle_bytes"] / small["object_cap_bytes"], abs=0.01
    )


def test_the_bucket_arm_counts_the_requests_the_store_made(small) -> None:
    bucket = small["bucket"]
    assert bucket["events"] > 0
    assert bucket["requests"] == sum(
        bucket[key] for key in ("puts", "gets", "heads", "lists", "deletes")
    )
    assert bucket["requests"] >= bucket["events"], "one request per event at the very least"
    assert bucket["requests_per_event"] >= 1.0
    assert bucket["puts"] >= bucket["frames"]


def test_a_longer_run_costs_more_so_the_numbers_are_measured_not_written_down() -> None:
    short = measure_long_run(GAME, 4)
    long = measure_long_run(GAME, 12)
    assert long["events"] > short["events"]
    assert long["bundle_bytes"] > short["bundle_bytes"]
    assert long["appends"] > short["appends"]


def test_the_table_prints_the_measured_values(small) -> None:
    table = render(small)
    local = small["local"]
    assert "measured by this command" in table
    assert f"{local['bundle_bytes'] / (1024 * 1024):.2f} MiB" in table
    assert str(small["bucket"]["requests"]) in table
    assert f"{local['frames']} PNGs" in table
    assert "not of a model" in table


def test_the_bucket_arm_reports_its_own_append_cost() -> None:
    bucket = measure_bucket(GAME, 5)
    assert bucket["appends"] > 0
    assert bucket["append_ms_median"] > 0
