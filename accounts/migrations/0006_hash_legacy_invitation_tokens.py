"""Hash any legacy plaintext invitation tokens still stored in the DB."""
import hashlib
import re

from django.db import migrations

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _hash_legacy(apps, schema_editor):
    Invitation = apps.get_model("accounts", "Invitation")
    for inv in Invitation.objects.all().iterator():
        token = inv.token or ""
        if _HEX64.match(token):
            continue  # already hashed
        inv.token = hashlib.sha256(token.encode("utf-8")).hexdigest()
        inv.save(update_fields=["token"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_audit_remediation_f01_f30"),
    ]

    operations = [
        migrations.RunPython(_hash_legacy, migrations.RunPython.noop),
    ]
