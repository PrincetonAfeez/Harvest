"""Tests for customdomains."""

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import path

from customdomains.models import CustomDomain
from customdomains.services import domain_for_host, verify_domain
from customdomains.views import redirect_via_custom_domain
from organizations.models import Organization, TenantContext, Workspace
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset

# A throwaway URLconf so the test Client can route the custom-domain redirect.
# The real mount point is decided by the project (host-based route / middleware).
urlpatterns = [
    path("<str:short_code>/", redirect_via_custom_domain, name="customdomain-redirect"),
]

TEST_URLCONF = "customdomains.tests.test_customdomains"


def _make_tenant(slug: str):
    user = get_user_model().objects.create_user(username=f"user-{slug}", password="password")
    organization = Organization.objects.create(name=slug.title(), slug=slug)
    workspace = Workspace.objects.create(organization=organization, name="Main", slug="main")
    return user, organization, workspace


def _make_short_link(user, organization, workspace, url: str):
    ctx = TenantContext(organization, workspace, user)
    asset, _ = get_or_create_url_asset(ctx, url)
    return create_short_link(ctx, asset)


@pytest.mark.django_db
def test_verify_domain_marks_dns_verified_and_tls_issued():
    _user, organization, _workspace = _make_tenant("acme")
    cd = CustomDomain.objects.create(organization=organization, domain="go.acme.com")

    assert verify_domain(cd) is True

    cd.refresh_from_db()
    assert cd.dns_status == CustomDomain.DNSStatus.VERIFIED
    assert cd.tls_status == CustomDomain.TLSStatus.ISSUED
    assert cd.verified_at is not None


@pytest.mark.django_db
def test_verify_domain_failure_path():
    _user, organization, _workspace = _make_tenant("acme")
    cd = CustomDomain.objects.create(organization=organization, domain="go.acme.com")

    assert verify_domain(cd, simulate_present=False) is False

    cd.refresh_from_db()
    assert cd.dns_status == CustomDomain.DNSStatus.FAILED
    assert cd.tls_status == CustomDomain.TLSStatus.NONE


@pytest.mark.django_db
def test_domain_for_host_case_insensitive_and_strips_port():
    _user, organization, _workspace = _make_tenant("acme")
    cd = CustomDomain.objects.create(organization=organization, domain="go.acme.com")
    verify_domain(cd)

    assert domain_for_host("GO.Acme.COM") == cd
    assert domain_for_host("go.acme.com:8000") == cd
    # Unverified / unknown hosts do not match.
    assert domain_for_host("unknown.example.com") is None


@pytest.mark.django_db
def test_domain_for_host_ignores_inactive_or_unverified():
    _user, organization, _workspace = _make_tenant("acme")
    unverified = CustomDomain.objects.create(organization=organization, domain="pending.acme.com")
    assert domain_for_host("pending.acme.com") is None

    inactive = CustomDomain.objects.create(organization=organization, domain="off.acme.com")
    verify_domain(inactive)
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    assert domain_for_host("off.acme.com") is None
    assert unverified.dns_status == CustomDomain.DNSStatus.PENDING


@override_settings(ROOT_URLCONF=TEST_URLCONF, ALLOWED_HOSTS=["*"])
@pytest.mark.django_db
def test_redirect_via_custom_domain_serves_own_org_link():
    user, organization, workspace = _make_tenant("acme")
    cd = CustomDomain.objects.create(organization=organization, domain="go.acme.com")
    verify_domain(cd)
    link = _make_short_link(user, organization, workspace, "https://example.com/landing")

    client = Client()
    resp = client.get(f"/{link.short_code}/", HTTP_HOST="go.acme.com")

    assert resp.status_code == 302
    assert resp["Location"] == "https://example.com/landing"


@override_settings(ROOT_URLCONF=TEST_URLCONF, ALLOWED_HOSTS=["*"])
@pytest.mark.django_db
def test_redirect_via_custom_domain_rejects_other_org_link():
    # Custom domain belongs to org "acme".
    _user, organization, _workspace = _make_tenant("acme")
    cd = CustomDomain.objects.create(organization=organization, domain="go.acme.com")
    verify_domain(cd)

    # Short link belongs to a DIFFERENT org "globex".
    other_user, other_org, other_ws = _make_tenant("globex")
    other_link = _make_short_link(other_user, other_org, other_ws, "https://globex.example/secret")

    client = Client()
    resp = client.get(f"/{other_link.short_code}/", HTTP_HOST="go.acme.com")

    # Tenant-safe routing: acme's domain must not resolve globex's link.
    assert resp.status_code == 404


@override_settings(ROOT_URLCONF=TEST_URLCONF, ALLOWED_HOSTS=["*"])
@pytest.mark.django_db
def test_redirect_via_unknown_host_is_not_found():
    user, organization, workspace = _make_tenant("acme")
    link = _make_short_link(user, organization, workspace, "https://example.com/landing")

    client = Client()
    resp = client.get(f"/{link.short_code}/", HTTP_HOST="not-a-custom-domain.com")

    assert resp.status_code == 404


# ---------- expected_txt_record / reclaim / verify API ----------


@pytest.mark.django_db
def test_expected_txt_record_format():
    from customdomains.services import expected_txt_record

    _user, organization, _workspace = _make_tenant("txtco")
    cd = CustomDomain.objects.create(organization=organization, domain="go.txtco.com")
    assert expected_txt_record(cd) == f"harvest-verify={cd.verification_token}"


@pytest.mark.django_db
def test_expected_txt_record_on_serializer():
    from customdomains.api import CustomDomainSerializer

    _user, organization, _workspace = _make_tenant("serco")
    cd = CustomDomain.objects.create(organization=organization, domain="go.serco.com")
    data = CustomDomainSerializer(cd).data
    assert data["expected_txt_record"] == f"harvest-verify={cd.verification_token}"


