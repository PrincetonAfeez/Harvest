"""Django project settings."""

from pathlib import Path

import dj_database_url
import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    SECRET_KEY=(str, "dev-only-change-me"),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1", "[::1]"]),
)
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")

# In production (explicit opt-in), refuse to boot with insecure/placeholder secrets.
IS_PRODUCTION = env.bool("DJANGO_PRODUCTION", default=False)
_WEAK_SECRET_KEYS = {
    "dev-only-change-me",
    "change-me",
    "replace-me-generate-a-strong-value",
    "secret",
    "django-insecure",
}
if IS_PRODUCTION and (
    SECRET_KEY in _WEAK_SECRET_KEYS
    or SECRET_KEY.startswith("replace-me")
    or len(SECRET_KEY) < 40
):
    raise RuntimeError("SECRET_KEY must be set to a strong value in production (DJANGO_PRODUCTION=1).")

# SSO: unsigned assertions are a dev-only affordance. Never in production.
HARVEST_SSO_ALLOW_UNSIGNED = env.bool("HARVEST_SSO_ALLOW_UNSIGNED", default=False)
if IS_PRODUCTION and HARVEST_SSO_ALLOW_UNSIGNED:
    raise RuntimeError("HARVEST_SSO_ALLOW_UNSIGNED cannot be enabled in production; SSO assertions must be signed.")

# Payments: the simulated gateway must never be the production processor.
HARVEST_PAYMENT_GATEWAY = env("HARVEST_PAYMENT_GATEWAY", default="billing.gateway.SimulatedGateway")
if IS_PRODUCTION and HARVEST_PAYMENT_GATEWAY.endswith("SimulatedGateway"):
    raise RuntimeError(
        "HARVEST_PAYMENT_GATEWAY is the SimulatedGateway; configure a real payment adapter before running in production."
    )
HARVEST_STRIPE_SECRET_KEY = env("HARVEST_STRIPE_SECRET_KEY", default="")

# Dedicated webhook HMAC key (falls back to SECRET_KEY if unset — rotate independently in prod).
HARVEST_WEBHOOK_SIGNING_KEY = env("HARVEST_WEBHOOK_SIGNING_KEY", default="")
if IS_PRODUCTION and not HARVEST_WEBHOOK_SIGNING_KEY:
    raise RuntimeError(
        "HARVEST_WEBHOOK_SIGNING_KEY must be set in production so SECRET_KEY rotation "
        "does not break customer webhook signature verification."
    )

# Custom-domain DNS: simulation only outside production. In production verify uses live DoH.
HARVEST_SIMULATE_DNS = env.bool("HARVEST_SIMULATE_DNS", default=not IS_PRODUCTION)
if IS_PRODUCTION and HARVEST_SIMULATE_DNS:
    raise RuntimeError("HARVEST_SIMULATE_DNS cannot be enabled when DJANGO_PRODUCTION=1.")

# SMS alert adapter path (callable). Empty = SMS channels fail closed.
HARVEST_SMS_GATEWAY = env("HARVEST_SMS_GATEWAY", default="")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "django_htmx",
    "accounts",
    "organizations",
    "urls",
    "fetching",
    "metadata",
    "redirects",
    "shortlinks",
    "monitoring",
    "feeds",
    "sitemaps",
    "crawler",
    "jobs",
    "alerts",
    "audit",
    "api",
    "web",
    "support",
    "ops",
    "billing",
    "heartbeats",
    "statuspages",
    "analytics",
    "oncall",
    "customdomains",
    "reports",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "harvest.middleware.CustomDomainMiddleware",
    "harvest.middleware.ContentSecurityPolicyMiddleware",
    "harvest.middleware.RequestIDMiddleware",
]

ROOT_URLCONF = "harvest.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "harvest.wsgi.application"

default_sqlite = f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
DATABASES = {
    "default": dj_database_url.config(
        default=env("DATABASE_URL", default=default_sqlite),
        # Persistent connections; put PgBouncer in front for real pooling at scale.
        conn_max_age=env.int("DB_CONN_MAX_AGE", default=60),
        conn_health_checks=True,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "api.authentication.OrganizationAPIKeyAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "api.pagination.HarvestCursorPagination",
    "PAGE_SIZE": 50,
    "EXCEPTION_HANDLER": "api.exceptions.harvest_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "api.throttling.OrganizationRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "organization": env("API_ORG_THROTTLE", default="600/min"),
        "anon": env("API_ANON_THROTTLE", default="30/min"),
        "url_submission": env("API_SUBMIT_THROTTLE", default="60/min"),
        "shortlink_creation": env("API_SHORTLINK_THROTTLE", default="60/min"),
        "auth_anon": env("API_AUTH_ANON_THROTTLE", default="20/min"),
    },
}

