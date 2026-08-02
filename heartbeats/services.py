"""Domain services for heartbeats."""

from datetime import timedelta

from django.utils import timezone

from audit.services import emit_event

from .models import Heartbeat, HeartbeatEvent


def record_ping(token: str, source_ip: str = "") -> Heartbeat | None:
    """Record a ping for the heartbeat identified by ``token``.

    Paused heartbeats are treated as inactive and ignored. A ping from a DOWN
    heartbeat recovers it (status -> UP + HeartbeatRecovered event).
    """
    heartbeat = (
        Heartbeat.objects.filter(ping_token=token)
        .exclude(status=Heartbeat.Status.PAUSED)
        .first()
    )
    if heartbeat is None:
        return None

    now = timezone.now()
    was_down = heartbeat.status == Heartbeat.Status.DOWN
    heartbeat.last_ping_at = now
    heartbeat.expected_by = now + timedelta(seconds=heartbeat.period_seconds + heartbeat.grace_seconds)
    heartbeat.consecutive_misses = 0

    if was_down:
        heartbeat.status = Heartbeat.Status.UP
        heartbeat.save(update_fields=["last_ping_at", "expected_by", "consecutive_misses", "status", "updated_at"])
        HeartbeatEvent.objects.create(
            heartbeat=heartbeat, kind=HeartbeatEvent.Kind.RECOVERED, source_ip=source_ip
        )
        emit_event(
            heartbeat.organization,
            "HeartbeatRecovered",
            "Heartbeat",
            heartbeat.id,
            {"name": heartbeat.name},
            heartbeat.workspace,
        )
    else:
        heartbeat.save(update_fields=["last_ping_at", "expected_by", "consecutive_misses", "updated_at"])
        HeartbeatEvent.objects.create(
            heartbeat=heartbeat, kind=HeartbeatEvent.Kind.PING, source_ip=source_ip
        )
    return heartbeat


def check_overdue_heartbeats() -> int:
    """Mark UP heartbeats whose next ping is overdue as DOWN. Returns count marked."""
    now = timezone.now()
    overdue = Heartbeat.objects.filter(
        status=Heartbeat.Status.UP, expected_by__isnull=False, expected_by__lt=now
    )
    count = 0
    for heartbeat in overdue:
        heartbeat.status = Heartbeat.Status.DOWN
        heartbeat.consecutive_misses += 1
        heartbeat.save(update_fields=["status", "consecutive_misses", "updated_at"])
        HeartbeatEvent.objects.create(heartbeat=heartbeat, kind=HeartbeatEvent.Kind.MISSED)
        emit_event(
            heartbeat.organization,
            "HeartbeatMissed",
            "Heartbeat",
            heartbeat.id,
            {"name": heartbeat.name, "consecutive_misses": heartbeat.consecutive_misses},
            heartbeat.workspace,
        )
        count += 1
    return count
