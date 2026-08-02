# ADR-0004: Celery And Redis Power Background URL Intelligence Jobs

Slow URL work runs outside web requests. Web and API submissions validate, persist intent, create `JobRun` evidence, and enqueue Celery tasks after transaction commit.
