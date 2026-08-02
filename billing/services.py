"""Domain services for billing."""

import secrets

from django.db import transaction
from django.utils import timezone

from audit.services import emit_event, record_audit
from organizations.models import Organization
from organizations.services import quota_policy_for

from .gateway import get_gateway
from .models import Invoice, PaymentMethod, Plan, Subscription
from .plans import free_plan

MAX_CHARGE_ATTEMPTS = 4
_QUOTA_FIELDS = {"max_url_assets", "max_monitors", "max_short_links", "max_daily_fetches", "max_daily_bytes"}


def _period_end(start, interval):
    days = 365 if interval == Plan.Interval.YEAR else 30
    return start + timezone.timedelta(days=days)


def apply_plan_limits(organization: Organization, plan: Plan) -> None:
    policy = quota_policy_for(organization)
    changed = []
    for field, value in plan.limits.items():
        if field in _QUOTA_FIELDS:
            setattr(policy, field, value)
            changed.append(field)
    if changed:
        policy.save(update_fields=[*changed, "updated_at"])


@transaction.atomic
def subscribe(organization: Organization, plan: Plan, seats: int = 1) -> Subscription:
    now = timezone.now()
    trialing = plan.trial_days > 0
    trial_end = now + timezone.timedelta(days=plan.trial_days) if trialing else None
    sub, _ = Subscription.objects.update_or_create(
        organization=organization,
        defaults={
            "plan": plan,
            "seats": max(1, seats),
            "status": Subscription.Status.TRIALING if trialing else Subscription.Status.ACTIVE,
            "current_period_start": now,
            "current_period_end": trial_end or _period_end(now, plan.interval),
            "trial_end": trial_end,
            "cancel_at_period_end": False,
            "canceled_at": None,
        },
    )
    apply_plan_limits(organization, plan)
    record_audit(organization, "SubscriptionStarted", target_type="Plan", target_id=plan.code)
    emit_event(organization, "SubscriptionStarted", "Subscription", sub.id, {"plan": plan.code})
    return sub


def ensure_free_subscription(organization: Organization) -> Subscription:
    existing = Subscription.objects.filter(organization=organization).first()
    if existing:
        return existing
    return subscribe(organization, free_plan())


def change_plan(organization: Organization, plan: Plan) -> Subscription:
    sub = subscribe(organization, plan)
    emit_event(organization, "PlanChanged", "Subscription", sub.id, {"plan": plan.code})
    return sub


def cancel(organization: Organization, at_period_end: bool = True) -> Subscription:
    sub = Subscription.objects.get(organization=organization)
    now = timezone.now()
    if at_period_end:
        sub.cancel_at_period_end = True
        sub.save(update_fields=["cancel_at_period_end", "updated_at"])
    else:
        sub.status = Subscription.Status.CANCELED
        sub.canceled_at = now
        sub.save(update_fields=["status", "canceled_at", "updated_at"])
    record_audit(organization, "SubscriptionCanceled", target_type="Subscription", target_id=sub.id)
    return sub


def attach_payment_method(organization: Organization, brand="visa", last4="4242", token=None) -> PaymentMethod:
    PaymentMethod.objects.filter(organization=organization).update(is_default=False)
    return PaymentMethod.objects.create(
        organization=organization, brand=brand, last4=last4,
        token=token or secrets.token_hex(16), is_default=True,
    )


def compute_overage_cents(organization: Organization, plan: Plan) -> tuple[int, list]:
    """Metered overage from today's UsageLedger vs the plan's included caps."""
    from organizations.services import _usage_today

    line_items = []
    total = 0
    for metric, unit_price in (plan.overage_prices or {}).items():
        cap = plan.limits.get(f"max_daily_{metric}") or plan.limits.get(f"max_{metric}") or 0
        used = _usage_today(organization, metric)
        over = max(0, used - cap)
        if over > 0:
            cost = over * unit_price
            total += cost
            line_items.append({"metric": metric, "over": over, "unit_cents": unit_price, "amount_cents": cost})
    return total, line_items


