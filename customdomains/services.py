"""Custom-domain DNS verification and (simulated) TLS issuance."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.utils import timezone

from .models import CustomDomain

logger = logging.getLogger(__name__)

# Public DNS-over-HTTPS resolver (Cloudflare). Used when simulation is off.
_DOH_URL = "https://cloudflare-dns.com/dns-query"


def expected_txt_record(cd: CustomDomain) -> str:
    """The DNS TXT record value the domain owner must publish to prove control."""
    return f"harvest-verify={cd.verification_token}"


def _lookup_txt_records(domain: str) -> list[str]:
    """Resolve TXT records for ``domain`` via DNS-over-HTTPS. Fail closed on error."""
    name = (domain or "").strip().rstrip(".").lower()
    if not name:
        return []
    url = f"{_DOH_URL}?name={urllib.parse.quote(name)}&type=TXT"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/dns-json", "User-Agent": "HarvestDNSVerify/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:  # noqa: S310 - fixed DoH endpoint
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        logger.warning("DNS TXT lookup failed for %s: %s", name, exc)
        return []
    answers = data.get("Answer") or []
    records: list[str] = []
    for ans in answers:
        if ans.get("type") != 16:  # TXT
            continue
        raw = ans.get("data") or ""
        # DoH returns quoted TXT chunks; strip surrounding quotes and join.
        cleaned = raw.strip().strip('"').replace('" "', "")
        records.append(cleaned)
    return records


def verify_domain(cd: CustomDomain, simulate_present: bool | None = None) -> bool:
    """Verify domain control via DNS TXT.

    Simulation (treat expected record as present) is allowed only when
    ``HARVEST_SIMULATE_DNS`` is true **and** ``IS_PRODUCTION`` is false.
    The HTTP verify action never forces simulation in production.
    """
    if simulate_present is None:
        simulate_present = bool(getattr(settings, "HARVEST_SIMULATE_DNS", False))

    if simulate_present:
        if getattr(settings, "IS_PRODUCTION", False):
            raise RuntimeError("DNS verification simulation is forbidden when DJANGO_PRODUCTION=1.")
        cd.dns_status = CustomDomain.DNSStatus.VERIFIED
        cd.verified_at = timezone.now()
        issue_tls(cd)
        cd.save()
        return True

    expected = expected_txt_record(cd)
    records = _lookup_txt_records(cd.domain)
    if expected not in records:
        cd.dns_status = CustomDomain.DNSStatus.FAILED
        cd.verified_at = None
        cd.save(update_fields=["dns_status", "verified_at", "updated_at"])
        return False

    cd.dns_status = CustomDomain.DNSStatus.VERIFIED
    cd.verified_at = timezone.now()
    issue_tls(cd)
    cd.save()
    return True


def issue_tls(cd: CustomDomain) -> None:
    """SIMULATED ACME / TLS certificate issuance.

    In production a real ACME client (e.g. Let's Encrypt) plugs in here to
    request, validate, and install a certificate for the domain. This is the
    plug-in seam; here we simply transition the status through pending to issued.
    """
    cd.tls_status = CustomDomain.TLSStatus.PENDING
    # Real ACME issuance would be asynchronous; simulated as immediate success.
    cd.tls_status = CustomDomain.TLSStatus.ISSUED
    cd.save()


def domain_for_host(host: str) -> CustomDomain | None:
    """Return the active, DNS-verified CustomDomain that serves ``host``.

    Matching is case-insensitive and ignores any ``:port`` suffix on the host.
    """
    if not host:
        return None
    hostname = host.split(":", 1)[0].strip().lower()
    if not hostname:
        return None
    return (
        CustomDomain.objects.filter(
            domain__iexact=hostname,
            is_active=True,
            dns_status=CustomDomain.DNSStatus.VERIFIED,
        )
        .select_related("organization")
        .first()
    )


def reclaim_stale_pending(domain: str) -> int:
    """Delete unverified domains older than PENDING_DOMAIN_TTL_DAYS for ``domain``."""
    from .models import PENDING_DOMAIN_TTL_DAYS

    cutoff = timezone.now() - timezone.timedelta(days=PENDING_DOMAIN_TTL_DAYS)
    return CustomDomain.objects.filter(
        domain__iexact=domain.strip().lower(),
        created_at__lt=cutoff,
    ).exclude(dns_status=CustomDomain.DNSStatus.VERIFIED).delete()[0]


def assert_domain_claimable(organization, domain: str) -> CustomDomain | None:
    """Raise ValueError if another org holds a fresh pending or verified claim.

    Returns an existing same-org row (caller should upsert) or None.
    Must be called inside ``transaction.atomic()``.
    Inactive verified domains are NOT deleted — takeover requires DNS proof.
    """
    from .models import PENDING_DOMAIN_TTL_DAYS

    name = (domain or "").strip().lower()
    reclaim_stale_pending(name)
    existing = (
        CustomDomain.objects.select_for_update()
        .filter(domain__iexact=name)
        .select_related("organization")
        .first()
    )
    if existing is None:
        return None
    if existing.organization_id == organization.id:
        return existing
    if existing.dns_status == CustomDomain.DNSStatus.VERIFIED:
        raise ValueError("Domain is already verified by another organization.")
    age = timezone.now() - existing.created_at
    if age.days < PENDING_DOMAIN_TTL_DAYS:
        raise ValueError("Domain is pending verification by another organization.")
    existing.delete()
    return None
