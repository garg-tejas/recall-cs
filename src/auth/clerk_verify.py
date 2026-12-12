"""Async Clerk session token verification using Clerk's JWKS endpoint."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict

import httpx
import jwt
from jwt import InvalidTokenError as JWTError
from jwt.algorithms import RSAAlgorithm

logger = logging.getLogger(__name__)

CLERK_SECRET_KEY = os.environ.get("CLERK_SECRET_KEY")
CLERK_JWKS_URL = os.environ.get("CLERK_JWKS_URL", "https://api.clerk.com/v1/jwks")
CLERK_ISSUER = os.environ.get("CLERK_ISSUER")
CLERK_AUDIENCE = os.environ.get("CLERK_AUDIENCE")

JWKS_TTL_SECONDS = 600.0
_jwks_keys: Dict[str, dict] = {}
_jwks_fetched_at = 0.0

if not CLERK_ISSUER:
    logger.warning("CLERK_ISSUER is not set; the token issuer will not be checked.")


class ClerkNotConfigured(RuntimeError):
    """CLERK_SECRET_KEY is missing, so Clerk tokens cannot be verified."""


async def _fetch_jwks() -> None:
    global _jwks_keys, _jwks_fetched_at
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            CLERK_JWKS_URL,
            headers={"Authorization": f"Bearer {CLERK_SECRET_KEY}"},
        )
        resp.raise_for_status()
    _jwks_keys = {k["kid"]: k for k in resp.json().get("keys", []) if k.get("kid")}
    _jwks_fetched_at = time.monotonic()


async def _signing_key(kid: str) -> dict:
    """Cached key for `kid`; refetch when the cache is stale or the kid is unknown."""
    stale = time.monotonic() - _jwks_fetched_at > JWKS_TTL_SECONDS
    if stale or kid not in _jwks_keys:
        await _fetch_jwks()
    key = _jwks_keys.get(kid)
    if key is None:
        raise JWTError("No matching JWKS key found for the token's kid")
    return key


async def verify_clerk_session_token(token: str) -> Dict[str, Any]:
    """
    Verify a Clerk session JWT against Clerk's JWKS and return its payload
    (including 'sub', the Clerk user id).

    Raises ClerkNotConfigured if CLERK_SECRET_KEY is unset, and JWTError if the
    token is invalid or expired.
    """
    if not CLERK_SECRET_KEY:
        raise ClerkNotConfigured("CLERK_SECRET_KEY is required to verify Clerk tokens.")

    kid = jwt.get_unverified_header(token).get("kid")
    if not kid:
        raise JWTError("Token missing 'kid' header")

    public_key = RSAAlgorithm.from_jwk(json.dumps(await _signing_key(kid)))

    decode_kwargs: dict[str, Any] = {"algorithms": ["RS256"]}
    if CLERK_ISSUER:
        decode_kwargs["issuer"] = CLERK_ISSUER
    if CLERK_AUDIENCE:
        decode_kwargs["audience"] = CLERK_AUDIENCE
    else:
        decode_kwargs["options"] = {"verify_aud": False}

    return jwt.decode(token, public_key, **decode_kwargs)
