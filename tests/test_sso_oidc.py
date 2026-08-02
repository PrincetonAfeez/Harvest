"""Real OIDC ID-token verification, exercised against a locally-minted RSA keypair standing in for an IdP (Okta/Entra/Ke..."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from rest_framework.test import APIClient

from accounts.models import SSOConnection
from accounts.services import sso_login
from accounts.sso import SSOVerificationError, verify_assertion
from organizations.models import Membership, Organization, Workspace

ISSUER = "https://idp.acme-test.invalid"
CLIENT_ID = "harvest-client-id"


@pytest.fixture(scope="module")
def idp():
    """A stand-in IdP: an RSA keypair plus the JWKS it would publish."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = key.public_key().public_numbers()

    def b64(value: int) -> str:
        import base64
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    jwks = {"keys": [{"kty": "RSA", "kid": "test-key-1", "use": "sig", "alg": "RS256",
                      "n": b64(public_numbers.n), "e": b64(public_numbers.e)}]}
    return {"key": key, "jwks": jwks}


def _id_token(idp, email="user@acme.io", *, kid="test-key-1", iss=ISSUER, aud=CLIENT_ID,
              exp_delta=300, email_verified=True, alg="RS256", extra=None):
    now = int(time.time())
    claims = {"iss": iss, "aud": aud, "sub": "idp-subject-123", "email": email,
              "email_verified": email_verified, "iat": now, "exp": now + exp_delta}
    claims.update(extra or {})
    return jwt.encode(claims, idp["key"], algorithm=alg, headers={"kid": kid})


@pytest.fixture
def conn(db, idp):
    org = Organization.objects.create(name="Acme", slug="acme-oidc")
    Workspace.objects.create(organization=org, name="w", slug="w")
    return SSOConnection.objects.create(
        organization=org, email_domain="acme.io", default_role="analyst",
        mode=SSOConnection.Mode.OIDC_JWT, issuer=ISSUER, client_id=CLIENT_ID, jwks=idp["jwks"],
    )


# --------------------------- the happy path ---------------------------

def test_valid_id_token_provisions_membership(conn, idp):
    user, org, membership = sso_login("user@acme.io", assertion=_id_token(idp))
    assert org == conn.organization
    assert membership.role == "analyst"
    assert Membership.objects.filter(organization=org, user=user).exists()


def test_endpoint_accepts_valid_id_token(conn, idp):
    resp = APIClient().post("/api/v1/auth/sso/login/",
                            {"email": "user@acme.io", "assertion": _id_token(idp)}, format="json")
    assert resp.status_code == 200
    assert resp.data["role"] == "analyst"


# --------------------------- adversarial cases ---------------------------

def test_token_signed_by_a_different_key_is_rejected(conn):
    """An attacker with their own keypair cannot mint identities."""
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    forged = jwt.encode(
        {"iss": ISSUER, "aud": CLIENT_ID, "email": "user@acme.io", "email_verified": True,
         "iat": now, "exp": now + 300},
        attacker, algorithm="RS256", headers={"kid": "test-key-1"},  # claims the real kid
    )
    assert verify_assertion(conn, "user@acme.io", forged) is False


def test_alg_none_is_refused(conn):
    """Classic alg-confusion: an unsigned token must never be accepted."""
    now = int(time.time())
    unsigned = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "email": "user@acme.io",
                           "iat": now, "exp": now + 300}, key="", algorithm="none")
    assert verify_assertion(conn, "user@acme.io", unsigned) is False


def test_unknown_kid_is_rejected(conn, idp):
    assert verify_assertion(conn, "user@acme.io", _id_token(idp, kid="rotated-away")) is False


def test_expired_token_is_rejected(conn, idp):
    assert verify_assertion(conn, "user@acme.io", _id_token(idp, exp_delta=-3600)) is False


def test_wrong_issuer_is_rejected(conn, idp):
    assert verify_assertion(conn, "user@acme.io", _id_token(idp, iss="https://evil.invalid")) is False


def test_wrong_audience_is_rejected(conn, idp):
    """A token minted for another relying party must not work here."""
    assert verify_assertion(conn, "user@acme.io", _id_token(idp, aud="some-other-app")) is False


def test_email_mismatch_is_rejected(conn, idp):
    """A valid token for one identity cannot log in as another."""
    token = _id_token(idp, email="someone@acme.io")
    assert verify_assertion(conn, "admin@acme.io", token) is False


def test_unverified_email_is_rejected(conn, idp):
    assert verify_assertion(conn, "user@acme.io", _id_token(idp, email_verified=False)) is False


def test_unconfigured_connection_raises(db, idp):
    org = Organization.objects.create(name="Bare", slug="bare-oidc")
    bare = SSOConnection.objects.create(organization=org, email_domain="bare.io",
                                        mode=SSOConnection.Mode.OIDC_JWT)
    from accounts.sso import _verify_oidc_id_token
    with pytest.raises(SSOVerificationError, match="not fully configured"):
        _verify_oidc_id_token(bare, "user@bare.io", _id_token(idp, email="user@bare.io"))


def test_shared_secret_mode_still_works_for_dev(db):
    from accounts.sso import make_assertion
    org = Organization.objects.create(name="Dev", slug="dev-sso")
    conn = SSOConnection.objects.create(organization=org, email_domain="dev.io",
                                        mode=SSOConnection.Mode.SHARED_SECRET)
    assert verify_assertion(conn, "u@dev.io", make_assertion(conn, "u@dev.io")) is True
    assert verify_assertion(conn, "u@dev.io", "garbage") is False


def test_jwks_is_never_exposed_with_secrets(conn):
    """The connection's signing secret must not leak through any serializer."""
    from accounts.models import SSOConnection as M
    assert "signing_secret" in [f.name for f in M._meta.fields]
    # No API route serializes SSOConnection at all.
    from api.urls import router
    assert not any("sso" in r[0] for r in router.registry)
