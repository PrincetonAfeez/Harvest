"""Audit recording, outbox processing, and SIEM streaming."""
import json

from audit.models import AuditEvent, DomainEvent, OutboxEvent, SiemStream
from audit.services import emit_event, record_audit
from audit.tasks import process_outbox, stream_audit_to_siem


def test_record_audit(tenant):
    user, org, ws = tenant
    event = record_audit(
        org,
        "ThingCreated",
        actor=user,
        reason="test",
        target_type="Thing",
        target_id="42",
        workspace=ws,
        payload={"k": "v"},
    )
    assert event.id
    assert AuditEvent.objects.filter(id=event.id, event_type="ThingCreated", actor=user).exists()


def test_emit_event_creates_domain_and_outbox(tenant):
    user, org, ws = tenant
    event = emit_event(org, "WidgetUpdated", "Widget", 7, {"n": 1}, ws)
    assert DomainEvent.objects.filter(id=event.id, aggregate_id="7").exists()
    outbox = OutboxEvent.objects.get(event_type="WidgetUpdated", processed_at__isnull=True)
    assert outbox.payload["aggregate_type"] == "Widget"
    assert outbox.payload["aggregate_id"] == "7"
    assert outbox.payload["n"] == 1


def test_process_outbox_marks_processed(tenant):
    user, org, ws = tenant
    emit_event(org, "NoListeners", "Agg", 1, {})
    assert process_outbox() >= 1
    assert not OutboxEvent.objects.filter(event_type="NoListeners", processed_at__isnull=True).exists()


def test_stream_audit_to_siem_posts_events(tenant, monkeypatch):
    user, org, ws = tenant
    stream = SiemStream.objects.create(
        organization=org,
        name="splunk",
        endpoint_url="https://siem.example/ingest",
        is_active=True,
        last_streamed_id=0,
    )
    e1 = record_audit(org, "A", target_type="T", target_id="1")
    e2 = record_audit(org, "B", target_type="T", target_id="2")

    posted = []

    def fake_post(url, body):
        posted.append((url, body))

    # stream_audit_to_siem delivers via alerts.services._post_webhook (HTTP boundary).
    monkeypatch.setattr("alerts.services._post_webhook", fake_post)
    # Also stub urllib in case alternate call paths appear.
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unused")))

    n = stream_audit_to_siem()
    assert n == 2
    assert len(posted) == 1
    assert posted[0][0] == stream.endpoint_url
    payload = json.loads(posted[0][1].decode("utf-8"))
    assert {row["id"] for row in payload} == {e1.id, e2.id}

    stream.refresh_from_db()
    assert stream.last_streamed_id == e2.id

    # Second tick is a no-op once caught up.
    assert stream_audit_to_siem() == 0


def test_stream_audit_does_not_advance_on_failure(tenant, monkeypatch):
    user, org, ws = tenant
    stream = SiemStream.objects.create(
        organization=org, name="fail", endpoint_url="https://siem.example/fail", is_active=True
    )
    record_audit(org, "X")

    def boom(url, body):
        raise RuntimeError("down")

    monkeypatch.setattr("alerts.services._post_webhook", boom)
    assert stream_audit_to_siem() == 0
    stream.refresh_from_db()
    assert stream.last_streamed_id == 0


def test_siem_stream_viewset_create_and_list(api_client):
    client, user, org, ws = api_client
    created = client.post(
        "/api/v1/siem-streams/",
        {"name": "datadog", "endpoint_url": "https://http-intake.logs.datadoghq.com/v1/input", "is_active": True},
        format="json",
    )
    assert created.status_code == 201
    assert created.json()["organization"] == org.id
    assert created.json()["last_streamed_id"] == 0

    listed = client.get("/api/v1/siem-streams/")
    assert listed.status_code == 200
    results = listed.json()["results"] if "results" in listed.json() else listed.json()
    assert any(row["name"] == "datadog" for row in results)
