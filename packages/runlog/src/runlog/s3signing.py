"""Presigned GET URLs from an S3-compatible bucket: the production half of the API's `UrlSigner`.

It lives beside the store because it is the same connection: one bucket, one endpoint, one set of credentials, read
from the same environment variables. The API passes the URL to the browser, which fetches the object straight from
the bucket, so nothing proxies the bytes and the API never holds the credential that the signature carries.

A presigned URL is a bearer capability for one object until it expires, exactly like the local signer's token, so it
is never logged and never cached. The ceiling is S3's own: seven days.
"""

from typing import Any

from .s3store import make_client
from .store import check_key

MAX_TTL_S = 7 * 24 * 3600


class S3UrlSigner:
    def __init__(self, bucket: str, *, client: Any = None, endpoint_url: str | None = None,
                 region: str | None = None, access_key: str | None = None, secret_key: str | None = None,
                 max_ttl_s: int = MAX_TTL_S) -> None:
        if not isinstance(bucket, str) or not bucket:
            raise ValueError("a bucket name is required")
        if max_ttl_s < 1:
            raise ValueError("max_ttl_s must be positive")
        self.bucket, self.max_ttl_s = bucket, min(max_ttl_s, MAX_TTL_S)
        self._client: Any = client if client is not None else make_client(
            endpoint_url=endpoint_url, region=region, access_key=access_key, secret_key=secret_key)

    def sign_get(self, key: str, ttl_s: int) -> str:
        check_key(key)
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or not 1 <= ttl_s <= self.max_ttl_s:
            raise ValueError(f"ttl_s must be an integer between 1 and {self.max_ttl_s}")
        url: str = self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=ttl_s)
        return url
