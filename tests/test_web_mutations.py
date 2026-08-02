"""Web UI mutations, org session helpers, open-redirect rejection."""

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory
from django.urls import reverse

from organizations.models import TenantContext
from urls.models import URLAsset
from urls.services import get_or_create_url_asset
from web.org import (
    SESSION_ORG_KEY,
    organizations_for_user,
    resolve_web_organization,
    set_web_organization,
)


def _login(user):
    client = Client()
    client.force_login(user)
    return client


def _session_request(user, org_id=None):
    request = RequestFactory().get("/")
    request.user = user
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    if org_id is not None:
        request.session[SESSION_ORG_KEY] = org_id
    return request


# ---------------------------------------------------------------------------
# Page renders
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "web-dashboard",
        "web-job-panel",
        "web-monitors",
        "web-shortlinks",
        "web-watchers",
        "web-alerts",
        "web-usage",
        "web-incidents",
    ],
)
def test_web_list_pages_200(tenant, name):
    user, org, ws = tenant
    client = _login(user)
    assert client.get(reverse(name)).status_code == 200


def test_dashboard_200(tenant):
    user, *_ = tenant
    assert _login(user).get(reverse("web-dashboard")).status_code == 200


def test_submit_url_creates_asset(tenant):
    user, org, ws = tenant
    client = _login(user)
    resp = client.post(reverse("web-submit-url"), {"url": "https://submitted.example/path"})
    assert resp.status_code == 302
    assert URLAsset.objects.filter(organization=org, original_url__contains="submitted.example").exists()


def test_asset_detail_200(tenant):
    user, org, ws = tenant
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://detail.example/")
    client = _login(user)
    resp = client.get(reverse("web-asset-detail", args=[asset.public_id]))
    assert resp.status_code == 200


def test_job_panel_200(tenant):
    user, *_ = tenant
    assert _login(user).get(reverse("web-job-panel")).status_code == 200


# ---------------------------------------------------------------------------
# switch_organization
# ---------------------------------------------------------------------------


def test_switch_organization(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client = _login(user)
    resp = client.post(
        reverse("web-switch-org"),
        {"organization_id": org_b.id, "next": reverse("web-dashboard")},
    )
    assert resp.status_code == 302
    assert client.session[SESSION_ORG_KEY] == org_b.id


def test_switch_organization_rejects_protocol_relative_next(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client = _login(user)
    resp = client.post(
        reverse("web-switch-org"),
        {"organization_id": org_b.id, "next": "//evil.example/phish"},
    )
    assert resp.status_code == 302
    assert resp.url == reverse("web-dashboard")
    assert "//evil" not in (resp.url or "")


@pytest.mark.parametrize(
    "next_url",
    [
        "https://evil.example/",
        "//evil.example",
        "http://evil.example/x",
        "///evil.example",
    ],
)
def test_switch_rejects_offsite_next(owner_pair, next_url):
    user, org_a, org_b, *_ = owner_pair
    client = _login(user)
    resp = client.post(
        reverse("web-switch-org"),
        {"organization_id": org_a.id, "next": next_url},
    )
    assert resp.status_code == 302
    assert resp["Location"] == reverse("web-dashboard")


def test_switch_invalid_org_id(tenant):
    user, *_ = tenant
    client = _login(user)
    resp = client.post(reverse("web-switch-org"), {"organization_id": "nope"})
    assert resp.status_code == 400


def test_switch_no_access_org(tenant, owner):
    user, org, ws = tenant
    other_user, other_org, _ = owner
    client = _login(user)
    resp = client.post(reverse("web-switch-org"), {"organization_id": other_org.id})
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# org helpers
# ---------------------------------------------------------------------------


def test_organizations_for_user(owner_pair):
    user, org_a, org_b, *_ = owner_pair
    orgs = organizations_for_user(user)
    ids = {o.id for o in orgs}
    assert org_a.id in ids
    assert org_b.id in ids


def test_organizations_for_user_excludes_suspended(owner_pair):
    user, org_a, org_b, *_ = owner_pair
    org_b.is_suspended = True
    org_b.save(update_fields=["is_suspended"])
    ids = {o.id for o in organizations_for_user(user)}
    assert org_a.id in ids
    assert org_b.id not in ids


def test_set_and_resolve_web_organization(owner_pair):
    user, org_a, org_b, *_ = owner_pair
    request = _session_request(user)
    set_org = set_web_organization(request, org_b.id)
    assert set_org.id == org_b.id
    assert request.session[SESSION_ORG_KEY] == org_b.id
    assert resolve_web_organization(request).id == org_b.id


def test_resolve_web_organization_defaults_to_first(tenant):
    user, org, ws = tenant
    request = _session_request(user)
    resolved = resolve_web_organization(request)
    assert resolved.id == org.id
    assert request.session[SESSION_ORG_KEY] == org.id


def test_resolve_web_organization_clears_stale_session(owner_pair):
    user, org_a, org_b, *_ = owner_pair
    request = _session_request(user, org_id=999999)
    resolved = resolve_web_organization(request)
    assert resolved.id in {org_a.id, org_b.id}


def test_set_web_organization_denied_for_foreign(tenant, owner):
    user, org, ws = tenant
    _, other_org, _ = owner
    request = _session_request(user)
    with pytest.raises(PermissionDenied):
        set_web_organization(request, other_org.id)


# ---------------------------------------------------------------------------
# viewer cannot mutate
# ---------------------------------------------------------------------------


def test_viewer_cannot_submit_url(viewer):
    user, org, ws = viewer
    client = _login(user)
    resp = client.post(reverse("web-submit-url"), {"url": "https://viewer-blocked.example/"})
    assert resp.status_code in (403, 302)
    if resp.status_code == 403:
        assert not URLAsset.objects.filter(organization=org, original_url__contains="viewer-blocked").exists()
    else:
        # Some Django configs raise PermissionDenied as 403; if redirected, still no asset.
        assert not URLAsset.objects.filter(organization=org, original_url__contains="viewer-blocked").exists()


def test_viewer_submit_url_raises_permission_denied(viewer):
    """Direct view call surfaces PermissionDenied for viewers."""
    from web.views import submit_url

    user, org, ws = viewer
    request = RequestFactory().post("/urls/submit/", {"url": "https://x.example/"})
    request.user = user
    SessionMiddleware(lambda r: None).process_request(request)
    request.session[SESSION_ORG_KEY] = org.id
    request.session.save()
    with pytest.raises(PermissionDenied):
        submit_url(request)
