"""Tests for urls."""

from django.core.exceptions import ValidationError

from organizations.models import TenantContext
from urls.normalization import normalize_url
from urls.services import get_or_create_url_asset


def test_normalize_url_removes_fragment_sorts_query_and_default_port():
    normalized = normalize_url("HTTPS://Example.COM:443/a/../b/?z=2&a=1#frag")

    assert normalized.normalized_url == "https://example.com/b/?a=1&z=2"
    assert normalized.hostname == "example.com"
    assert normalized.registered_domain == "example.com"
    assert normalized.port is None


def test_normalize_url_rejects_unsupported_scheme():
    try:
        normalize_url("file:///etc/passwd")
    except ValidationError as exc:
        assert "scheme" in str(exc).lower()
    else:
        raise AssertionError("Expected unsupported scheme to be rejected.")


def test_url_asset_creation_is_idempotent_per_workspace(tenant):
    user, organization, workspace = tenant
    ctx = TenantContext(organization, workspace, user)

    first, created = get_or_create_url_asset(ctx, "https://example.com/a?b=1")
    second, created_again = get_or_create_url_asset(ctx, "https://EXAMPLE.com/a?b=1#fragment")

    assert created is True
    assert created_again is False
    assert first.id == second.id