@pytest.mark.django_db
def test_reclaim_stale_pending_deletes_old_unverified():
    from customdomains.models import PENDING_DOMAIN_TTL_DAYS
    from customdomains.services import reclaim_stale_pending
    from django.utils import timezone

    _user, organization, _workspace = _make_tenant("reclaim")
    cd = CustomDomain.objects.create(organization=organization, domain="stale.reclaim.com")
    CustomDomain.objects.filter(pk=cd.pk).update(
        created_at=timezone.now() - timezone.timedelta(days=PENDING_DOMAIN_TTL_DAYS + 1)
    )
    deleted = reclaim_stale_pending("stale.reclaim.com")
    assert deleted == 1
    assert not CustomDomain.objects.filter(domain="stale.reclaim.com").exists()


@pytest.mark.django_db
def test_reclaim_stale_pending_keeps_fresh_pending():
    from customdomains.services import reclaim_stale_pending

    _user, organization, _workspace = _make_tenant("fresh")
    CustomDomain.objects.create(organization=organization, domain="fresh.example.com")
    assert reclaim_stale_pending("fresh.example.com") == 0
    assert CustomDomain.objects.filter(domain="fresh.example.com").exists()


@pytest.mark.django_db
def test_reclaim_stale_pending_keeps_verified():
    from customdomains.models import PENDING_DOMAIN_TTL_DAYS
    from customdomains.services import reclaim_stale_pending, verify_domain
    from django.utils import timezone

    _user, organization, _workspace = _make_tenant("keepv")
    cd = CustomDomain.objects.create(organization=organization, domain="old-verified.example.com")
    verify_domain(cd)
    CustomDomain.objects.filter(pk=cd.pk).update(
        created_at=timezone.now() - timezone.timedelta(days=PENDING_DOMAIN_TTL_DAYS + 30)
    )
    assert reclaim_stale_pending("old-verified.example.com") == 0
    assert CustomDomain.objects.filter(domain="old-verified.example.com").exists()


@pytest.mark.django_db
def test_reclaim_is_case_insensitive():
    from customdomains.models import PENDING_DOMAIN_TTL_DAYS
    from customdomains.services import reclaim_stale_pending
    from django.utils import timezone

    _user, organization, _workspace = _make_tenant("case")
    cd = CustomDomain.objects.create(organization=organization, domain="case.example.com")
    CustomDomain.objects.filter(pk=cd.pk).update(
        created_at=timezone.now() - timezone.timedelta(days=PENDING_DOMAIN_TTL_DAYS + 2)
    )
    assert reclaim_stale_pending("CASE.EXAMPLE.COM") == 1


@pytest.mark.django_db
@override_settings(HARVEST_SIMULATE_DNS=True, IS_PRODUCTION=False)
def test_verify_api_action_success():
    from django.contrib.auth import get_user_model
    from organizations.models import Membership
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user(username="domowner", password="pw")
    organization = Organization.objects.create(name="Dom", slug="dom-api")
    Workspace.objects.create(organization=organization, name="Main", slug="main")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)
    cd = CustomDomain.objects.create(organization=organization, domain="api.dom.com")

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(f"/api/v1/custom-domains/{cd.id}/verify/")
    assert resp.status_code == 200, resp.data
    assert resp.data["dns_status"] == CustomDomain.DNSStatus.VERIFIED
    assert resp.data["tls_status"] == CustomDomain.TLSStatus.ISSUED
    assert "expected_txt_record" in resp.data


@pytest.mark.django_db
@override_settings(HARVEST_SIMULATE_DNS=False, IS_PRODUCTION=False)
def test_verify_api_action_dns_failure(monkeypatch):
    from django.contrib.auth import get_user_model
    from organizations.models import Membership
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user(username="domfail", password="pw")
    organization = Organization.objects.create(name="DomFail", slug="dom-fail")
    Workspace.objects.create(organization=organization, name="Main", slug="main")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)
    cd = CustomDomain.objects.create(organization=organization, domain="fail.dom.com")

    monkeypatch.setattr("customdomains.services._lookup_txt_records", lambda domain: [])

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(f"/api/v1/custom-domains/{cd.id}/verify/")
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "dns_verification_failed"
    cd.refresh_from_db()
    assert cd.dns_status == CustomDomain.DNSStatus.FAILED


@pytest.mark.django_db
@override_settings(HARVEST_SIMULATE_DNS=True, IS_PRODUCTION=False)
def test_custom_domain_create_includes_expected_txt():
    from django.contrib.auth import get_user_model
    from organizations.models import Membership
    from rest_framework.test import APIClient

    user = get_user_model().objects.create_user(username="domcreate", password="pw")
    organization = Organization.objects.create(name="DomCreate", slug="dom-create")
    Workspace.objects.create(organization=organization, name="Main", slug="main")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post("/api/v1/custom-domains/", {"domain": "new.domcreate.com"}, format="json")
    assert resp.status_code == 201, resp.data
    assert resp.data["expected_txt_record"].startswith("harvest-verify=")
    assert resp.data["dns_status"] == CustomDomain.DNSStatus.PENDING


@pytest.mark.django_db
def test_assert_domain_claimable_blocks_other_org_verified():
    from customdomains.services import assert_domain_claimable, verify_domain
    from django.db import transaction

    _u1, org_a, _w1 = _make_tenant("claim-a")
    _u2, org_b, _w2 = _make_tenant("claim-b")
    cd = CustomDomain.objects.create(organization=org_a, domain="taken.example.com")
    verify_domain(cd)
    with transaction.atomic():
        with pytest.raises(ValueError, match="already verified"):
            assert_domain_claimable(org_b, "taken.example.com")
