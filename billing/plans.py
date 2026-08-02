"""Default plan catalogue. Applied via `ensure_default_plans()` / `seed_plans`."""

DEFAULT_PLANS = [
    {
        "code": "free",
        "name": "Free",
        "price_cents": 0,
        "trial_days": 0,
        "limits": {"max_url_assets": 50, "max_monitors": 5, "max_short_links": 25,
                   "max_daily_fetches": 500, "max_daily_bytes": 100_000_000, "seats": 1},
        "overage_prices": {},
        "features": ["community_support"],
    },
    {
        "code": "pro",
        "name": "Pro",
        "price_cents": 2900,
        "trial_days": 14,
        "limits": {"max_url_assets": 2000, "max_monitors": 100, "max_short_links": 1000,
                   "max_daily_fetches": 25000, "max_daily_bytes": 2_000_000_000, "seats": 5},
        "overage_prices": {"fetches": 1},  # 1 cent per fetch over the daily cap
        "features": ["email_support", "webhooks", "custom_domains"],
    },
    {
        "code": "business",
        "name": "Business",
        "price_cents": 9900,
        "trial_days": 14,
        "limits": {"max_url_assets": 20000, "max_monitors": 1000, "max_short_links": 10000,
                   "max_daily_fetches": 200000, "max_daily_bytes": 20_000_000_000, "seats": 25},
        "overage_prices": {"fetches": 1},
        "features": ["priority_support", "webhooks", "custom_domains", "sso", "status_pages"],
    },
]


def ensure_default_plans():
    from .models import Plan

    created = []
    for spec in DEFAULT_PLANS:
        plan, was_created = Plan.objects.get_or_create(code=spec["code"], defaults=spec)
        if was_created:
            created.append(plan.code)
    return created


def free_plan():
    from .models import Plan

    ensure_default_plans()
    return Plan.objects.get(code="free")
