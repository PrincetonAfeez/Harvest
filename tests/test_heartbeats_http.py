"""HTTP + service coverage for heartbeats."""
from datetime import timedelta

from django.test import Client
from django.utils import timezone

from audit.models import DomainEvent
from heartbeats.models import Heartbeat, HeartbeatEvent
from heartbeats.services import check_overdue_heartbeats, record_ping
from heartbeats.tasks import check_heartbeats


def test_ping_endpoint_ok(tenant):
    user, org, ws = tenant
    hb = Heartbeat.objects.create(
        organization=org, workspace=ws, name="cron", period_seconds=60, grace_seconds=10
    )
    resp = Client().get(f"/hb/{hb.ping_token}/")
    assert resp.status_code == 200
    assert resp.content == b"ok"
    hb.refresh_from_db()
    assert hb.last_ping_at is not None
    assert HeartbeatEvent.objects.filter(heartbeat=hb, kind=HeartbeatEvent.Kind.PING).exists()


def test_ping_endpoint_unknown_token_404(db):
    resp = Client().get("/hb/not-a-real-token/")
    assert resp.status_code == 404


def test_ping_endpoint_rate_limited(tenant, monkeypatch):
    user, org, ws = tenant
    hb = Heartbeat.objects.create(
        organization=org, workspace=ws, name="rl", period_seconds=60, grace_seconds=10
    )
    monkeypatch.setattr("heartbeats.views._PING_RATE_LIMIT", 1)
    client = Client()
    assert client.get(f"/hb/{hb.ping_token}/").status_code == 200
    resp = client.get(f"/hb/{hb.ping_token}/")
    assert resp.status_code == 429
    assert b"rate limited" in resp.content


def test_heartbeat_viewset_create(api_client):
    client, user, org, ws = api_client
    resp = client.post(
        "/api/v1/heartbeats/",
        {
            "name": "api-hb",
            "period_seconds": 120,
            "grace_seconds": 30,
            "workspace": ws.id,
        },
        format="json",
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "api-hb"
    assert data["ping_token"]
    assert data["organization"] == org.id
    hb = Heartbeat.objects.get(id=data["id"])
    assert hb.expected_by is not None


def test_record_ping_and_check_heartbeats(tenant):
    user, org, ws = tenant
    hb = Heartbeat.objects.create(
        organization=org,
        workspace=ws,
        name="svc",
        period_seconds=60,
        grace_seconds=5,
        status=Heartbeat.Status.UP,
        expected_by=timezone.now() - timedelta(seconds=1),
    )
    assert record_ping("missing-token") is None
    assert check_overdue_heartbeats() == 1
    hb.refresh_from_db()
    assert hb.status == Heartbeat.Status.DOWN
    assert DomainEvent.objects.filter(event_type="HeartbeatMissed", aggregate_id=str(hb.id)).exists()

    recovered = record_ping(hb.ping_token, source_ip="203.0.113.9")
    assert recovered is not None
    hb.refresh_from_db()
    assert hb.status == Heartbeat.Status.UP
    assert HeartbeatEvent.objects.filter(heartbeat=hb, kind=HeartbeatEvent.Kind.RECOVERED).exists()

    # Task wrapper delegates to the same service path.
    Heartbeat.objects.filter(id=hb.id).update(
        status=Heartbeat.Status.UP, expected_by=timezone.now() - timedelta(seconds=1)
    )
    assert check_heartbeats.apply().get() == 1
