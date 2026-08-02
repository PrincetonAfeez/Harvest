"""Domain services for alerts."""

import hashlib
import hmac
import json
from urllib.parse import urlsplit

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .models import AlertDelivery, AlertRule

MAX_DELIVERY_ATTEMPTS = 6


class ProviderRateLimited(RuntimeError):
    """Provider returned 429; carries the requested cool-off so retries respect it."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _parse_retry_after(value: str) -> int | None:
    value = (value or "").strip()
    if value.isdigit():
        return min(int(value), 3600)
    return None


def _matching_rules(organization, event_type):
    return AlertRule.objects.filter(organization=organization, event_type=event_type, is_active=True)


def _backoff_seconds(attempts: int) -> int:
    return min(3600, 30 * (2 ** max(0, attempts - 1)))


def _is_suppressed(rule: AlertRule, event_type: str) -> bool:
    if not rule.suppression_seconds:
        return False
    window_start = timezone.now() - timezone.timedelta(seconds=rule.suppression_seconds)
    return AlertDelivery.objects.filter(
        rule=rule,
        event_type=event_type,
        status=AlertDelivery.Status.SENT,
        created_at__gte=window_start,
    ).exists()


def _webhook_secret() -> bytes:
    # Prefer a dedicated signing key so rotating Django SECRET_KEY does not
    # invalidate customer webhook verifiers.
    dedicated = getattr(settings, "HARVEST_WEBHOOK_SIGNING_KEY", "") or ""
    if dedicated:
        return dedicated.encode("utf-8")
    return getattr(settings, "SECRET_KEY", "").encode("utf-8")


def sign_payload(body: bytes) -> str:
    return hmac.new(_webhook_secret(), body, hashlib.sha256).hexdigest()


def _channel_body(channel_kind: str, event_type: str, payload: dict) -> bytes:
    text = f"[Harvest] {event_type}: {json.dumps(payload, sort_keys=True)}"
    if channel_kind == "slack":
        return json.dumps({"text": text}).encode("utf-8")
    if channel_kind == "discord":
        return json.dumps({"content": text}).encode("utf-8")
    if channel_kind == "teams":
        return json.dumps({"@type": "MessageCard", "text": text}).encode("utf-8")
    if channel_kind == "pagerduty":
        return json.dumps({
            "event_action": "trigger",
            "payload": {"summary": text, "source": "harvest", "severity": "error"},
        }).encode("utf-8")
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def deliver_to_channel(channel, event_type: str, payload: dict) -> None:
    from .models import NotificationChannel

    cfg = channel.config or {}
    kind = channel.kind
    if kind == NotificationChannel.Kind.EMAIL:
        send_mail(f"[Harvest] {event_type}", json.dumps(payload), None, [cfg["email"]], fail_silently=False)
    elif kind == NotificationChannel.Kind.SMS:
        # SMS requires a real gateway. Fail closed rather than report success.
        gateway = getattr(settings, "HARVEST_SMS_GATEWAY", "") or ""
        if not gateway:
            raise ValueError(
                "SMS delivery is not configured. Set HARVEST_SMS_GATEWAY to a real adapter "
                "(e.g. Twilio) or disable SMS channels."
            )
        from django.utils.module_loading import import_string

        sender = import_string(gateway)
        sender(cfg, event_type, payload)
        return
    else:
        url = cfg.get("url")
        if kind == NotificationChannel.Kind.PAGERDUTY and not url:
            url = "https://events.pagerduty.com/v2/enqueue"
        if not url:
            raise ValueError(f"Channel {channel.id} missing url")
        _post_webhook(url, _channel_body(kind, event_type, payload))


def _deliver(rule: AlertRule, delivery: AlertDelivery) -> None:
    if rule.channel_id and rule.channel and rule.channel.is_active:
        deliver_to_channel(rule.channel, delivery.event_type, delivery.payload)
        return
    destination = rule.destination
    body = json.dumps(delivery.payload, sort_keys=True).encode("utf-8")
    if "@" in destination and not destination.startswith("http"):
        send_mail(
            subject=f"[Harvest] {delivery.event_type}",
            message=body.decode("utf-8"),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "alerts@harvest.invalid"),
            recipient_list=[destination],
            fail_silently=False,
        )
    elif destination.startswith(("http://", "https://")):
        _post_webhook(destination, body)
    # else: in-app notification — persistence of the delivery row is the notification.


def _post_webhook(url: str, body: bytes) -> None:
    """SSRF-validated signed webhook POST."""
    import http.client

    from fetching.fetcher import PinnedHTTPConnection, PinnedHTTPSConnection, resolve_and_validate

    parts = urlsplit(url)
    hostname = parts.hostname
    if not hostname:
        raise ValueError("Webhook URL missing host.")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    resolved = resolve_and_validate(hostname, port)  # raises on unsafe/internal targets
    pinned = resolved[0]
    conn_cls = PinnedHTTPSConnection if parts.scheme == "https" else PinnedHTTPConnection
    conn = conn_cls(hostname, pinned, port=port, timeout=5.0, read_timeout=10.0)
    try:
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Host": hostname,
                "Content-Type": "application/json",
                "X-Harvest-Signature": f"sha256={sign_payload(body)}",
            },
        )
        response = conn.getresponse()
        response.read()
        # Respect provider rate limiting: surface Retry-After so the delivery
        # retry schedule backs off instead of hammering a throttled endpoint.
        if response.status == 429:
            retry_after = response.getheader("Retry-After", "")
            raise ProviderRateLimited(f"Webhook rate limited (Retry-After={retry_after or 'unset'})",
                                      retry_after=_parse_retry_after(retry_after))
        if response.status >= 400:
            raise RuntimeError(f"Webhook returned {response.status}")
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"Webhook delivery failed: {exc}") from exc
    finally:
        conn.close()


def _attempt_delivery(delivery: AlertDelivery) -> None:
    """Attempt one delivery, recording success/failure + retry schedule."""
    delivery.attempts += 1
    try:
        _deliver(delivery.rule, delivery)
    except Exception as exc:  # noqa: BLE001 - failures are recorded and retried, not raised
        delivery.error = str(exc)[:2000]
        delivery.failed_at = timezone.now()
        if delivery.attempts >= MAX_DELIVERY_ATTEMPTS:
            delivery.status = AlertDelivery.Status.DEAD
            delivery.next_attempt_at = None
        else:
            delivery.status = AlertDelivery.Status.FAILED
            # A provider's Retry-After wins over our exponential backoff.
            cool_off = getattr(exc, "retry_after", None) or _backoff_seconds(delivery.attempts)
            delivery.next_attempt_at = timezone.now() + timezone.timedelta(seconds=cool_off)
        delivery.save(update_fields=["attempts", "status", "error", "failed_at", "next_attempt_at", "updated_at"])
        return
    delivery.status = AlertDelivery.Status.SENT
    delivery.delivered_at = timezone.now()
    delivery.next_attempt_at = None
    delivery.save(update_fields=["attempts", "status", "delivered_at", "next_attempt_at", "updated_at"])


def deliver_for_event(organization, event_type: str, payload: dict, dedupe_key: str = "") -> int:
    """Evaluate alert rules for an event and deliver. Returns number of deliveries sent.

    When ``dedupe_key`` is supplied (e.g. the outbox event id), delivery is
    idempotent: a redelivered event reuses the existing AlertDelivery row instead
    of creating a duplicate and re-sending (T4).
    """
    sent = 0
    for rule in _matching_rules(organization, event_type):
        if dedupe_key:
            delivery, created = AlertDelivery.objects.get_or_create(
                rule=rule,
                dedupe_key=dedupe_key,
                defaults={
                    "organization": organization,
                    "event_type": event_type,
                    "payload": payload,
                    "status": AlertDelivery.Status.QUEUED,
                },
            )
            if not created:
                continue  # already handled on a prior delivery of this event
        else:
            if _is_suppressed(rule, event_type):
                continue
            delivery = AlertDelivery.objects.create(
                organization=organization,
                rule=rule,
                event_type=event_type,
                payload=payload,
                status=AlertDelivery.Status.QUEUED,
            )
        if dedupe_key and _is_suppressed(rule, event_type):
            # Keep the row for audit but don't send within the suppression window.
            continue
        _attempt_delivery(delivery)
        if delivery.status == AlertDelivery.Status.SENT:
            sent += 1
    return sent


def retry_failed_deliveries(limit: int = 200) -> int:
    """Re-attempt FAILED deliveries whose backoff has elapsed."""
    now = timezone.now()
    due = AlertDelivery.objects.filter(
        status=AlertDelivery.Status.FAILED, next_attempt_at__isnull=False, next_attempt_at__lte=now
    ).order_by("next_attempt_at")[:limit]
    retried = 0
    for delivery in list(due):
        _attempt_delivery(delivery)
        retried += 1
    return retried
