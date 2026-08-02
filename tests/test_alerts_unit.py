"""Unit tests for alert delivery helpers and retry path."""
import hashlib
import hmac
import json

import pytest
from django.test import override_settings
from django.utils import timezone

from alerts.models import AlertDelivery, AlertRule, NotificationChannel
from alerts.services import (
    _backoff_seconds,
    _channel_body,
    _is_suppressed,
    _parse_retry_after,
    deliver_for_event,
    retry_failed_deliveries,
    sign_payload,
)


def test_parse_retry_after():
    assert _parse_retry_after("30") == 30
    assert _parse_retry_after("99999") == 3600
    assert _parse_retry_after("") is None
    assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") is None


def test_backoff_seconds():
    assert _backoff_seconds(1) == 30
    assert _backoff_seconds(2) == 60
    assert _backoff_seconds(3) == 120
    assert _backoff_seconds(20) == 3600


def test_is_suppressed(tenant):
    user, org, ws = tenant
    rule = AlertRule.objects.create(
        organization=org, name="r", event_type="URLDown", destination="https://hooks.example/x", suppression_seconds=300
    )
    assert _is_suppressed(rule, "URLDown") is False
    AlertDelivery.objects.create(
        organization=org,
        rule=rule,
        event_type="URLDown",
        payload={},
        status=AlertDelivery.Status.SENT,
        delivered_at=timezone.now(),
    )
    assert _is_suppressed(rule, "URLDown") is True

    rule.suppression_seconds = 0
    rule.save(update_fields=["suppression_seconds"])
    assert _is_suppressed(rule, "URLDown") is False


@override_settings(SECRET_KEY="unit-test-secret", HARVEST_WEBHOOK_SIGNING_KEY="")
def test_sign_payload_hmac():
    body = b'{"a":1}'
    expected = hmac.new(b"unit-test-secret", body, hashlib.sha256).hexdigest()
    assert sign_payload(body) == expected


@override_settings(HARVEST_WEBHOOK_SIGNING_KEY="dedicated-key")
def test_sign_payload_prefers_dedicated_key():
    body = b"payload"
    expected = hmac.new(b"dedicated-key", body, hashlib.sha256).hexdigest()
    assert sign_payload(body) == expected


def test_channel_body_shapes():
    payload = {"monitor": 1}
    event = "URLDown"

    webhook = json.loads(_channel_body("webhook", event, payload))
    assert webhook == payload

    slack = json.loads(_channel_body("slack", event, payload))
    assert "text" in slack and "URLDown" in slack["text"]

    discord = json.loads(_channel_body("discord", event, payload))
    assert "content" in discord

    teams = json.loads(_channel_body("teams", event, payload))
    assert teams["@type"] == "MessageCard"

    pd = json.loads(_channel_body("pagerduty", event, payload))
    assert pd["event_action"] == "trigger"
    assert pd["payload"]["source"] == "harvest"


def test_deliver_for_event_and_retry(tenant, monkeypatch):
    user, org, ws = tenant
    channel = NotificationChannel.objects.create(
        organization=org,
        name="hook",
        kind=NotificationChannel.Kind.WEBHOOK,
        config={"url": "https://hooks.example/alert"},
    )
    rule = AlertRule.objects.create(
        organization=org,
        name="down",
        event_type="URLDown",
        channel=channel,
        suppression_seconds=0,
    )

    calls = []

    def fake_post(url, body):
        calls.append((url, body))
        if len(calls) == 1:
            raise RuntimeError("boom")

    monkeypatch.setattr("alerts.services._post_webhook", fake_post)

    sent = deliver_for_event(org, "URLDown", {"monitor": 9}, dedupe_key="evt-1")
    assert sent == 0
    delivery = AlertDelivery.objects.get(rule=rule, dedupe_key="evt-1")
    assert delivery.status == AlertDelivery.Status.FAILED
    assert delivery.next_attempt_at is not None

    # Not due yet.
    assert retry_failed_deliveries() == 0

    AlertDelivery.objects.filter(id=delivery.id).update(next_attempt_at=timezone.now() - timezone.timedelta(seconds=1))
    retried = retry_failed_deliveries()
    assert retried == 1
    delivery.refresh_from_db()
    assert delivery.status == AlertDelivery.Status.SENT
    assert len(calls) == 2
