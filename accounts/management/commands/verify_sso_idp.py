"""Fetch JWKS from an IdP and verify a sample OIDC ID token."""

from django.core.management.base import BaseCommand, CommandError

from accounts.models import SSOConnection
from accounts.sso import SSOVerificationError, verify_assertion
from organizations.models import Organization


class Command(BaseCommand):
    help = "Verify an OIDC ID token against an organization's SSO connection (live JWKS supported)."

    def add_arguments(self, parser):
        parser.add_argument("--org-slug", required=True)
        parser.add_argument("--email", required=True)
        parser.add_argument("--token", required=True, help="OIDC ID token (JWT)")
        parser.add_argument(
            "--refresh-jwks",
            action="store_true",
            help="If config.jwks_uri is set, fetch JWKS and cache onto the connection.",
        )

    def handle(self, *args, **options):
        try:
            org = Organization.objects.get(slug=options["org_slug"])
        except Organization.DoesNotExist as exc:
            raise CommandError(f"Unknown organization slug: {options['org_slug']}") from exc

        conn = (
            SSOConnection.objects.filter(organization=org, is_active=True, mode=SSOConnection.Mode.OIDC_JWT)
            .order_by("id")
            .first()
        )
        if not conn:
            raise CommandError(f"No active OIDC SSO connection for org {org.slug}")

        jwks_uri = (conn.config or {}).get("jwks_uri")
        if options["refresh_jwks"]:
            if not jwks_uri:
                raise CommandError("SSO connection has no config.jwks_uri to refresh from.")
            import json
            import urllib.request

            with urllib.request.urlopen(jwks_uri, timeout=10) as resp:  # noqa: S310 - operator-controlled URI
                conn.jwks = json.loads(resp.read().decode("utf-8"))
                conn.save(update_fields=["jwks", "updated_at"])
            self.stdout.write(self.style.SUCCESS(f"Cached JWKS from {jwks_uri} ({len(conn.jwks.get('keys', []))} keys)"))

        try:
            ok = verify_assertion(conn, options["email"], options["token"])
        except SSOVerificationError as exc:
            raise CommandError(str(exc)) from exc
        if not ok:
            raise CommandError("Assertion rejected.")
        self.stdout.write(self.style.SUCCESS(f"OIDC ID token verified for {options['email']} against {conn.issuer}"))
