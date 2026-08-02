"""Database models for billing."""

import secrets

from django.db import models

from organizations.models import Organization, TimeStampedModel


class Plan(TimeStampedModel):
    class Interval(models.TextChoices):
        MONTH = "month", "Monthly"
        YEAR = "year", "Yearly"

    code = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=255)
    price_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="usd")
    interval = models.CharField(max_length=8, choices=Interval.choices, default=Interval.MONTH)
    trial_days = models.PositiveIntegerField(default=0)
    is_public = models.BooleanField(default=True)
    # Included quota limits applied to the org's QuotaPolicy on subscribe.
    limits = models.JSONField(default=dict, blank=True)
    # Per-unit overage prices (cents) for metered dimensions, e.g. {"fetches": 1}.
    overage_prices = models.JSONField(default=dict, blank=True)
    features = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return self.name


class Subscription(TimeStampedModel):
    class Status(models.TextChoices):
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past due"
        CANCELED = "canceled", "Canceled"

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, related_name="subscription")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.TRIALING)
    seats = models.PositiveIntegerField(default=1)
    current_period_start = models.DateTimeField()
    current_period_end = models.DateTimeField()
    trial_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    canceled_at = models.DateTimeField(null=True, blank=True)

    @property
    def is_billable(self) -> bool:
        return self.status in {self.Status.ACTIVE, self.Status.PAST_DUE}


class PaymentMethod(TimeStampedModel):
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="payment_methods")
    brand = models.CharField(max_length=32, default="visa")
    last4 = models.CharField(max_length=4, default="4242")
    # Simulated gateway token; a real integration stores the provider token here.
    token = models.CharField(max_length=128, default=secrets.token_hex)
    is_default = models.BooleanField(default=True)


class Invoice(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CHARGING = "charging", "Charging"  # in-flight gateway call; prevents double-charge
        PAID = "paid", "Paid"
        VOID = "void", "Void"
        UNCOLLECTIBLE = "uncollectible", "Uncollectible"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="invoices")
    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name="invoices")
    number = models.CharField(max_length=32, unique=True)
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    subtotal_cents = models.PositiveIntegerField(default=0)
    overage_cents = models.PositiveIntegerField(default=0)
    total_cents = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=3, default="usd")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    line_items = models.JSONField(default=list, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    issued_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "organization"])]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "period_start"],
                name="uniq_invoice_subscription_period_start",
            ),
        ]
