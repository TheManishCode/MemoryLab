"""Presigned URLs are only worth having if the URL a browser receives actually serves the object, so the test fetches
it over HTTP instead of inspecting the string."""

import urllib.error
import urllib.request
import uuid

import pytest

from runlog.s3signing import MAX_TTL_S, S3UrlSigner
from runlog.s3store import S3ObjectStore, make_client
from runlog.store import BadKey

# The client comes from the same factory a deployment uses, not a bare boto3.client: the signing version it pins is
# part of what a presigned URL has to get right, and a test with its own client would not notice.
CREDS = {"access_key": "test", "secret_key": "test", "region": "us-east-1"}


@pytest.fixture()
def signed(s3_endpoint: str) -> tuple[S3UrlSigner, S3ObjectStore]:
    client = make_client(endpoint_url=s3_endpoint, **CREDS)  # type: ignore[arg-type]
    bucket = f"memorylab-{uuid.uuid4().hex[:16]}"
    client.create_bucket(Bucket=bucket)
    store = S3ObjectStore(bucket, client=client)
    store.put("runs/a/frames/0000001.png", b"\x89PNG\r\n\x1a\nframe")
    return S3UrlSigner(bucket, client=client), store


def _fetch(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read()


def test_the_url_a_browser_gets_serves_the_object(signed: tuple[S3UrlSigner, S3ObjectStore]) -> None:
    signer, _ = signed
    status, body = _fetch(signer.sign_get("runs/a/frames/0000001.png", 60))
    assert status == 200 and body == b"\x89PNG\r\n\x1a\nframe"


def test_a_key_that_is_not_there_is_refused_by_the_bucket(signed: tuple[S3UrlSigner, S3ObjectStore]) -> None:
    signer, _ = signed
    url = signer.sign_get("runs/a/frames/0000002.png", 60)
    with pytest.raises(urllib.error.HTTPError) as caught:
        _fetch(url)
    assert caught.value.code == 404


def test_an_unsigned_key_is_refused(signed: tuple[S3UrlSigner, S3ObjectStore]) -> None:
    signer, _ = signed
    with pytest.raises(BadKey):
        signer.sign_get("../etc/passwd", 60)


@pytest.mark.parametrize("ttl", [0, -1, 1.5, True, MAX_TTL_S + 1])
def test_a_ttl_outside_the_bucket_ceiling_is_refused(signed: tuple[S3UrlSigner, S3ObjectStore],
                                                     ttl: object) -> None:
    signer, _ = signed
    with pytest.raises(ValueError):
        signer.sign_get("runs/a/frames/0000001.png", ttl)  # type: ignore[arg-type]


def test_the_url_names_the_object_and_the_expiry(signed: tuple[S3UrlSigner, S3ObjectStore]) -> None:
    signer, _ = signed
    url = signer.sign_get("runs/a/frames/0000001.png", 120)
    assert "runs/a/frames/0000001.png" in url and "X-Amz-Signature=" in url and "X-Amz-Expires=120" in url
