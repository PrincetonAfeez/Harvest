"""Management command: seed demo."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from monitoring.models import HealthMonitor
from organizations.models import Membership, Organization, OrganizationAPIKey, QuotaPolicy, TenantContext, Workspace
from shortlinks.services import create_short_link
from urls.services import get_or_create_url_asset


class Command(BaseCommand):
    help = "Seed a local Harvest demo organization, workspace, user, URL asset, monitor, and short link."

    def handle(self, *args, **options):
        user_model = get_user_model()
        user, _ = user_model.objects.get_or_create(username="demo", defaults={"email": "demo@example.com", "is_staff": True})
        user.set_password("demo")
        user.save()
        org, _ = Organization.objects.get_or_create(slug="demo", defaults={"name": "Demo Organization"})
        workspace, _ = Workspace.objects.get_or_create(organization=org, slug="default", defaults={"name": "Default"})
        Membership.objects.get_or_create(organization=org, user=user, defaults={"role": Membership.Role.OWNER})
        QuotaPolicy.objects.get_or_create(organization=org)
        api_key, raw_key = OrganizationAPIKey.issue(org, "Demo key")
        ctx = TenantContext(org, workspace, user)
        asset, _ = get_or_create_url_asset(ctx, "https://example.com/")
        HealthMonitor.objects.get_or_create(
            organization=org,
            workspace=workspace,
            url_asset=asset,
            name="Example.com",
            defaults={"next_check_at": timezone.now()},
        )
        link = create_short_link(ctx, asset)
        self.stdout.write(self.style.SUCCESS("Seeded demo data."))
        self.stdout.write("User: demo / demo")
        self.stdout.write(f"API key ({api_key.prefix}..., shown once): {raw_key}")
        self.stdout.write(f"Short link code: {link.short_code}")
