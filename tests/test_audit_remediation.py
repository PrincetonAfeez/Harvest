"""Regression tests for audit findings F01–F30 (authz, tenancy, invites, SCIM)."""
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from accounts.models import Invitation, ScimToken, SSOConnection
from monitoring.models import HealthMonitor
from organizations.models import Membership, Organization, OrganizationAPIKey, TenantContext, Workspace
from statuspages.models import StatusPage
from urls.models import Collection
from urls.services import get_or_create_url_asset


@pytest.fixture
def two_orgs(db):
    User = get_user_model()
    user = User.objects.create_user(username="multi@x.com", email="multi@x.com", password="pw")
    org_a = Organization.objects.create(name="A", slug="orga")
    org_b = Organization.objects.create(name="B", slug="orgb")
    ws_a = Workspace.objects.create(organization=org_a, name="wa", slug="wa")
    ws_b = Workspace.objects.create(organization=org_b, name="wb", slug="wb")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.VIEWER)
    return user, org_a, org_b, ws_a, ws_b


def test_viewer_org_cannot_mutate_via_x_org_header(two_orgs):
    user, org_a, org_b, ws_a, ws_b = two_orgs
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/url-assets/",
        {"original_url": "https://example.com/from-b"},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_b.id),
    )
    assert resp.status_code == 403


def test_invitation_token_hidden_on_list_and_email_bound(db):
    User = get_user_model()
    owner = User.objects.create_user(username="own@x.com", email="own@x.com", password="pw")
    org = Organization.objects.create(name="I", slug="inv")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    client = APIClient()
    client.force_authenticate(user=owner)
    created = client.post("/api/v1/invitations/", {"email": "target@x.com", "role": "analyst"}, format="json")
    assert created.status_code == 201
    raw = created.data["token"]
    assert raw
    listed = client.get("/api/v1/invitations/")
    rows = listed.data["results"] if isinstance(listed.data, dict) and "results" in listed.data else listed.data
    assert rows[0]["token"] is None

    wrong = User.objects.create_user(username="wrong@x.com", email="wrong@x.com", password="pw")
    c2 = APIClient()
    c2.force_authenticate(user=wrong)
    assert c2.post("/api/v1/invitations/accept/", {"token": raw}, format="json").status_code == 400

    right = User.objects.create_user(username="target@x.com", email="target@x.com", password="pw")
    c3 = APIClient()
    c3.force_authenticate(user=right)
    assert c3.post("/api/v1/invitations/accept/", {"token": raw}, format="json").status_code == 200


def test_cannot_invite_owner_role(db):
    User = get_user_model()
    owner = User.objects.create_user(username="o2@x.com", email="o2@x.com", password="pw")
    org = Organization.objects.create(name="O2", slug="o2x")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    client = APIClient()
    client.force_authenticate(user=owner)
    resp = client.post("/api/v1/invitations/", {"email": "x@y.com", "role": "owner"}, format="json")
    assert resp.status_code == 400


def test_api_key_cannot_delete_organization(db):
    User = get_user_model()
    owner = User.objects.create_user(username="del@x.com", email="del@x.com", password="pw")
    org = Organization.objects.create(name="Del", slug="delorg")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    _key, raw = OrganizationAPIKey.issue(org, "k")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    resp = client.post("/api/v1/organization/delete_organization/", {"confirm": org.slug}, format="json")
    assert resp.status_code == 403
    assert Organization.objects.filter(id=org.id).exists()


def test_status_page_component_rejects_foreign_monitor(db):
    User = get_user_model()
    user = User.objects.create_user(username="sp@x.com", email="sp@x.com", password="pw")
    org_a = Organization.objects.create(name="SPA", slug="spa")
    org_b = Organization.objects.create(name="SPB", slug="spb")
    ws_a = Workspace.objects.create(organization=org_a, name="w", slug="w")
    ws_b = Workspace.objects.create(organization=org_b, name="w", slug="w")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    asset_a, _ = get_or_create_url_asset(TenantContext(org_a, ws_a, user), "https://a.example/")
    asset_b, _ = get_or_create_url_asset(TenantContext(org_b, ws_b, user), "https://b.example/")
    mon_b = HealthMonitor.objects.create(
        organization=org_b, workspace=ws_b, url_asset=asset_b, name="b",
        next_check_at="2020-01-01T00:00:00Z",
    )
    page = StatusPage.objects.create(organization=org_a, name="p", slug="p")
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/status-page-components/",
        {"status_page": page.id, "name": "leak", "monitor": mon_b.id},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_a.id),
    )
    assert resp.status_code in (400, 403)


def test_collection_rejects_foreign_asset(db):
    User = get_user_model()
    user = User.objects.create_user(username="col@x.com", email="col@x.com", password="pw")
    org_a = Organization.objects.create(name="CA", slug="ca")
    org_b = Organization.objects.create(name="CB", slug="cb")
    ws_a = Workspace.objects.create(organization=org_a, name="w", slug="w")
    ws_b = Workspace.objects.create(organization=org_b, name="w", slug="w")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.OWNER)
    asset_b, _ = get_or_create_url_asset(TenantContext(org_b, ws_b, user), "https://b.example/col")
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/collections/",
        {"name": "c", "assets": [asset_b.id]},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_a.id),
    )
    assert resp.status_code == 400


def test_scim_rejects_owner_role_and_suspended_org(db):
    org = Organization.objects.create(name="SC", slug="sc")
    _tok, raw = ScimToken.issue(org, name="t")
    client = APIClient()
    resp = client.post(
        "/api/v1/scim/v2/Users/",
        {"userName": "u@sc.com", "role": "owner"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp.status_code == 400
    org.is_suspended = True
    org.save(update_fields=["is_suspended"])
    resp2 = client.post(
        "/api/v1/scim/v2/Users/",
        {"userName": "u2@sc.com", "role": "viewer"},
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp2.status_code == 401


def test_custom_domain_verify_simulation_marks_verified(db, settings):
    from customdomains.models import CustomDomain
    from customdomains.services import verify_domain

    settings.IS_PRODUCTION = False
    settings.HARVEST_SIMULATE_DNS = True
    org = Organization.objects.create(name="CD", slug="cd")
    cd = CustomDomain.objects.create(organization=org, domain="example-verify.test")
    assert verify_domain(cd, simulate_present=True) is True
    cd.refresh_from_db()
    assert cd.dns_status == CustomDomain.DNSStatus.VERIFIED


def test_link_variant_rejects_javascript_url(db):
    User = get_user_model()
    user = User.objects.create_user(username="lv@x.com", email="lv@x.com", password="pw")
    org = Organization.objects.create(name="LV", slug="lv")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/")
    from shortlinks.services import create_short_link

    link = create_short_link(TenantContext(org, ws, user), asset)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/link-variants/",
        {"short_link": link.id, "destination_url": "javascript:alert(1)", "weight": 1},
        format="json",
    )
    assert resp.status_code == 400
