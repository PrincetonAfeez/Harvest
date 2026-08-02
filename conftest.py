"""Project-root fixtures shared by tests/ and app-local test packages."""
import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from organizations.models import Membership, Organization, Workspace


def pytest_configure():
    """Run Celery tasks inline so the suite never depends on a live broker."""
    from django.conf import settings

    from harvest.celery import app

    settings.CELERY_TASK_ALWAYS_EAGER = True
    settings.CELERY_TASK_EAGER_PROPAGATES = True
    app.conf.task_always_eager = True
    app.conf.task_eager_propagates = True
    # Keep throttles enabled (so wiring is tested) but raise ceilings so the suite
    # does not trip 429s across many sequential anon API calls from one IP.
    rates = settings.REST_FRAMEWORK.setdefault("DEFAULT_THROTTLE_RATES", {})
    rates["anon"] = "10000/min"
    rates["auth_anon"] = "10000/min"
    settings.HARVEST_REDIRECT_RATE_PER_MIN = 10000


def _make_owner(prefix: str):
    User = get_user_model()
    user = User.objects.create_user(username=f"{prefix}@ex.com", email=f"{prefix}@ex.com", password="pw")
    org = Organization.objects.create(name=prefix.title(), slug=prefix.replace("_", "-")[:40])
    ws = Workspace.objects.create(organization=org, name="Main", slug="main")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.OWNER)
    return user, org, ws


@pytest.fixture
def tenant(db):
    user = get_user_model().objects.create_user(username="owner", password="password")
    organization = Organization.objects.create(name="Acme", slug="acme")
    workspace = Workspace.objects.create(organization=organization, name="Main", slug="main")
    Membership.objects.create(organization=organization, user=user, role=Membership.Role.OWNER)
    return user, organization, workspace


@pytest.fixture
def owner(db):
    return _make_owner("ownerfix")


@pytest.fixture
def owner_pair(db):
    User = get_user_model()
    user = User.objects.create_user(username="multi@ex.com", email="multi@ex.com", password="pw")
    org_a = Organization.objects.create(name="OrgA", slug="orga-shared")
    org_b = Organization.objects.create(name="OrgB", slug="orgb-shared")
    ws_a = Workspace.objects.create(organization=org_a, name="Main", slug="main")
    ws_b = Workspace.objects.create(organization=org_b, name="Main", slug="main")
    Membership.objects.create(organization=org_a, user=user, role=Membership.Role.OWNER)
    Membership.objects.create(organization=org_b, user=user, role=Membership.Role.OWNER)
    return user, org_a, org_b, ws_a, ws_b


@pytest.fixture
def api_client(owner):
    user, org, ws = owner
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user, org, ws


@pytest.fixture
def analyst(db, owner):
    User = get_user_model()
    _, org, ws = owner
    user = User.objects.create_user(username="analyst@ex.com", email="analyst@ex.com", password="pw")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.ANALYST)
    return user, org, ws


@pytest.fixture
def viewer(db, owner):
    User = get_user_model()
    _, org, ws = owner
    user = User.objects.create_user(username="viewer@ex.com", email="viewer@ex.com", password="pw")
    Membership.objects.create(organization=org, user=user, role=Membership.Role.VIEWER)
    return user, org, ws
