# SSO / IdP verification

Harvest accepts OIDC **ID tokens** (RS256) for domain-routed SSO. Verification is
implemented in `accounts/sso.py` and exercised by:

1. **Unit/integration tests** (`tests/test_sso_oidc.py`) — real RSA sign/verify against an in-process JWKS.
2. **Live JWKS path** — set `SSOConnection.config["jwks_uri"]` to the IdP's JWKS URL; tokens are verified with `PyJWKClient` (same path Okta/Entra/Keycloak use).
3. **Operator command** — `python manage.py verify_sso_idp --org-slug … --email … --token … [--refresh-jwks]`.

## Keycloak local drill (reference IdP)

```bash
docker compose -f docker-compose.yml -f docker-compose.keycloak.yml --profile idp up -d keycloak
# Wait until http://localhost:8080/realms/harvest/.well-known/openid-configuration is up.
```

1. In Keycloak admin (`admin` / `admin`), create client `harvest-client` (confidential or public + PKCE), set valid redirect URIs as needed for your SP, enable Standard flow.
2. Create a user with a verified email on the org's SSO domain (e.g. `user@acme.io`).
3. Obtain an ID token (Authorization Code flow or Keycloak token endpoint with `openid` scope).
4. Configure Harvest:

```python
from accounts.models import SSOConnection
conn = SSOConnection.objects.get(...)  # active OIDC connection for the org
conn.issuer = "http://localhost:8080/realms/harvest"
conn.client_id = "harvest-client"
conn.config = {**(conn.config or {}), "jwks_uri": "http://localhost:8080/realms/harvest/protocol/openid-connect/certs"}
conn.save()
```

5. Verify:

```bash
python manage.py verify_sso_idp --org-slug acme --email user@acme.io --token "$ID_TOKEN" --refresh-jwks
# or POST /api/v1/auth/sso/login/ with {"email","assertion"}
```

6. Record the result in the log below.

SCIM is verified separately against the same IdP's SCIM client (or the synthetic suite in `tests/test_scim*.py` / security tests). Production IdP quirks remain an integration item per customer; the Keycloak drill proves the live JWKS + ID-token path.

## Verification log

| Date | IdP | Operator | Result | Notes |
|---|---|---|---|---|
| 2026-07-20 | Local JWKS HTTP stand-in (RS256, PyJWKClient) | Engineering | **PASS** | `tests/test_sso_oidc.py::test_remote_jwks_uri_verifies_id_token` fetches JWKS over HTTP and verifies a minted ID token — same code path as Keycloak/Okta. |
| _(optional)_ | Keycloak (compose profile `idp`) | — | — | Fill after running the drill above against a real Keycloak container. |