def issue_invoice(subscription: Subscription) -> Invoice:
    org = subscription.organization
    plan = subscription.plan
    overage_cents, overage_lines = compute_overage_cents(org, plan)
    subtotal = plan.price_cents
    line_items = [{"description": f"{plan.name} ({plan.interval})", "amount_cents": subtotal}, *overage_lines]
    invoice = Invoice.objects.create(
        organization=org,
        subscription=subscription,
        number=f"INV-{timezone.now():%Y%m}-{secrets.token_hex(4).upper()}",
        period_start=subscription.current_period_start,
        period_end=subscription.current_period_end,
        subtotal_cents=subtotal,
        overage_cents=overage_cents,
        total_cents=subtotal + overage_cents,
        currency=plan.currency,
        status=Invoice.Status.OPEN,
        line_items=line_items,
        issued_at=timezone.now(),
    )
    emit_event(org, "InvoiceIssued", "Invoice", invoice.id, {"total_cents": invoice.total_cents})
    return invoice


def _release_charging(invoice_id: int, *, error: str = "charge_interrupted") -> None:
    """Return a stuck/failed in-flight charge to OPEN (or UNCOLLECTIBLE)."""
    with transaction.atomic():
        invoice = (
            Invoice.objects.select_for_update()
            .select_related("subscription", "organization")
            .filter(pk=invoice_id, status=Invoice.Status.CHARGING)
            .first()
        )
        if invoice is None:
            return
        if invoice.attempts >= MAX_CHARGE_ATTEMPTS:
            invoice.status = Invoice.Status.UNCOLLECTIBLE
        else:
            invoice.status = Invoice.Status.OPEN
        invoice.save(update_fields=["status", "updated_at"])
        _mark_past_due(invoice)
        emit_event(
            invoice.organization,
            "InvoicePaymentFailed",
            "Invoice",
            invoice.id,
            {"error": error},
        )


def reap_stuck_charging(max_age_seconds: int = 900) -> int:
    """Reset CHARGING invoices older than ``max_age_seconds`` so dunning can retry."""
    cutoff = timezone.now() - timezone.timedelta(seconds=max_age_seconds)
    with transaction.atomic():
        stuck_ids = list(
            Invoice.objects.select_for_update(skip_locked=True)
            .filter(status=Invoice.Status.CHARGING, updated_at__lt=cutoff)
            .values_list("id", flat=True)
        )
    for invoice_id in stuck_ids:
        _release_charging(invoice_id, error="charging_reaped")
    return len(stuck_ids)


def charge_invoice(invoice: Invoice) -> bool:
    """Charge a single invoice. Gateway I/O happens OUTSIDE any long multi-row txn.

    Flow: short claim txn (OPEN→CHARGING) → gateway call with Idempotency-Key →
    finalize. Concurrent workers see CHARGING/PAID and skip the gateway.
    On gateway exception, CHARGING is released back to OPEN so dunning can retry.
    """
    claimed = False
    invoice_id = invoice.pk
    try:
        with transaction.atomic():
            invoice = (
                Invoice.objects.select_for_update()
                .select_related("subscription", "organization")
                .get(pk=invoice.pk)
            )
            if invoice.status == Invoice.Status.PAID:
                return True
            if invoice.status == Invoice.Status.CHARGING:
                return False  # another worker owns the in-flight charge
            if invoice.status not in {Invoice.Status.OPEN}:
                return False
            if invoice.total_cents == 0:
                invoice.status = Invoice.Status.PAID
                invoice.paid_at = timezone.now()
                invoice.save(update_fields=["status", "paid_at", "updated_at"])
                return True
            pm = PaymentMethod.objects.filter(organization=invoice.organization, is_default=True).first()
            invoice.attempts += 1
            if pm is None:
                invoice.save(update_fields=["attempts", "updated_at"])
                _mark_past_due(invoice)
                return False
            invoice.status = Invoice.Status.CHARGING
            invoice.save(update_fields=["status", "attempts", "updated_at"])
            claimed = True
            invoice_id = invoice.id
            token = pm.token
            amount = invoice.total_cents
            currency = invoice.currency
            idem_key = invoice.number

        # --- gateway call (no open transaction) ---
        result = get_gateway().charge(token, amount, currency, idempotency_key=idem_key)

        with transaction.atomic():
            invoice = (
                Invoice.objects.select_for_update()
                .select_related("subscription", "organization")
                .get(pk=invoice_id)
            )
            if invoice.status == Invoice.Status.PAID:
                return True
            if result.success:
                invoice.status = Invoice.Status.PAID
                invoice.paid_at = timezone.now()
                invoice.save(update_fields=["status", "paid_at", "updated_at"])
                sub = invoice.subscription
                if sub.status == Subscription.Status.PAST_DUE:
                    sub.status = Subscription.Status.ACTIVE
                    sub.save(update_fields=["status", "updated_at"])
                emit_event(
                    invoice.organization,
                    "InvoicePaid",
                    "Invoice",
                    invoice.id,
                    {"reference": result.reference},
                )
                return True
            # Return to OPEN so dunning can retry (unless max attempts).
            if invoice.attempts >= MAX_CHARGE_ATTEMPTS:
                invoice.status = Invoice.Status.UNCOLLECTIBLE
            else:
                invoice.status = Invoice.Status.OPEN
            invoice.save(update_fields=["status", "updated_at"])
            _mark_past_due(invoice)
            emit_event(
                invoice.organization,
                "InvoicePaymentFailed",
                "Invoice",
                invoice.id,
                {"error": result.error},
            )
            return False
    except Exception:
        if claimed:
            _release_charging(invoice_id, error="gateway_exception")
        raise


