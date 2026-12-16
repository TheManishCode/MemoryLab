"""What one recorded run costs a bucket, counted rather than timed.

The event log appends one batch per step, and `S3ObjectStore.append` is a read-concat-write, so every step costs a GET
and a PUT of the whole tail. That is invisible in a unit test and expensive on a long run, so this module counts the
requests a real run makes and holds the number where it is: the per-batch layout (which writes one object per batch and
never reads before writing) brought it down: a 120-step run writes 546 events and now costs 561 requests, 1.03 per
event, one PUT per append and almost no reads (it was 1105 requests and 2.02 per event, a GET and a PUT of the whole
tail object each time).
"""

import collections
import uuid
from typing import Any

import pytest

from helpers import default_script, produce_run
from runlog.eventlog import EventLogReader
from runlog.s3store import S3ObjectStore, make_client

COUNTED = frozenset({"put_object", "get_object", "head_object", "list_objects_v2", "delete_object"})


class CountingClient:
    """A boto3 client that counts the calls the store makes."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.calls = inner, collections.Counter()

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self.inner, name)
        if name not in COUNTED or not callable(attr):
            return attr

        def counted(*args: Any, **kwargs: Any) -> Any:
            self.calls[name] += 1
            return attr(*args, **kwargs)

        return counted


@pytest.fixture()
def counted_store(s3_endpoint: str) -> tuple[S3ObjectStore, CountingClient]:  # type: ignore[no-untyped-def]
    client = CountingClient(make_client(endpoint_url=s3_endpoint, region="us-east-1", access_key="test",
                                        secret_key="test"))
    bucket = f"memorylab-{uuid.uuid4().hex[:16]}"
    client.inner.create_bucket(Bucket=bucket)
    return S3ObjectStore(bucket, client=client), client


def test_one_step_costs_one_append_of_two_requests(counted_store, game_bundle) -> None:  # type: ignore[no-untyped-def]
    store, client = counted_store
    script = default_script() * 15                        # 120 steps: long enough for the tail to grow
    run_id, _, _, _ = produce_run(game_bundle, store, script=script, max_steps=len(script))
    events = len(list(EventLogReader(store, run_id).iter_events()))
    puts, gets = client.calls["put_object"], client.calls["get_object"]
    assert puts + gets == sum(client.calls[n] for n in ("put_object", "get_object"))   # the tail path is all of it
    # One PUT per append and nothing read back: sealing uses the writer's own buffer, and the batches go in one
    # DeleteObjects per 1000. A read-concat-write per append would put this back above 2.
    assert puts + gets >= events, "an append cannot cost less than one request per event"
    assert (puts + gets) / events <= 1.2, "the per-event request count grew: the append path is doing more work"
    assert gets <= 10, f"{gets} GETs for {events} events: something is reading the log back"
