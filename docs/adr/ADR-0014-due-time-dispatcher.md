# ADR-0014: Recurring Checks Use A Due-Time Dispatcher

Recurring monitor checks are claimed from `HealthMonitor.next_check_at`, advanced once with jitter, and marked `in_progress` before dispatch. Redelivery is deduplicated by `(monitor, scheduled_time)`, missed intervals do not stack, and query ordering gives tenants a fair turn.
