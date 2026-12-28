"""
VEL Finance — Private Family Authentication & Authorization
============================================================
Server-side Bearer JWT verification against Supabase Auth plus explicit
email allowlist enforcement.

Security guarantees:
- Fail-closed: anonymous, invalid, expired, revoked, and valid-but-unapproved
  accounts are ALL denied (401/403).
- Empty ALLOWED_FAMILY_EMAILS denies every request (403) when AUTH_REQUIRED=True.
- No public signup, no hardcoded passwords, no production user IDs or emails.
- SUPABASE_SERVICE_ROLE_KEY is NEVER exposed to browsers or returned by APIs.
- Short-TTL (30s) in-memory cache keyed by SHA-256 token hash avoids redundant
  Supabase Auth round-trips; checks JWT `exp` and evicts immediately on logout.
"""
from dataclasses import dataclass
import base64
import hashlib
import json
import logging
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer(auto_error=False)
_cache_lock = threading.Lock()
_TOKEN_CACHE: dict[str, tuple["AuthenticatedFamilyUser", float]] = {}


@dataclass(frozen=True)
class AuthenticatedFamilyUser:
    id: str
    email: str


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _extract_jwt_exp(token: str) -> Optional[float]:
    """Read unverified `exp` claim strictly for early cache-expiry checks."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")))
        exp = payload.get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:
        return None


def evict_cached_token(token: Optional[str]) -> None:
    """Immediately remove a token from the in-memory verification cache (e.g. logout)."""
    if not token:
        return
    key = _hash_token(token)
    with _cache_lock:
        _TOKEN_CACHE.pop(key, None)


def clear_auth_cache() -> None:
    """Clear the entire token cache (used by tests)."""
    with _cache_lock:
        _TOKEN_CACHE.clear()


def _fetch_supabase_user(token: str) -> dict:
    """
    Authoritatively verify an access token with Supabase Auth (`GET /auth/v1/user`).
    Raises HTTPException(401) if invalid/expired/revoked, or 503 if auth is misconfigured.
    """
    settings = get_settings()
    if not settings.SUPABASE_URL:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )
    api_key = settings.SUPABASE_ANON_KEY or settings.SUPABASE_SERVICE_ROLE_KEY
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )

    url = f"{settings.SUPABASE_URL.rstrip('/')}/auth/v1/user"
    try:
        with httpx.Client(timeout=10.0, http2=False) as client:
            resp = client.get(
                url,
                headers={
                    "apikey": api_key,
                    "Authorization": f"Bearer {token}",
                },
            )
    except httpx.HTTPError as exc:
        logger.warning("Supabase Auth verification request failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to verify session. Please try again.",
        ) from exc

    if resp.status_code in (401, 403):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if resp.status_code != 200:
        logger.error("Unexpected Supabase Auth response status=%s", resp.status_code)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service returned an unexpected error.",
        )

    data = resp.json()
    if not isinstance(data, dict) or not data.get("id") or not data.get("email"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token payload.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return data


def assert_family_email_allowed(email: str) -> str:
    """
    Fail-closed explicit authorization check against ALLOWED_FAMILY_EMAILS.
    Returns normalized lowercase email or raises HTTP 403.
    """
    settings = get_settings()
    allowed = settings.get_allowed_family_emails()
    normalized = (email or "").strip().lower()
    if not allowed:
        logger.error("ALLOWED_FAMILY_EMAILS is empty — denying access fail-closed.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Family access allowlist is not configured on the server.",
        )
    if not normalized or normalized not in allowed:
        logger.warning("Denied access for unapproved account.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account is not authorized to access VEL Group Finance.",
        )
    return normalized


def verify_access_token(token: str) -> AuthenticatedFamilyUser:
    """Verify Bearer access token + check explicit family allowlist."""
    settings = get_settings()
    now = time.time()
    exp = _extract_jwt_exp(token)
    if exp is not None and exp <= now:
        evict_cached_token(token)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cache_key = _hash_token(token)
    with _cache_lock:
        cached = _TOKEN_CACHE.get(cache_key)
        if cached is not None:
            user, expires_at = cached
            if now < expires_at and (exp is None or now < exp):
                # Re-check allowlist in case env config changed
                assert_family_email_allowed(user.email)
                return user
            _TOKEN_CACHE.pop(cache_key, None)

    data = _fetch_supabase_user(token)
    normalized_email = assert_family_email_allowed(str(data["email"]))
    user = AuthenticatedFamilyUser(id=str(data["id"]), email=normalized_email)

    ttl = max(0.0, float(settings.AUTH_CACHE_TTL_SECONDS))
    if ttl > 0:
        cache_until = min(now + ttl, exp) if exp is not None else (now + ttl)
        with _cache_lock:
            _TOKEN_CACHE[cache_key] = (user, cache_until)
            # Keep memory bounded
            if len(_TOKEN_CACHE) > 256:
                stale = [k for k, (_, until) in _TOKEN_CACHE.items() if until <= now]
                for k in stale:
                    _TOKEN_CACHE.pop(k, None)

    return user


def require_family_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> AuthenticatedFamilyUser:
    """
    FastAPI router dependency protecting all sensitive endpoints.
    Always denies anonymous, invalid, expired, revoked, and unapproved requests.
    """
    settings = get_settings()
    if not settings.AUTH_REQUIRED:
        return AuthenticatedFamilyUser(id="dev-bypass", email="dev@local")

    if request.method.upper() == "OPTIONS":
        return AuthenticatedFamilyUser(id="preflight", email="preflight@local")

    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return verify_access_token(credentials.credentials.strip())
