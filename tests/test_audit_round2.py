"""Regression tests for Round 2 findings R2-01–R2-28."""
import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Invitation, ScimToken, SSOConnection
from accounts.services import accept_invitation, scim_provision_user, sso_login
from accounts.sso import make_assertion
from billing.models import Plan
from heartbeats.models import Heartbeat
from jobs.models import JobRun
from jobs.tasks import enrich_url_asset
from oncall.models import EscalationPolicy, EscalationStep, OnCallMember, OnCallSchedule
from organizations.models import Membership, Organization, TenantContext, UsageLedger, Workspace
from organizations.services import _usage_today, ensure_can_create_url_asset, record_usage
from urls.services import get_or_create_url_asset


@pytest.fixture
def owner_pair(db):
    User = get_user_model()
    user = User.objects.create_user(username="r2@x.com", email="r2@x.com", password="pw")
    org_a = Organization.objects.create(name="RA", slug="ra")
    org_b = Organization.objects.create(name="RB", slug="rb")
    ws_a = Workspace.objects.create(organization=org_a, name="w", slug="w")
    ws_b = Workspace.objects.create(organization=org_b, name="w", slug="w")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.OWNER)
    return user, org_a, org_b, ws_a, ws_b


def test_oncall_member_patch_rejects_foreign_schedule(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    now = timezone.now()
    sched_a = OnCallSchedule.objects.create(organization=org_a, name="a", anchor=now)
    sched_b = OnCallSchedule.objects.create(organization=org_b, name="b", anchor=now)
    member = OnCallMember.objects.create(schedule=sched_a, user=user, order=1)
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.patch(
        f"/api/v1/oncall-members/{member.id}/",
        {"schedule": sched_b.id},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_a.id),
    )
    assert resp.status_code == 400


def test_scim_cannot_deprovision_owner(db):
    User = get_user_model()
    org = Organization.objects.create(name="SC2", slug="sc2")
    owner = User.objects.create_user(username="own@sc2.com", email="own@sc2.com", password="pw")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    with pytest.raises(ValueError, match="owner"):
        scim_provision_user(org, "own@sc2.com", active=False)


def test_sso_default_role_owner_downgraded(db):
    User = get_user_model()
    org = Organization.objects.create(name="SSO2", slug="sso2")
    conn = SSOConnection.objects.create(
        organization=org,
        email_domain="sso2.test",
        default_role="owner",
        mode=SSOConnection.Mode.SHARED_SECRET,
    )
    assertion = make_assertion(conn, "u@sso2.test")
    user, _, membership = sso_login("u@sso2.test", assertion=assertion)
    assert membership.role == "viewer"


def test_billing_change_plan_owner_only(db):
    User = get_user_model()
    owner = User.objects.create_user(username="bo@x.com", email="bo@x.com", password="pw")
    analyst = User.objects.create_user(username="ba@x.com", email="ba@x.com", password="pw")
    org = Organization.objects.create(name="Bill", slug="billr2")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org, user=analyst, role=Membership.Role.ANALYST)
    Plan.objects.get_or_create(code="free", defaults={"name": "Free", "price_cents": 0})
    client = APIClient()
    client.force_authenticate(user=analyst)
    resp = client.post("/api/v1/subscription/change_plan/", {"plan": "free"}, format="json")
    assert resp.status_code == 403


def test_canceled_job_not_resurrected(db, monkeypatch):
    User = get_user_model()
    user = User.objects.create_user(username="j@x.com", email="j@x.com", password="pw")
    org = Organization.objects.create(name="J", slug="jr2")
    ws = Workspace.objects.create(organization=org, name="w", slug="w")
    asset, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://example.com/j")
    job = JobRun.objects.create(
        organization=org, workspace=ws, job_type="url_enrichment",
        target_type="URLAsset", target_id=str(asset.id), status=JobRun.Status.CANCELED,
    )
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1

    monkeypatch.setattr("jobs.tasks.fetch_url_asset", boom)
    enrich_url_asset.run(job.id, asset.id)
    assert called["n"] == 0
    job.refresh_from_db()
    assert job.status == JobRun.Status.CANCELED


def test_heartbeat_rejects_foreign_workspace(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/heartbeats/",
        {"name": "h", "period_seconds": 60, "grace_seconds": 30, "workspace": ws_b.id},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_a.id),
    )
    assert resp.status_code == 400


def test_usage_today_sums_workspaces(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    # Two workspaces under org_a
    ws_a2 = Workspace.objects.create(organization=org_a, name="w2", slug="w2")
    record_usage(org_a, "fetches", 80, ws_a)
    record_usage(org_a, "fetches", 80, ws_a2)
    assert _usage_today(org_a, "fetches") == 160


def test_invite_accept_elevates_existing_member(db):
    User = get_user_model()
    owner = User.objects.create_user(username="io@x.com", email="io@x.com", password="pw")
    member = User.objects.create_user(username="im@x.com", email="im@x.com", password="pw")
    org = Organization.objects.create(name="Inv", slug="invr2")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=owner, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org, user=member, role=Membership.Role.VIEWER)
    inv = Invitation.issue(org, "im@x.com", role="admin", invited_by=owner)
    m = accept_invitation(inv.raw_token, member)
    assert m.role == "admin"


def test_multi_org_requires_header(owner_pair):
    from organizations.services import organization_for_user
    from django.core.exceptions import PermissionDenied

    user, org_a, org_b, ws_a, ws_b = owner_pair
    with pytest.raises(PermissionDenied):
        organization_for_user(user)
    assert organization_for_user(user, org_a.id).id == org_a.id


def test_ensure_quota_inside_atomic(db):
    User = get_user_model()
    user = User.objects.create_user(username="q@x.com", email="q@x.com", password="pw")
    org = Organization.objects.create(name="Q", slug="qr2")
    Workspace.objects.create(organization=org, name="w", slug="w")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    with transaction.atomic():
        ensure_can_create_url_asset(org)
