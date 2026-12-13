"""The internal orchestrator client: what a caller sees when the service answers oddly.

No database: every case here is a transport answer, so the client is exercised through an httpx mock transport.
"""

import httpx
import pytest

from api.orchestrator_client import HttpOrchestrator, SubmitUnknown, UpstreamError


def client(handler: object, **kw: object) -> HttpOrchestrator:
    c = HttpOrchestrator("http://orch.test", b"o" * 40, **kw)      # type: ignore[arg-type]
    c._http = httpx.Client(base_url="http://orch.test", transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
                           follow_redirects=False)
    return c


def test_a_200_that_is_not_json_is_an_upstream_error_not_a_crash() -> None:
    """A proxy page or a truncated body arrives as a 200 with the wrong content type. That is an upstream failure
    like any other: the caller gets the same 502 the client answers for every other odd answer, not a 500."""
    c = client(lambda request: httpx.Response(200, text="<html>upstream says hi</html>"))
    with pytest.raises(UpstreamError) as exc:
        c.snapshot()
    assert (exc.value.status, exc.value.code) == (502, "internal")


def test_an_upstream_error_detail_never_reaches_the_caller() -> None:
    c = client(lambda request: httpx.Response(500, json={"code": "psycopg.OperationalError: password authentication"}))
    with pytest.raises(UpstreamError) as exc:
        c.snapshot()
    assert (exc.value.status, exc.value.code) == (502, "internal")


def test_a_code_the_api_knows_is_passed_through_with_its_retry_hint() -> None:
    c = client(lambda request: httpx.Response(409, json={"code": "capacity_full"}, headers={"retry-after": "30"}))
    with pytest.raises(UpstreamError) as exc:
        c.submit({"run_id": "r"})
    assert (exc.value.status, exc.value.code, exc.value.retry_after_s) == (409, "capacity_full", 30)


def test_a_submit_that_may_have_landed_is_unknown_rather_than_refused() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    with pytest.raises(SubmitUnknown):
        client(boom).submit({"run_id": "r"})
    with pytest.raises(UpstreamError) as exc:                    # a stop is safe to report as a plain failure
        client(boom).stop("r", "actor")
    assert (exc.value.status, exc.value.code) == (503, "capacity_full")
