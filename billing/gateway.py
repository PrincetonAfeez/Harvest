"""Simulated payment gateway."""

import secrets
from dataclasses import dataclass


@dataclass(frozen=True)
class ChargeResult:
    success: bool
    reference: str
    error: str = ""


class PaymentGateway:
    def charge(
        self, token: str, amount_cents: int, currency: str = "usd", idempotency_key: str = ""
    ) -> ChargeResult:  # pragma: no cover
        raise NotImplementedError


class SimulatedGateway(PaymentGateway):
    def __init__(self) -> None:
        from django.conf import settings

        # Fail loudly rather than silently "charging" real customers nothing.
        if getattr(settings, "IS_PRODUCTION", False):
            raise RuntimeError(
                "SimulatedGateway must not run in production. Set HARVEST_PAYMENT_GATEWAY to a real adapter."
            )

    def charge(
        self, token: str, amount_cents: int, currency: str = "usd", idempotency_key: str = ""
    ) -> ChargeResult:
        token = token or ""
        if "declined" in token:
            return ChargeResult(False, "", "card_declined")
        if "insufficient" in token:
            return ChargeResult(False, "", "insufficient_funds")
        # Deterministic reference when an idempotency key is provided (same key → same ref).
        if idempotency_key:
            return ChargeResult(True, f"sim_{idempotency_key[:24]}")
        return ChargeResult(True, f"sim_{secrets.token_hex(8)}")


class StripeGateway(PaymentGateway):
    """Stripe Charges API adapter (PaymentIntent-compatible token/customer source).

    Requires ``HARVEST_STRIPE_SECRET_KEY``. Uses the Stripe HTTP API via urllib
    so no extra package is required. Set::

        HARVEST_PAYMENT_GATEWAY=billing.gateway.StripeGateway
        HARVEST_STRIPE_SECRET_KEY=sk_live_...
    """

    def __init__(self) -> None:
        from django.conf import settings

        self.secret_key = getattr(settings, "HARVEST_STRIPE_SECRET_KEY", "") or ""
        if not self.secret_key:
            raise RuntimeError("HARVEST_STRIPE_SECRET_KEY is required for StripeGateway.")

    def charge(
        self, token: str, amount_cents: int, currency: str = "usd", idempotency_key: str = ""
    ) -> ChargeResult:
        import json
        import urllib.error
        import urllib.parse
        import urllib.request

        if not token:
            return ChargeResult(False, "", "missing_payment_method")
        body = urllib.parse.urlencode(
            {
                "amount": str(int(amount_cents)),
                "currency": (currency or "usd").lower(),
                "source": token,
                "confirm": "true",
            }
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.secret_key}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key[:255]
        req = urllib.request.Request(
            "https://api.stripe.com/v1/charges",
            data=body,
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - Stripe API
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read().decode("utf-8"))
                message = err.get("error", {}).get("code") or err.get("error", {}).get("message") or "card_declined"
            except Exception:  # noqa: BLE001
                message = "card_declined"
            return ChargeResult(False, "", str(message)[:200])
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            return ChargeResult(False, "", f"gateway_error:{exc.__class__.__name__}")
        if data.get("paid") or data.get("status") == "succeeded":
            return ChargeResult(True, str(data.get("id") or ""), "")
        return ChargeResult(False, "", data.get("failure_code") or "card_declined")


def get_gateway() -> PaymentGateway:
    """Resolve the configured gateway. Swap HARVEST_PAYMENT_GATEWAY for a real adapter."""
    from django.conf import settings
    from django.utils.module_loading import import_string

    path = getattr(settings, "HARVEST_PAYMENT_GATEWAY", "billing.gateway.SimulatedGateway")
    return import_string(path)()
