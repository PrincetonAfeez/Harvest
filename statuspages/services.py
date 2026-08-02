"""Read-only helpers that translate monitoring data into status-page views."""
from django.utils import timezone

from monitoring.models import Incident, MonitorCheck

# Ordered worst-to-... severity used to pick a page's overall status.
_SEVERITY = {"down": 3, "degraded": 2, "unknown": 1, "operational": 0}

_RESULT_TO_STATE = {
    MonitorCheck.Result.UP: "operational",
    MonitorCheck.Result.DEGRADED: "degraded",
}


def component_state(component) -> dict:
    """Return the display state for a single component.

    Maps the latest MonitorCheck result: UP -> operational, DEGRADED -> degraded,
    every other result -> down. A component without a monitor, or a monitor that
    has never been checked, is reported as ``unknown``.
    """
    monitor = component.monitor
    status = "unknown"
    if monitor is not None:
        latest = (
            MonitorCheck.objects.filter(monitor=monitor).order_by("-scheduled_time").first()
        )
        if latest is not None:
            status = _RESULT_TO_STATE.get(latest.result, "down")
    state = {
        "name": component.name,
        "status": status,
    }
    # Internal monitor id only for authenticated/private summaries.
    if monitor is not None:
        state["monitor_id"] = monitor.id
    return state


def uptime_percentage(monitor, days: int = 90) -> float:
    """Percentage of checks in the trailing window whose result is UP or DEGRADED.

    Returns 100.0 when the monitor has no checks in the window.
    """
    since = timezone.now() - timezone.timedelta(days=days)
    checks = MonitorCheck.objects.filter(monitor=monitor, scheduled_time__gte=since)
    total = checks.count()
    if total == 0:
        return 100.0
    healthy = checks.filter(
        result__in=[MonitorCheck.Result.UP, MonitorCheck.Result.DEGRADED]
    ).count()
    return round(healthy * 100.0 / total, 2)


def page_summary(status_page) -> dict:
    """Assemble everything the public page and badge need to render.

    Returns the overall status (the worst component state), each component's
    state (with uptime when the page enables it), and recent incidents drawn
    from the monitors backing this page's components.
    """
    components = list(status_page.components.select_related("monitor").all())

    component_views = []
    monitor_ids = []
    for component in components:
        state = component_state(component)
        if status_page.is_public:
            state.pop("monitor_id", None)
        if status_page.show_uptime:
            # Always present when uptime is enabled so templates can test `is not None`.
            state["uptime"] = (
                uptime_percentage(component.monitor) if component.monitor is not None else None
            )
        if component.monitor is not None:
            monitor_ids.append(component.monitor_id)
        component_views.append(state)

    overall = "operational"
    for view in component_views:
        if _SEVERITY.get(view["status"], 0) > _SEVERITY.get(overall, 0):
            overall = view["status"]

    incidents = []
    # Public pages get sanitized incident titles (no internal monitor names).
    show_incidents = getattr(status_page, "show_incidents", True)
    if monitor_ids and show_incidents:
        incidents = list(
            Incident.objects.filter(monitor_id__in=monitor_ids)
            .select_related("monitor")
            .order_by("-created_at")[:10]
        )
        if status_page.is_public:
            for inc in incidents:
                # In-memory only — do not persist.
                inc.title = f"Service incident ({inc.get_status_display()})"

    return {
        "status_page": status_page,
        "overall_status": overall,
        "components": component_views,
        "incidents": incidents,
        "show_uptime": status_page.show_uptime,
    }
