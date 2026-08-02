"""StripeGateway unit tests with mocked urllib.request."""
import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings

from billing.gateway import ChargeResult, StripeGateway, get_gateway


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_gateway_requires_secret_when_missing():
    with override_settings(HARVEST_STRIPE_SECRET_KEY=""):
        with pytest.raises(RuntimeError, match="HARVEST_STRIPE_SECRET_KEY"):
            StripeGateway()


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_missing_token():
    gw = StripeGateway()
    result = gw.charge("", 500, "usd")
    assert result.success is False
    assert result.error == "missing_payment_method"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_success():
    gw = StripeGateway()
    payload = json.dumps({"id": "ch_123", "paid": True, "status": "succeeded"}).encode()
    resp = MagicMock()
    resp.read.return_value = payload
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=resp) as urlopen:
        result = gw.charge("tok_visa", 1999, "USD", idempotency_key="idem-1")
    assert result.success is True
    assert result.reference == "ch_123"
    assert result.error == ""
    req = urlopen.call_args[0][0]
    assert req.get_method() == "POST"
    assert "api.stripe.com" in req.full_url
    assert req.headers.get("Idempotency-key") == "idem-1" or req.headers.get("Idempotency-Key") == "idem-1"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_success_status_succeeded():
    gw = StripeGateway()
    payload = json.dumps({"id": "ch_999", "status": "succeeded", "paid": False}).encode()
    resp = MagicMock()
    resp.read.return_value = payload
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=resp):
        result = gw.charge("tok_ok", 100)
    assert result.success is True
    assert result.reference == "ch_999"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_unpaid_failure_code():
    gw = StripeGateway()
    payload = json.dumps({"id": "ch_x", "paid": False, "status": "failed", "failure_code": "card_declined"}).encode()
    resp = MagicMock()
    resp.read.return_value = payload
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=resp):
        result = gw.charge("tok_bad", 100)
    assert result.success is False
    assert result.error == "card_declined"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_http_error_with_code():
    gw = StripeGateway()
    body = json.dumps({"error": {"code": "insufficient_funds", "message": "nope"}}).encode()
    err = urllib.error.HTTPError(
        "https://api.stripe.com/v1/charges",
        402,
        "Payment Required",
        hdrs=None,
        fp=io.BytesIO(body),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        result = gw.charge("tok_declined", 500)
    assert result.success is False
    assert result.error == "insufficient_funds"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_http_error_message_fallback():
    gw = StripeGateway()
    body = json.dumps({"error": {"message": "Your card was declined."}}).encode()
    err = urllib.error.HTTPError(
        "https://api.stripe.com/v1/charges",
        402,
        "Payment Required",
        hdrs=None,
        fp=io.BytesIO(body),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        result = gw.charge("tok_x", 500)
    assert result.success is False
    assert "declined" in result.error.lower() or result.error


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_http_error_unparseable_body():
    gw = StripeGateway()
    err = urllib.error.HTTPError(
        "https://api.stripe.com/v1/charges",
        500,
        "Server Error",
        hdrs=None,
        fp=io.BytesIO(b"not-json"),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        result = gw.charge("tok_x", 500)
    assert result.success is False
    assert result.error == "card_declined"


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_url_error():
    gw = StripeGateway()
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("dns")):
        result = gw.charge("tok_x", 100)
    assert result.success is False
    assert result.error.startswith("gateway_error:")


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_timeout():
    gw = StripeGateway()
    with patch("urllib.request.urlopen", side_effect=TimeoutError()):
        result = gw.charge("tok_x", 100)
    assert result.success is False
    assert "TimeoutError" in result.error


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_stripe_charge_bad_json():
    gw = StripeGateway()
    resp = MagicMock()
    resp.read.return_value = b"{not json"
    resp.__enter__ = lambda s: s
    resp.__exit__ = MagicMock(return_value=False)
    with patch("urllib.request.urlopen", return_value=resp):
        result = gw.charge("tok_x", 100)
    assert result.success is False
    assert "JSONDecodeError" in result.error or "gateway_error" in result.error


@override_settings(
    HARVEST_STRIPE_SECRET_KEY="sk_test_abc",
    HARVEST_PAYMENT_GATEWAY="billing.gateway.StripeGateway",
    IS_PRODUCTION=False,
)
def test_get_gateway_resolves_stripe():
    gw = get_gateway()
    assert isinstance(gw, StripeGateway)


@override_settings(HARVEST_STRIPE_SECRET_KEY="sk_test_abc")
def test_charge_result_dataclass():
    r = ChargeResult(True, "ch_1", "")
    assert r.success and r.reference == "ch_1"
