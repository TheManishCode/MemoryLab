"""The frame and export routes with a bucket behind them.

`test_blobs.py` covers these routes on a directory, where a frame URL is the API's own `/_blob/` route. With a bucket
the chain is different in the way that matters: the route answers 302 to a presigned URL on the bucket's own origin and
the browser fetches the bytes from there, so nothing about it is exercised by the local case. These tests follow the
redirect and fetch the frame and the bundle the way a browser would.
"""

import hashlib
import urllib.error
import urllib.request

import pytest
from runlog.storefactory import open_signer, open_store

from conftest import bucket_env
from test_authz_matrix import seed
from test_blobs import PNG, put_frames, seal


@pytest.fixture()
def wired(make_env, s3_endpoint: str):  # type: ignore[no-untyped-def]
    """The API wired to a bucket the way a deployment wires it: one spec, read by `open_store` and `open_signer`."""
    spec, env_vars = bucket_env(s3_endpoint)
    store, signer = open_store(spec, env_vars), open_signer(spec, env_vars)
    return make_env(store=store, signer_obj=signer), store


def fetch(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read()


def test_a_frame_redirects_to_the_bucket_and_that_url_serves_the_frame(wired) -> None:  # type: ignore[no-untyped-def]
    env, store = wired
    ids = seed(env, "public")
    put_frames(env, ids["run"], [0, 10])
    r = env.client.get(f"/api/v1/runs/{ids['run']}/frames/12", follow_redirects=False)
    assert r.status_code == 302 and r.headers["x-frame-step"] == "10"
    url = r.headers["location"]
    assert url.startswith("http") and "/_blob/" not in url          # the API's own route is not what a bucket uses
    assert "X-Amz-Signature=" in url                                # a presigned URL, not a bare key
    status, body = fetch(url)
    assert status == 200 and body == PNG + b"10"


def test_the_nearest_frame_at_or_before_the_step_still_holds_on_a_bucket(wired) -> None:  # type: ignore[no-untyped-def]
    env, _ = wired
    ids = seed(env, "public")
    put_frames(env, ids["run"], [0, 10, 20])
    for step, expected in ((0, 0), (9, 0), (10, 10), (15, 10), (999, 20)):
        r = env.client.get(f"/api/v1/runs/{ids['run']}/frames/{step}", follow_redirects=False)
        assert r.status_code == 302 and r.headers["x-frame-step"] == str(expected)


def test_no_frame_on_a_bucket_is_still_a_404(wired) -> None:  # type: ignore[no-untyped-def]
    env, _ = wired
    ids = seed(env, "public")
    assert env.client.get(f"/api/v1/runs/{ids['run']}/frames/5").status_code == 404
    put_frames(env, ids["run"], [10])
    assert env.client.get(f"/api/v1/runs/{ids['run']}/frames/9").status_code == 404


def test_export_returns_a_presigned_url_that_serves_the_bundle(wired) -> None:  # type: ignore[no-untyped-def]
    env, store = wired
    ids = seed(env, "public")
    blob = seal(env, ids["run"])
    r = env.client.get(f"/api/v1/runs/{ids['run']}/export")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sha256"] == hashlib.sha256(blob).hexdigest() and body["bytes"] == len(blob)
    assert "/_blob/" not in body["url"] and "X-Amz-Signature=" in body["url"]
    status, served = fetch(body["url"])
    assert status == 200 and served == blob


def test_export_refuses_a_bundle_whose_stored_hash_does_not_match_on_a_bucket(wired) -> None:  # type: ignore[no-untyped-def]
    env, store = wired
    ids = seed(env, "public")
    seal(env, ids["run"], sha="0" * 64)
    r = env.client.get(f"/api/v1/runs/{ids['run']}/export")
    assert r.status_code == 409 and r.json()["code"] == "export_refused"


def test_a_run_that_is_not_finished_has_no_export_on_a_bucket(wired) -> None:  # type: ignore[no-untyped-def]
    env, store = wired
    ids = seed(env, "public")
    seal(env, ids["run"], status="running")
    r = env.client.get(f"/api/v1/runs/{ids['run']}/export")
    assert r.status_code == 409 and r.json()["code"] == "export_not_ready"
