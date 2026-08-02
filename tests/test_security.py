"""Adversarial security tests: tenant isolation, auth, SSRF, secrets, CSRF."""
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from rest_framework.test import APIClient

from monitoring.models import HealthMonitor
from organizations.models import (
    Membership,
    Organization,
    OrganizationAPIKey,
    TenantContext,
    Workspace,
)
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


def _org(slug, role=Membership.Role.OWNER):
    user = get_user_model().objects.create_user(username=f"u_{slug}", password="pw")
    org = Organization.objects.create(name=slug, slug=slug)
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=role)
    return user, org, ws


@pytest.fixture
def two(db):
    a = _org("aorg")
    b = _org("borg")
    return a, b


# ---------------- tenant isolation ----------------

def test_session_user_cannot_read_other_org_asset(two):
    (ua, oa, wa), (ub, ob, wb) = two
    asset_b, _ = get_or_create_url_asset(TenantContext(ob, wb, ub), "https://b.com/")
    api = APIClient(); api.force_authenticate(user=ua)
    # Not in A's list
    assert api.get("/api/v1/url-assets/").data["results"] == []
    # Direct object access denied
    assert api.get(f"/api/v1/url-assets/{asset_b.id}/").status_code == 404


def test_api_key_isolated_to_its_org(two):
    (ua, oa, wa), (ub, ob, wb) = two
    asset_b, _ = get_or_create_url_asset(TenantContext(ob, wb, ub), "https://b.com/")
    _, raw = OrganizationAPIKey.issue(oa, "k")
    api = APIClient(); api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert api.get("/api/v1/url-assets/").data["results"] == []
    assert api.get(f"/api/v1/url-assets/{asset_b.id}/").status_code == 404


def test_cross_tenant_mutation_blocked_for_all_resources(two):
    (ua, oa, wa), (ub, ob, wb) = two
    asset_b, _ = get_or_create_url_asset(TenantContext(ob, wb, ub), "https://b.com/")
    mon_b = HealthMonitor.objects.create(organization=ob, workspace=wb, url_asset=asset_b, name="m",
                                         next_check_at="2020-01-01T00:00:00Z")
    api = APIClient(); api.force_authenticate(user=ua)
    # A cannot create a monitor on B's asset (asset not found in A's scope)
    assert api.post("/api/v1/monitors/", {"url_asset": asset_b.id, "name": "x"}, format="json").status_code == 400
    # A cannot see B's monitor
    assert api.get(f"/api/v1/monitors/{mon_b.id}/").status_code == 404


def test_suspended_org_api_key_rejected(two):
    (ua, oa, wa), _ = two
    _, raw = OrganizationAPIKey.issue(oa, "k")
    oa.is_suspended = True
    oa.save(update_fields=["is_suspended"])
    api = APIClient(); api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert api.get("/api/v1/url-assets/").status_code == 401


# ---------------- roles ----------------

@pytest.mark.parametrize("role", [Membership.Role.VIEWER, Membership.Role.AUDITOR])
def test_read_only_roles_cannot_mutate(db, role):
    user, org, ws = _org("ro", role=role)
    api = APIClient(); api.force_authenticate(user=user)
    assert api.post("/api/v1/url-assets/", {"original_url": "https://x.com/"}, format="json").status_code == 403


# ---------------- API key hashing ----------------

def test_api_keys_hashed_at_rest(db):
    user, org, ws = _org("hash")
    instance, raw = OrganizationAPIKey.issue(org, "k")
    assert raw.startswith("hvst_")
    assert instance.key_hash == OrganizationAPIKey.hash_key(raw)
    assert instance.key_hash != raw
    # Raw key is never stored anywhere on the row.
    assert raw not in str(instance.__dict__)


# ---------------- SSRF / scheme safety ----------------

@pytest.mark.parametrize("bad", ["file:///etc/passwd", "gopher://x/", "javascript:alert(1)", "data:text/html,x"])
def test_unsupported_schemes_rejected_at_normalization(bad):
    from django.core.exceptions import ValidationError

    from urls.normalization import normalize_url
    with pytest.raises(ValidationError):
        normalize_url(bad)


def test_fetcher_rejects_unsupported_scheme_directly():
    from fetching.fetcher import Fetcher, FetchPolicyError
    with pytest.raises(FetchPolicyError):
        Fetcher().fetch("file:///etc/passwd")


# ---------------- shortener open-redirect guard ----------------

def test_shortener_flags_self_referential_destination(db, settings):
    user, org, ws = _org("short")
    host = "harvest.test"
    settings.HARVEST_PUBLIC_BASE_URL = f"https://{host}"
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), f"https://{host}/loop")
    link = create_short_link(TenantContext(org, ws, user), asset)
    assert link.require_interstitial is True


# ---------------- idempotency isolation ----------------

def test_idempotency_isolated_across_orgs(db, rf):
    from api import idempotency
    req = rf.post("/api/v1/url-assets/")
    idempotency.store(1, "shared", 201, {"who": "org1"}, req)
    assert idempotency.get_cached(2, "shared", req) is None
    assert idempotency.get_cached(1, "shared", req)["data"] == {"who": "org1"}


# ---------------- CSRF ----------------

def test_web_mutation_requires_csrf(db):
    user, org, ws = _org("csrf")
    c = Client(enforce_csrf_checks=True)
    c.force_login(user)
    resp = c.post("/urls/submit/", {"url": "https://x.com/"})
    assert resp.status_code == 403  # missing CSRF token


# ---------------- secret exposure ----------------

def test_api_does_not_expose_api_keys(db):
    # There is no route that lists raw keys or key hashes.
    from api.urls import router
    registered = {r[0] for r in router.registry}
    assert "api-keys" not in registered and "keys" not in registered


# ---------------- login brute-force protection ----------------

def test_login_locks_out_after_repeated_failures(db):
    from django.core.cache import cache

    from accounts.throttling import MAX_ATTEMPTS
    cache.clear()
    _org("brute")
    c = Client()
    for _ in range(MAX_ATTEMPTS):
        resp = c.post("/accounts/login/", {"username": "u_brute", "password": "wrong"})
        assert resp.status_code != 429  # still allowed to try
    # Next attempt is locked out, even with the CORRECT password.
    resp = c.post("/accounts/login/", {"username": "u_brute", "password": "pw"})
    assert resp.status_code == 429
    cache.clear()


def test_successful_login_clears_throttle(db):
    from django.core.cache import cache
    cache.clear()
    _org("clean")
    c = Client()
    c.post("/accounts/login/", {"username": "u_clean", "password": "wrong"})
    resp = c.post("/accounts/login/", {"username": "u_clean", "password": "pw"})
    assert resp.status_code == 302  # logged in
    cache.clear()


# ---------------- payment gateway production guard ----------------

def test_simulated_gateway_refuses_production(db, settings):
    from billing.gateway import SimulatedGateway
    settings.IS_PRODUCTION = True
    with pytest.raises(RuntimeError, match="must not run in production"):
        SimulatedGateway()
