"""SSO assertion verification."""

import hashlib
import hmac
import time

MAX_ASSERTION_AGE_SECONDS = 300
LEEWAY_SECONDS = 60


class SSOVerificationError(ValueError):
    pass


# --------------------------- shared-secret (dev) ---------------------------

def make_assertion(connection, email: str, issued_at: int | None = None) -> str:
    """Mint a SHARED_SECRET assertion. Dev/test helper — not used in OIDC mode."""
    issued_at = int(issued_at if issued_at is not None else time.time())
    return f"{issued_at}.{_digest(connection.signing_secret, email, issued_at)}"


def _digest(secret: str, email: str, issued_at: int) -> str:
    msg = f"{email.strip().lower()}:{issued_at}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _verify_shared_secret(connection, email: str, assertion: str, now: int | None = None) -> bool:
    if not assertion or "." not in assertion:
        return False
    raw_ts, _, provided = assertion.partition(".")
    try:
        issued_at = int(raw_ts)
    except ValueError:
        return False
    now = int(now if now is not None else time.time())
    if abs(now - issued_at) > MAX_ASSERTION_AGE_SECONDS:
        return False  # stale / replayed
    return hmac.compare_digest(_digest(connection.signing_secret, email, issued_at), provided)


# ------------------------------- OIDC (real) -------------------------------

def _verify_oidc_id_token(connection, email: str, token: str) -> bool:
    """Verify an OIDC ID token against the connection's IdP.

    Signature (RS256) is checked against the IdP's JWKS; `iss`/`aud`/`exp` are
    enforced by the library; the email claim must match the login and be verified
    by the IdP where it says so.

    JWKS source (first match wins):
    1. ``config["jwks_uri"]`` — live fetch via PyJWKClient (Okta/Entra/Keycloak)
    2. ``connection.jwks`` — cached JWKS document (tests / offline)
    """
    import jwt
    from jwt import PyJWKClient
    from jwt.algorithms import RSAAlgorithm

    if not connection.issuer or not connection.client_id:
        raise SSOVerificationError("SSO connection is not fully configured (issuer/client_id).")

    try:
        header = jwt.get_unverified_header(token)
    except Exception as exc:
        raise SSOVerificationError("Malformed ID token.") from exc
    if header.get("alg") != "RS256":
        # Refuse alg confusion / 'none' outright rather than letting the lib decide.
        raise SSOVerificationError(f"Unsupported ID token algorithm: {header.get('alg')!r}")

    jwks_uri = (connection.config or {}).get("jwks_uri") or ""
    try:
        if jwks_uri:
            signing_key = PyJWKClient(jwks_uri).get_signing_key_from_jwt(token)
            public_key = signing_key.key
        else:
            if not connection.jwks:
                raise SSOVerificationError("SSO connection is not fully configured (jwks / jwks_uri).")
            keys = connection.jwks.get("keys") or []
            key_data = next((k for k in keys if k.get("kid") == header.get("kid")), None)
            if key_data is None:
                raise SSOVerificationError("ID token signed by an unknown key (kid not in JWKS).")
            public_key = RSAAlgorithm.from_jwk(key_data)

        claims = jwt.decode(
            token,
            key=public_key,
            algorithms=["RS256"],
            audience=connection.client_id,
            issuer=connection.issuer,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except SSOVerificationError:
        raise
    except Exception as exc:
        raise SSOVerificationError(f"ID token rejected: {exc}") from exc

    token_email = (claims.get("email") or "").strip().lower()
    if not token_email or token_email != email.strip().lower():
        raise SSOVerificationError("ID token email does not match the login identity.")
    if claims.get("email_verified") is False:
        raise SSOVerificationError("IdP reports this email as unverified.")
    return True


# --------------------------------- facade ---------------------------------

def verify_assertion(connection, email: str, assertion: str, now: int | None = None) -> bool:
    """Return True only if `assertion` proves `email` for `connection`."""
    from django.conf import settings

    if not assertion:
        return False
    mode = getattr(connection, "mode", None)
    if mode == connection.Mode.SHARED_SECRET:
        if getattr(settings, "IS_PRODUCTION", False):
            return False  # HMAC shared-secret SSO is forbidden in production
        return _verify_shared_secret(connection, email, assertion, now=now)
    try:
        return _verify_oidc_id_token(connection, email, assertion)
    except SSOVerificationError:
        return False