CACHE_URL = env("CACHE_URL", default="")
if IS_PRODUCTION and not CACHE_URL:
    raise RuntimeError(
        "CACHE_URL must be set when DJANGO_PRODUCTION=1. LocMemCache is per-process and "
        "breaks shared throttle counters, short-link invalidation, and idempotency under "
        "multi-worker gunicorn (see docs/adr/ADR-0018-cache-invalidation.md)."
    )
if CACHE_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": CACHE_URL}}
else:
    # Dev/test only — never acceptable in production (guarded above).
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "harvest"}}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "harvest.logging_utils.RequestIDFilter"},
    },
    "formatters": {
        "json": {
            "format": (
                '{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s",'
                '"request_id":"%(request_id)s","time":"%(asctime)s"}'
            ),
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
    "loggers": {
        # Slow-query visibility: set DB_LOG_LEVEL=DEBUG to emit every query with
        # its duration. In production, prefer Postgres log_min_duration_statement
        # (see docs/runbook.md) so slow queries are captured without app overhead.
        "django.db.backends": {
            "handlers": ["console"],
            "level": env("DB_LOG_LEVEL", default="WARNING"),
            "propagate": False,
        },
        "harvest": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO"), "propagate": False},
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Harvest API",
    "DESCRIPTION": "URL intelligence, monitoring, shortener, feed, and sitemap API.",
    "VERSION": "1.0.0",
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=CELERY_BROKER_URL)
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=DEBUG)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-monitor-checks": {
        "task": "monitoring.tasks.dispatch_due_monitor_checks",
        "schedule": 30.0,
    },
    "dispatch-due-feed-polls": {
        "task": "feeds.tasks.dispatch_due_feed_polls",
        "schedule": 60.0,
    },
    "dispatch-due-sitemap-polls": {
        "task": "sitemaps.tasks.dispatch_due_sitemap_polls",
        "schedule": 60.0,
    },
    "reap-stuck-monitors": {
        "task": "monitoring.tasks.reap_stuck_monitors",
        "schedule": 120.0,
    },
    "reap-stuck-feeds": {
        "task": "feeds.tasks.reap_stuck_feeds",
        "schedule": 300.0,
    },
    "reap-stuck-sitemaps": {
        "task": "sitemaps.tasks.reap_stuck_sitemaps",
        "schedule": 300.0,
    },
    "reap-crawler-frontier": {
        "task": "crawler.tasks.reap_frontier",
        "schedule": 120.0,
    },
    "process-outbox": {
        "task": "audit.tasks.process_outbox",
        "schedule": 15.0,
    },
    "retry-failed-alerts": {
        "task": "alerts.tasks.retry_failed_alert_deliveries",
        "schedule": 60.0,
    },
    "expire-short-links": {
        "task": "shortlinks.tasks.expire_short_links",
        "schedule": 300.0,
    },
    # Must precede cleanup-snapshots: the sweep deletes raw MonitorChecks, and the
    # rollup is what preserves the uptime history behind status pages.
    "rollup-uptime": {
        "task": "monitoring.tasks.rollup_uptime",
        "schedule": 900.0,
    },
    "cleanup-snapshots": {
        "task": "ops.tasks.cleanup_expired_artifacts",
        "schedule": 3600.0,
    },
    "monitor-queue-health": {
        "task": "ops.tasks.monitor_queue_health",
        "schedule": 300.0,
    },
    "check-heartbeats": {
        "task": "heartbeats.tasks.check_heartbeats",
        "schedule": 60.0,
    },
    "rollup-clicks": {
        "task": "analytics.tasks.rollup_clicks",
        "schedule": 300.0,
    },
    "dispatch-due-reports": {
        "task": "reports.tasks.dispatch_due_reports",
        "schedule": 3600.0,
    },
    "run-billing-cycle": {
        "task": "billing.tasks.run_billing_cycle",
        "schedule": 3600.0,
    },
    "retry-past-due": {
        "task": "billing.tasks.retry_past_due",
        "schedule": 3600.0,
    },
    "reap-stuck-charging": {
        "task": "billing.tasks.reap_stuck_charging",
        "schedule": 300.0,
    },
    "stream-audit-to-siem": {
        "task": "audit.tasks.stream_audit_to_siem",
        "schedule": 120.0,
    },
}

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = IS_PRODUCTION
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Referenced wherever accounts are created; recorded at signup.
HARVEST_TERMS_URL = env("HARVEST_TERMS_URL", default="https://example.invalid/terms")
HARVEST_PRIVACY_URL = env("HARVEST_PRIVACY_URL", default="https://example.invalid/privacy")

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "web-dashboard"
LOGOUT_REDIRECT_URL = "login"

