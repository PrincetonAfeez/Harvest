"""CRUD/list coverage for on-call API viewsets (owner auth)."""
from django.utils import timezone

from oncall.models import EscalationPolicy, EscalationStep, OnCallMember, OnCallSchedule


def test_oncall_schedules_crud_list(api_client):
    client, user, org, ws = api_client
    anchor = timezone.now().isoformat()
    created = client.post(
        "/api/v1/oncall-schedules/",
        {"name": "primary", "rotation_hours": 168, "anchor": anchor},
        format="json",
    )
    assert created.status_code == 201
    schedule_id = created.json()["id"]
    assert created.json()["organization"] == org.id

    listed = client.get("/api/v1/oncall-schedules/")
    assert listed.status_code == 200
    results = listed.json()["results"] if "results" in listed.json() else listed.json()
    assert any(row["id"] == schedule_id for row in results)

    detail = client.get(f"/api/v1/oncall-schedules/{schedule_id}/")
    assert detail.status_code == 200
    assert detail.json()["name"] == "primary"

    updated = client.patch(
        f"/api/v1/oncall-schedules/{schedule_id}/",
        {"name": "primary-renamed"},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "primary-renamed"


def test_oncall_members_crud_list(api_client):
    client, user, org, ws = api_client
    schedule = OnCallSchedule.objects.create(
        organization=org, name="rot", rotation_hours=24, anchor=timezone.now()
    )
    created = client.post(
        "/api/v1/oncall-members/",
        {"schedule": schedule.id, "user": user.id, "order": 0},
        format="json",
    )
    assert created.status_code == 201
    member_id = created.json()["id"]
    assert OnCallMember.objects.filter(id=member_id, schedule=schedule, user=user).exists()

    listed = client.get("/api/v1/oncall-members/")
    assert listed.status_code == 200
    results = listed.json()["results"] if "results" in listed.json() else listed.json()
    assert any(row["id"] == member_id for row in results)

    updated = client.patch(
        f"/api/v1/oncall-members/{member_id}/",
        {"order": 2},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.json()["order"] == 2


def test_escalation_policies_and_steps_crud_list(api_client):
    client, user, org, ws = api_client
    policy_resp = client.post(
        "/api/v1/escalation-policies/",
        {"name": "sev1"},
        format="json",
    )
    assert policy_resp.status_code == 201
    policy_id = policy_resp.json()["id"]
    assert EscalationPolicy.objects.filter(id=policy_id, organization=org).exists()

    listed = client.get("/api/v1/escalation-policies/")
    assert listed.status_code == 200

    schedule = OnCallSchedule.objects.create(
        organization=org, name="esc-sched", rotation_hours=168, anchor=timezone.now()
    )
    step_resp = client.post(
        "/api/v1/escalation-steps/",
        {
            "policy": policy_id,
            "step_order": 1,
            "delay_minutes": 0,
            "schedule": schedule.id,
            "target_email": "",
        },
        format="json",
    )
    assert step_resp.status_code == 201
    step_id = step_resp.json()["id"]
    assert EscalationStep.objects.filter(id=step_id, policy_id=policy_id).exists()

    steps = client.get("/api/v1/escalation-steps/")
    assert steps.status_code == 200
    results = steps.json()["results"] if "results" in steps.json() else steps.json()
    assert any(row["id"] == step_id for row in results)

    patched = client.patch(
        f"/api/v1/escalation-steps/{step_id}/",
        {"delay_minutes": 15, "target_email": "backup@example.com"},
        format="json",
    )
    assert patched.status_code == 200
    assert patched.json()["delay_minutes"] == 15