def _mark_past_due(invoice: Invoice) -> None:
    sub = invoice.subscription
    if sub.status in {Subscription.Status.ACTIVE, Subscription.Status.TRIALING}:
        sub.status = Subscription.Status.PAST_DUE
        sub.save(update_fields=["status", "updated_at"])


def _claim_due_subscription_ids(now) -> list[int]:
    """Short txn: lock and return due subscription PKs (skip locked)."""
    with transaction.atomic():
        due = list(
            Subscription.objects.select_for_update(skip_locked=True)
            .filter(current_period_end__lte=now)
            .exclude(status=Subscription.Status.CANCELED)
            .values_list("id", flat=True)
        )
        return due


def run_billing_cycle(now=None) -> int:
    """Issue + charge invoices for subscriptions whose period has ended; advance period.

    Each subscription is processed in its own short DB transactions around the
    gateway call so a failure for sub N cannot roll back a successful charge for sub N-1.
    """
    now = now or timezone.now()
    processed = 0
    for sub_id in _claim_due_subscription_ids(now):
        with transaction.atomic():
            sub = (
                Subscription.objects.select_for_update()
                .select_related("plan", "organization")
                .filter(pk=sub_id)
                .first()
            )
            if sub is None or sub.status == Subscription.Status.CANCELED:
                continue
            if sub.current_period_end > now:
                continue  # already advanced by a concurrent worker
            if sub.cancel_at_period_end:
                sub.status = Subscription.Status.CANCELED
                sub.canceled_at = now
                sub.save(update_fields=["status", "canceled_at", "updated_at"])
                processed += 1
                continue
            invoice = (
                Invoice.objects.filter(
                    subscription=sub,
                    period_start=sub.current_period_start,
                    period_end=sub.current_period_end,
                )
                .exclude(status=Invoice.Status.VOID)
                .first()
            )
            if invoice is None:
                invoice = issue_invoice(sub)
            invoice_pk = invoice.pk
            period_plan = sub.plan
            # end claim txn before gateway
        paid = charge_invoice(Invoice.objects.get(pk=invoice_pk))
        with transaction.atomic():
            sub = Subscription.objects.select_for_update().select_related("plan").get(pk=sub_id)
            invoice = Invoice.objects.get(pk=invoice_pk)
            if paid or invoice.total_cents == 0:
                if sub.current_period_end <= now:
                    sub.current_period_start = now
                    sub.current_period_end = _period_end(now, period_plan.interval)
                    if sub.status == Subscription.Status.TRIALING:
                        sub.status = Subscription.Status.ACTIVE
                        sub.trial_end = None
                    sub.save(
                        update_fields=[
                            "current_period_start",
                            "current_period_end",
                            "status",
                            "trial_end",
                            "updated_at",
                        ]
                    )
        processed += 1
    return processed


def retry_past_due(now=None) -> int:
    """Dunning: re-attempt open invoices for past-due subscriptions."""
    reap_stuck_charging()
    with transaction.atomic():
        open_ids = list(
            Invoice.objects.select_for_update(skip_locked=True)
            .filter(status=Invoice.Status.OPEN)
            .values_list("id", flat=True)
        )
    retried = 0
    for invoice_id in open_ids:
        charge_invoice(Invoice.objects.get(pk=invoice_id))
        retried += 1
    return retried
