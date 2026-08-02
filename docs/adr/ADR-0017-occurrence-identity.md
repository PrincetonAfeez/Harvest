# ADR-0017: Check Results Carry Occurrence Identity

`MonitorCheck` is unique on `(monitor, scheduled_time)`. This keeps Celery's at-least-once delivery model from double-counting uptime or creating duplicate incident transitions for the same scheduled occurrence.
