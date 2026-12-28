"""
VEL Finance — Private Family Auth Endpoints
============================================
No public signup. Only approved family accounts (ALLOWED_FAMILY_EMAILS)
may sign in, refresh sessions, or access any protected endpoint.
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx
from pydantic import BaseModel, Field

from app.core.auth import (
    AuthenticatedFamilyUser,
    assert_family_email_allowed,
    evict_cached_token,
    require_family_user,
)
from app.core.config import get_settings
from app.schemas import SuccessResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Auth"])
_bearer_optional = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=512)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=2048)


def _get_auth_headers() -> tuple[str, str]:
    settings = get_settings()
    if not settings.SUPABASE_URL:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )
    # Prefer SUPABASE_ANON_KEY strictly server-side; fallback to service role only on backend.
    api_key = settings.SUPABASE_ANON_KEY or settings.SUPABASE_SERVICE_ROLE_KEY
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )
    return settings.SUPABASE_URL.rstrip("/"), api_key


def _revoke_token(base_url: str, api_key: str, access_token: Optional[str]) -> None:
    if not access_token:
        return
    try:
        with httpx.Client(timeout=8.0, http2=False) as client:
            client.post(
                f"{base_url}/auth/v1/logout",
                headers={
                    "apikey": api_key,
                    "Authorization": f"Bearer {access_token}",
                },
            )
    except httpx.HTTPError as exc:
        logger.warning("Best-effort Supabase logout failed: %s", exc)


@router.post("/login", response_model=SuccessResponse)
def login(payload: LoginRequest):
    """
    Private email/password sign-in for approved family accounts only.
    Valid Supabase accounts NOT in ALLOWED_FAMILY_EMAILS are immediately revoked and denied (403).
    """
    email = payload.email.strip().lower()
    # Fail-closed check before even hitting Supabase Auth if allowlist is empty
    assert_family_email_allowed(email)

    base_url, api_key = _get_auth_headers()
    try:
        with httpx.Client(timeout=12.0, http2=False) as client:
            resp = client.post(
                f"{base_url}/auth/v1/token?grant_type=password",
                headers={"apikey": api_key, "Content-Type": "application/json"},
                json={"email": email, "password": payload.password},
            )
    except httpx.HTTPError as exc:
        logger.warning("Supabase Auth login request failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to reach authentication service. Please try again.",
        ) from exc

    if resp.status_code in (400, 401):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if resp.status_code != 200:
        logger.error("Unexpected Supabase login response status=%s", resp.status_code)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service error. Please try again later.",
        )

    data = resp.json()
    user_obj = data.get("user") or {}
    verified_email = str(user_obj.get("email") or "").strip().lower()
    access_token = data.get("access_token")
    refresh_token = data.get("refresh_token")

    try:
        assert_family_email_allowed(verified_email)
    except HTTPException:
        _revoke_token(base_url, api_key, access_token)
        raise

    return SuccessResponse(
        data={
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": data.get("expires_in"),
            "expires_at": data.get("expires_at"),
            "user": {
                "id": str(user_obj.get("id") or ""),
                "email": verified_email,
            },
        },
        message="Signed in successfully.",
    )


@router.post("/refresh", response_model=SuccessResponse)
def refresh_session(payload: RefreshRequest):
    """Refresh an active approved family session."""
    base_url, api_key = _get_auth_headers()
    try:
        with httpx.Client(timeout=12.0, http2=False) as client:
            resp = client.post(
                f"{base_url}/auth/v1/token?grant_type=refresh_token",
                headers={"apikey": api_key, "Content-Type": "application/json"},
                json={"refresh_token": payload.refresh_token},
            )
    except httpx.HTTPError as exc:
        logger.warning("Supabase Auth refresh failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to refresh session. Please try again.",
        ) from exc

    if resp.status_code in (400, 401):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service error. Please try again later.",
        )

    data = resp.json()
    user_obj = data.get("user") or {}
    verified_email = str(user_obj.get("email") or "").strip().lower()
    access_token = data.get("access_token")

    try:
        assert_family_email_allowed(verified_email)
    except HTTPException:
        _revoke_token(base_url, api_key, access_token)
        raise

    return SuccessResponse(
        data={
            "access_token": access_token,
            "refresh_token": data.get("refresh_token"),
            "expires_in": data.get("expires_in"),
            "expires_at": data.get("expires_at"),
            "user": {
                "id": str(user_obj.get("id") or ""),
                "email": verified_email,
            },
        },
        message="Session refreshed.",
    )


@router.post("/logout", response_model=SuccessResponse)
def logout(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_optional),
):
    """Evict token from backend cache and revoke session in Supabase Auth."""
    token = credentials.credentials.strip() if credentials and credentials.credentials else None
    evict_cached_token(token)
    if token:
        try:
            base_url, api_key = _get_auth_headers()
            _revoke_token(base_url, api_key, token)
        except HTTPException:
            pass
    return SuccessResponse(data={"logged_out": True}, message="Signed out successfully.")


@router.get("/me", response_model=SuccessResponse)
def get_current_user(user: AuthenticatedFamilyUser = Depends(require_family_user)):
    """Return the currently authenticated approved family user."""
    return SuccessResponse(
        data={"id": user.id, "email": user.email},
        message="Authenticated.",
    )
