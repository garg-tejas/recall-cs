"""DATABASE_URL normalisation for the asyncpg driver."""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SYNC_SCHEMES = {"postgres", "postgresql", "postgresql+psycopg", "postgresql+psycopg2"}


def to_async_url(url: str) -> str:
    """Return `url` with the asyncpg driver and asyncpg's `ssl` query parameter.

    Managed providers hand out `postgres://…?sslmode=require`; asyncpg accepts
    neither that scheme nor the `sslmode` name.
    """
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in _SYNC_SCHEMES:
        scheme = "postgresql+asyncpg"
    elif scheme != "postgresql+asyncpg":
        return url
    query = [("ssl" if k == "sslmode" else k, v) for k, v in parse_qsl(parts.query)]
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
