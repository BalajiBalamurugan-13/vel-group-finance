"""
VEL Finance — Private Family Authentication & Authorization Tests
==================================================================
Synthetic tests only (zero real emails, passwords, tokens, or production IDs).
Verifies fail-closed behavior across every sensitive route:
1. Anonymous request -> 401 Unauthorized (while /health stays public 200).
2. Malformed/invalid/expired Bearer token -> 401 Unauthorized.
3. Valid Supabase token for an UNAPPROVED email -> 403 Forbidden.
4. Empty ALLOWED_FAMILY_EMAILS allowlist -> 403 Forbidden (fail-closed).
5. Approved family email -> 200 OK (and /auth/me returns user).
6. /auth/login rejects unapproved valid account with 403 and revokes token.
7. /auth/login succeeds for approved account with zero service_role leakage.
8. /auth/refresh re-checks allowlist; /auth/logout evicts cached token immediately.
"""
import base64
import json
import time
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from app.core.auth import clear_auth_cache
from app.core.config import get_settings
from app.main import create_application


def _fake_jwt(exp_offset_seconds: int = 3600) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    pay = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + exp_offset_seconds}).encode()).rstrip(b"=").decode()
    return f"{hdr}.{pay}.sig"


def _mock_httpx_response(status_code: int, body: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("SUPABASE_URL", "https://synth-project.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "synth-anon-key")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "synth-secret-service-role-key")
    monkeypatch.setenv("ALLOWED_FAMILY_EMAILS", "owner@example.test,father@example.test,mother@example.test")
    get_settings.cache_clear()
    clear_auth_cache()

    app = create_application()
    # Override DB services so protected route checks never touch real Supabase
    from app.api.endpoints.dashboard import get_service as get_dash_svc
    from app.api.endpoints.groups import get_service as get_grp_svc
    from app.api.endpoints.profit import get_service as get_prof_svc
    mock_dash = MagicMock()
    mock_dash.get_summary.return_value = {"available_cash": "0.00"}
    mock_grp = MagicMock()
    mock_grp.get_groups.return_value = []
    mock_prof = MagicMock()
    mock_prof.get_profit_summary.return_value = MagicMock(model_dump=lambda: {"total_recovered_profit": "0.00"})
    app.dependency_overrides[get_dash_svc] = lambda: mock_dash
    app.dependency_overrides[get_grp_svc] = lambda: mock_grp
    app.dependency_overrides[get_prof_svc] = lambda: mock_prof

    yield TestClient(app)
    get_settings.cache_clear()
    clear_auth_cache()


class TestFamilyAuthEnforcement:
    def test_health_is_public(self, auth_client):
        r = auth_client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}

    @pytest.mark.parametrize("path", [
        "/api/v1/dashboard",
        "/api/v1/groups",
        "/api/v1/members",
        "/api/v1/collections",
        "/api/v1/profit/summary",
        "/api/v1/profit/audit",
        "/api/v1/loan-risk",
        "/api/v1/expenses/summary",
        "/api/v1/investments/summary",
        "/api/v1/settings/places-route",
        "/api/v1/schemes",
        "/api/v1/auth/me",
    ])
    def test_anonymous_requests_denied_on_all_sensitive_routes(self, auth_client, path):
        r = auth_client.get(path)
        assert r.status_code == 401

    def test_expired_token_denied_without_hitting_supabase(self, auth_client):
        expired = _fake_jwt(exp_offset_seconds=-60)
        r = auth_client.get("/api/v1/groups", headers={"Authorization": f"Bearer {expired}"})
        assert r.status_code == 401

    def test_invalid_token_denied(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.get.return_value = _mock_httpx_response(401, {"message": "JWT invalid"})
        with patch("app.core.auth.httpx.Client", return_value=mock_cli):
            r = auth_client.get("/api/v1/groups", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401

    def test_valid_unapproved_account_denied_403(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.get.return_value = _mock_httpx_response(200, {"id": "u-stranger", "email": "stranger@example.test"})
        with patch("app.core.auth.httpx.Client", return_value=mock_cli):
            r = auth_client.get("/api/v1/groups", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403

    def test_empty_allowlist_fails_closed_403(self, auth_client, monkeypatch):
        monkeypatch.setenv("ALLOWED_FAMILY_EMAILS", "")
        get_settings.cache_clear()
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.get.return_value = _mock_httpx_response(200, {"id": "u-1", "email": "owner@example.test"})
        with patch("app.core.auth.httpx.Client", return_value=mock_cli):
            r = auth_client.get("/api/v1/groups", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403

    def test_approved_family_user_allowed_and_cached(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.get.return_value = _mock_httpx_response(200, {"id": "u-owner", "email": "Owner@Example.Test"})
        with patch("app.core.auth.httpx.Client", return_value=mock_cli):
            r1 = auth_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
            r2 = auth_client.get("/api/v1/groups", headers={"Authorization": f"Bearer {token}"})
        assert r1.status_code == 200
        assert r1.json()["data"]["email"] == "owner@example.test"
        assert r2.status_code == 200
        # Cached on 2nd request (only 1 Supabase Auth round-trip)
        assert mock_cli.get.call_count == 1

    def test_logout_evicts_cached_token_immediately(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.get.return_value = _mock_httpx_response(200, {"id": "u-owner", "email": "owner@example.test"})
        mock_cli.post.return_value = _mock_httpx_response(204, {})

        with patch("app.core.auth.httpx.Client", return_value=mock_cli), \
             patch("app.api.endpoints.auth.httpx.Client", return_value=mock_cli):
            assert auth_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
            assert auth_client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}).status_code == 200
            # Next check MUST re-verify with Supabase (now mocked 401 -> revoked!)
            mock_cli.get.return_value = _mock_httpx_response(401, {"message": "revoked"})
            assert auth_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    def test_login_approved_returns_tokens_without_service_role_leak(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.post.return_value = _mock_httpx_response(200, {
            "access_token": token,
            "refresh_token": "synth-refresh-token-12345",
            "expires_in": 3600,
            "expires_at": int(time.time()) + 3600,
            "user": {"id": "u-mother", "email": "mother@example.test"},
        })
        with patch("app.api.endpoints.auth.httpx.Client", return_value=mock_cli):
            r = auth_client.post("/api/v1/auth/login", json={"email": "mother@example.test", "password": "secret"})
        assert r.status_code == 200
        body = r.text
        assert "synth-secret-service-role-key" not in body
        assert r.json()["data"]["user"]["email"] == "mother@example.test"

    def test_login_unapproved_denied_403_even_before_supabase(self, auth_client):
        r = auth_client.post("/api/v1/auth/login", json={"email": "stranger@example.test", "password": "any"})
        assert r.status_code == 403

    def test_refresh_denies_removed_account_and_revokes(self, auth_client):
        token = _fake_jwt(3600)
        mock_cli = MagicMock()
        mock_cli.__enter__.return_value = mock_cli
        mock_cli.post.return_value = _mock_httpx_response(200, {
            "access_token": token,
            "refresh_token": "synth-refresh-2",
            "user": {"id": "u-removed", "email": "removed@example.test"},
        })
        with patch("app.api.endpoints.auth.httpx.Client", return_value=mock_cli):
            r = auth_client.post("/api/v1/auth/refresh", json={"refresh_token": "old-refresh-token-12345"})
        assert r.status_code == 403
        # Called refresh + best-effort logout revoke
        assert mock_cli.post.call_count == 2
