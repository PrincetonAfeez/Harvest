"""Domain services for oncall."""

from django.utils import timezone

from .models import MaintenanceWindow, OnCallSchedule


def current_on_call(schedule: OnCallSchedule, at=None):
    """Return the user on call for ``schedule`` at ``at`` (defaults to now).

    Rotation slots are ``rotation_hours`` wide, starting at ``schedule.anchor``.
    The active member is ``members[floor((at - anchor) / rotation) % len(members)]``.
    Returns ``None`` when the schedule has no members.
    """
    at = at or timezone.now()
    members = list(schedule.members.all().order_by("order", "id"))
    if not members:
        return None
    rotation_seconds = schedule.rotation_hours * 3600
    if rotation_seconds <= 0:
        return members[0].user
    elapsed = (at - schedule.anchor).total_seconds()
    slot = int(elapsed // rotation_seconds)
    index = slot % len(members)
    return members[index].user


def is_muted(organization, at=None) -> bool:
    """True if an active maintenance window mutes ``organization`` at ``at``."""
    return MaintenanceWindow.is_muted(organization, at=at)


def resolve_escalation(policy, at=None) -> list[dict]:
    """Resolve an escalation policy into ordered notification steps.

    Each entry is ``{"step_order", "delay_minutes", "recipient"}`` where the
    recipient is the step's fixed ``target_email`` or, for schedule-backed steps,
    the email of the schedule's current on-call user.
    """
    resolved: list[dict] = []
    for step in policy.steps.all().order_by("step_order", "id"):
        recipient = step.target_email
        if step.schedule_id:
            user = current_on_call(step.schedule, at=at)
            if user is not None:
                recipient = user.email
        resolved.append(
            {
                "step_order": step.step_order,
                "delay_minutes": step.delay_minutes,
                "recipient": recipient,
            }
        )
    return resolved
