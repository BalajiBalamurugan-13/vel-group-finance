"""
Shared pytest configuration.
Disables AUTH_REQUIRED ONLY for legacy unit tests that exercise service/schema
logic without auth headers. Tests in test_auth.py explicitly re-enable
AUTH_REQUIRED=True and verify the real fail-closed enforcement path.
"""
import pytest
from app.core.auth import clear_auth_cache
from app.core.config import get_settings


@pytest.fixture(autouse=True)
def _default_test_auth_config(request, monkeypatch):
    clear_auth_cache()
    if request.module.__name__.endswith("test_auth"):
        yield
        clear_auth_cache()
        return

    monkeypatch.setenv("AUTH_REQUIRED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    clear_auth_cache()
