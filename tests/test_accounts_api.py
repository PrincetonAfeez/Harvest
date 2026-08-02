"""Accounts API: signup validation, email verify/resend, onboarding, invitations."""
import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import EmailVerification, Invitation
from organizations.models import Membership, Organization
from urls.services import get_or_create_url_asset
from organizations.models import TenantContext


@pytest.fixture
def anon():
    return APIClient()


# ---------- SignupView ----------


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_rejects_missing_email(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {"password": "supersecret99", "organization": "Acme", "accept_terms": True},
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_email"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_rejects_email_without_at(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "not-an-email",
            "password": "supersecret99",
            "organization": "Acme",
            "accept_terms": True,
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_email"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_rejects_empty_email(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {"email": "   ", "password": "supersecret99", "organization": "Acme", "accept_terms": True},
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_email"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_rejects_weak_password(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "weak@example.com",
            "password": "123",
            "organization": "WeakCo",
            "accept_terms": True,
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "weak_password"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_rejects_common_password(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "common@example.com",
            "password": "password",
            "organization": "CommonCo",
            "accept_terms": True,
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "weak_password"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_requires_accept_terms(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "terms@example.com",
            "password": "supersecret99",
            "organization": "TermsCo",
            "accept_terms": False,
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "terms_not_accepted"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_requires_accept_terms_absent(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "noterms@example.com",
            "password": "supersecret99",
            "organization": "NoTerms",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "terms_not_accepted"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_success_returns_201(anon):
    resp = anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "ok@example.com",
            "password": "supersecret99",
            "organization": "OkCo",
            "accept_terms": True,
            "name": "Ok User",
        },
        format="json",
    )
    assert resp.status_code == 201, resp.data
    assert resp.data["email_verification_sent"] is True
    assert "organization" in resp.data
    assert Organization.objects.filter(slug=resp.data["organization"]["slug"]).exists()
    assert EmailVerification.objects.filter(user__username="ok@example.com").exists()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_signup_duplicate_email_conflict(anon):
    payload = {
        "email": "dup@example.com",
        "password": "supersecret99",
        "organization": "Dup1",
        "accept_terms": True,
    }
    assert anon.post("/api/v1/auth/signup/", payload, format="json").status_code == 201
    resp = anon.post(
        "/api/v1/auth/signup/",
        {**payload, "organization": "Dup2"},
        format="json",
    )
    assert resp.status_code == 409
    assert resp.data["error"]["code"] == "signup_failed"


# ---------- VerifyEmailView ----------


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_verify_email_invalid_token(anon):
    resp = anon.post("/api/v1/auth/verify-email/", {"token": "nope"}, format="json")
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_token"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_verify_email_empty_token(anon):
    resp = anon.post("/api/v1/auth/verify-email/", {}, format="json")
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_token"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_verify_email_success(anon):
    anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "verifyme@example.com",
            "password": "supersecret99",
            "organization": "VerifyCo",
            "accept_terms": True,
        },
        format="json",
    )
    token = EmailVerification.objects.get(user__username="verifyme@example.com").token
    resp = anon.post("/api/v1/auth/verify-email/", {"token": token}, format="json")
    assert resp.status_code == 200
    assert resp.data["verified"] is True
    ev = EmailVerification.objects.get(token=token)
    assert ev.verified_at is not None


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_verify_email_expired_token(anon):
    user = get_user_model().objects.create_user(username="exp@ex.com", email="exp@ex.com", password="pw")
    ev = EmailVerification.issue(user)
    EmailVerification.objects.filter(pk=ev.pk).update(expires_at=timezone.now() - timezone.timedelta(hours=1))
    resp = anon.post("/api/v1/auth/verify-email/", {"token": ev.token}, format="json")
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "invalid_token"