HARVEST_PUBLIC_BASE_URL = env("HARVEST_PUBLIC_BASE_URL", default="http://localhost:8000")

EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.smtp.EmailBackend"
    if IS_PRODUCTION
    else "django.core.mail.backends.console.EmailBackend",
)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="alerts@harvest.invalid")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587 if IS_PRODUCTION else 25)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=IS_PRODUCTION)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
if IS_PRODUCTION and not (EMAIL_USE_TLS or EMAIL_USE_SSL):
    raise RuntimeError(
        "EMAIL_USE_TLS or EMAIL_USE_SSL must be enabled when DJANGO_PRODUCTION=1 "
        "(transactional mail must not leave the host in cleartext)."
    )

# Data retention (days) — raw bodies expire before comparison baselines (spec §20).
# All of these are ENFORCED by ops.tasks.cleanup_expired_artifacts; see docs/data-policy.md.
HARVEST_RAW_BODY_RETENTION_DAYS = env.int("HARVEST_RAW_BODY_RETENTION_DAYS", default=30)
HARVEST_SNAPSHOT_RETENTION_DAYS = env.int("HARVEST_SNAPSHOT_RETENTION_DAYS", default=365)
HARVEST_EVENT_RETENTION_DAYS = env.int("HARVEST_EVENT_RETENTION_DAYS", default=365)
HARVEST_AUDIT_RETENTION_DAYS = env.int("HARVEST_AUDIT_RETENTION_DAYS", default=2555)  # ~7 years

# Number of trusted reverse proxies in front of the app. Required for correct
# client-IP attribution (API IP allowlist, login throttle) behind a load balancer.
HARVEST_TRUSTED_PROXY_COUNT = env.int("HARVEST_TRUSTED_PROXY_COUNT", default=0)
# Soft per-IP cap on public `/r/<code>/` (and custom-domain redirects). 0 disables.
HARVEST_REDIRECT_RATE_PER_MIN = env.int("HARVEST_REDIRECT_RATE_PER_MIN", default=120)

# Feature flags: env-driven kill switches / safe rollout.
HARVEST_FEATURE_FLAGS = {
    "crawler": env.bool("FLAG_CRAWLER", default=True),
    "billing": env.bool("FLAG_BILLING", default=True),
    "sso": env.bool("FLAG_SSO", default=True),
    "ai_summaries": env.bool("FLAG_AI_SUMMARIES", default=True),
}

# Error tracking — required in production so 5xx are queryable outside container logs.
SENTRY_DSN = env("SENTRY_DSN", default="")
if IS_PRODUCTION and not SENTRY_DSN:
    raise RuntimeError("SENTRY_DSN must be set when DJANGO_PRODUCTION=1 (queryable error sink).")
if SENTRY_DSN:  # pragma: no cover - only exercised when configured
    try:
        import sentry_sdk
        from sentry_sdk.integrations.celery import CeleryIntegration
        from sentry_sdk.integrations.django import DjangoIntegration

        sentry_sdk.init(
            dsn=SENTRY_DSN,
            integrations=[DjangoIntegration(), CeleryIntegration()],
            traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),
            send_default_pii=False,  # never ship PII to the error sink
            environment="production" if IS_PRODUCTION else "development",
            release=env("APP_VERSION", default="dev"),
        )
    except ImportError:
        import warnings

        warnings.warn("SENTRY_DSN is set but sentry-sdk is not installed.", stacklevel=1)
