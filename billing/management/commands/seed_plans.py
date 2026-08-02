"""Management command: seed plans."""

from django.core.management.base import BaseCommand

from billing.plans import ensure_default_plans


class Command(BaseCommand):
    help = "Create the default billing plan catalogue (free/pro/business)."

    def handle(self, *args, **options):
        created = ensure_default_plans()
        self.stdout.write(self.style.SUCCESS(f"Plans ensured. Created: {created or 'none (already present)'}"))