# ---------- ResendVerificationView ----------


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_resend_verification_always_202_unknown_email(anon):
    resp = anon.post(
        "/api/v1/auth/resend-verification/",
        {"email": "nobody@example.com"},
        format="json",
    )
    assert resp.status_code == 202
    assert resp.data["sent"] is True


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_resend_verification_for_unverified_user(anon):
    anon.post(
        "/api/v1/auth/signup/",
        {
            "email": "resend@example.com",
            "password": "supersecret99",
            "organization": "ResendCo",
            "accept_terms": True,
        },
        format="json",
    )
    before = EmailVerification.objects.filter(user__username="resend@example.com").count()
    resp = anon.post(
        "/api/v1/auth/resend-verification/",
        {"email": "resend@example.com"},
        format="json",
    )
    assert resp.status_code == 202
    assert EmailVerification.objects.filter(user__username="resend@example.com").count() >= before


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@pytest.mark.django_db
def test_resend_verification_empty_email_still_202(anon):
    resp = anon.post("/api/v1/auth/resend-verification/", {}, format="json")
    assert resp.status_code == 202


# ---------- OnboardingView ----------


@pytest.mark.django_db
def test_onboarding_requires_auth(anon):
    assert anon.get("/api/v1/auth/onboarding/").status_code in (401, 403)


@pytest.mark.django_db
def test_onboarding_status_fields(api_client):
    client, user, org, ws = api_client
    resp = client.get("/api/v1/auth/onboarding/")
    assert resp.status_code == 200
    for key in ("verified_email", "added_url", "created_monitor", "invited_teammate", "complete", "progress"):
        assert key in resp.data
    assert resp.data["added_url"] is False


@pytest.mark.django_db
def test_onboarding_marks_added_url(api_client):
    client, user, org, ws = api_client
    get_or_create_url_asset(TenantContext(org, ws, user), "https://onboard.example/")
    resp = client.get("/api/v1/auth/onboarding/")
    assert resp.status_code == 200
    assert resp.data["added_url"] is True
    assert resp.data["progress"] >= 1


# ---------- Invitation accept ----------


@pytest.mark.django_db
def test_invitation_accept_success(api_client):
    client, user, org, ws = api_client
    create = client.post(
        "/api/v1/invitations/",
        {"email": "invitee@example.com", "role": "viewer"},
        format="json",
    )
    assert create.status_code == 201, create.data
    token = create.data["token"]

    invitee = get_user_model().objects.create_user(
        username="invitee@example.com", email="invitee@example.com", password="pw"
    )
    other = APIClient()
    other.force_authenticate(user=invitee)
    resp = other.post("/api/v1/invitations/accept/", {"token": token}, format="json")
    assert resp.status_code == 200, resp.data
    assert resp.data["role"] == "viewer"
    assert Membership.objects.filter(user=invitee, organization=org, role="viewer").exists()


@pytest.mark.django_db
def test_invitation_accept_requires_login(anon, api_client):
    client, user, org, ws = api_client
    inv = Invitation.issue(org, "anon@example.com", role="viewer", invited_by=user)
    resp = anon.post("/api/v1/invitations/accept/", {"token": inv.raw_token}, format="json")
    assert resp.status_code == 401


@pytest.mark.django_db
def test_invitation_accept_wrong_email(api_client):
    client, user, org, ws = api_client
    inv = Invitation.issue(org, "right@example.com", role="analyst", invited_by=user)
    wrong = get_user_model().objects.create_user(
        username="wrong@example.com", email="wrong@example.com", password="pw"
    )
    other = APIClient()
    other.force_authenticate(user=wrong)
    resp = other.post("/api/v1/invitations/accept/", {"token": inv.raw_token}, format="json")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_invitation_accept_invalid_token(api_client):
    client, user, org, ws = api_client
    resp = client.post("/api/v1/invitations/accept/", {"token": "bogus-token"}, format="json")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_invitation_accept_missing_token(api_client):
    client, user, org, ws = api_client
    resp = client.post("/api/v1/invitations/accept/", {}, format="json")
    assert resp.status_code == 400
