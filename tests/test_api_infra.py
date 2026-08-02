"""API exception handler, tenancy header, permissions, idempotency, throttles."""

import pytest
from django.test import RequestFactory
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from api import idempotency
from api.exceptions import harvest_exception_handler
from api.permissions import OrganizationScopedPermission
from api.tenancy import request_organization
from api.throttling import ShortLinkCreationThrottle, URLSubmissionThrottle
from organizations.models import Organization


# ---------------------------------------------------------------------------
# harvest_exception_handler
# ---------------------------------------------------------------------------


def test_exception_handler_wraps_validation_error():
    factory = RequestFactory()
    request = factory.post("/api/v1/url-assets/")
    request.request_id = "req-abc"
    exc = ValidationError({"original_url": ["This field is required."]})
    response = harvest_exception_handler(exc, {"request": request})
    assert response is not None
    assert response.status_code == 400
    assert "error" in response.data
    assert response.data["error"]["code"] == "invalid"
    assert response.data["error"]["request_id"] == "req-abc"
    assert "original_url" in response.data["error"]["details"]


def test_exception_handler_uses_header_request_id():
    factory = RequestFactory()
    request = factory.post("/api/v1/x/", HTTP_X_REQUEST_ID="hdr-99")
    exc = ValidationError("bad")
    response = harvest_exception_handler(exc, {"request": request})
    assert response.data["error"]["request_id"] == "hdr-99"


def test_exception_handler_returns_none_for_unhandled():
    assert harvest_exception_handler(RuntimeError("x"), {"request": None}) is None


def test_exception_handler_string_detail():
    factory = RequestFactory()
    request = factory.get("/")
    exc = ValidationError("plain message")
    response = harvest_exception_handler(exc, {"request": request})
    assert "plain message" in response.data["error"]["message"]


# ---------------------------------------------------------------------------
# request_organization + X-Organization-Id
# ---------------------------------------------------------------------------


def test_request_organization_single_org(owner):
    user, org, ws = owner
    factory = RequestFactory()
    request = factory.get("/api/v1/url-assets/")
    request.user = user
    assert request_organization(request).id == org.id


def test_request_organization_multi_org_requires_header(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    factory = RequestFactory()
    request = factory.get("/api/v1/url-assets/")
    request.user = user
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        request_organization(request)


def test_request_organization_with_x_organization_id(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    factory = RequestFactory()
    request = factory.get("/api/v1/url-assets/", HTTP_X_ORGANIZATION_ID=str(org_b.id))
    request.user = user
    assert request_organization(request).id == org_b.id


def test_request_organization_prefers_api_key_org(owner):
    user, org, ws = owner
    other = Organization.objects.create(name="Other", slug="other-api-infra")
    factory = RequestFactory()
    request = factory.get("/api/v1/url-assets/", HTTP_X_ORGANIZATION_ID=str(other.id))
    request.user = user
    request.organization = org
    assert request_organization(request).id == org.id


def test_api_list_with_x_organization_id(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.get("/api/v1/url-assets/", HTTP_X_ORGANIZATION_ID=str(org_a.id))
    assert resp.status_code == 200
    resp_b = client.get("/api/v1/url-assets/", HTTP_X_ORGANIZATION_ID=str(org_b.id))
    assert resp_b.status_code == 200


# ---------------------------------------------------------------------------
# OrganizationScopedPermission via API
# ---------------------------------------------------------------------------


def test_org_scoped_permission_unauthenticated_forbidden():
    client = APIClient()
    assert client.get("/api/v1/url-assets/").status_code in (401, 403)


def test_org_scoped_permission_authenticated_get(api_client):
    client, user, org, ws = api_client
    assert client.get("/api/v1/url-assets/").status_code == 200


def test_org_scoped_permission_viewer_can_get(viewer):
    user, org, ws = viewer
    client = APIClient()
    client.force_authenticate(user=user)
    assert client.get("/api/v1/url-assets/").status_code == 200


def test_org_scoped_permission_viewer_cannot_post(viewer):
    user, org, ws = viewer
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/url-assets/",
        {"original_url": "https://viewer.example/"},
        format="json",
    )
    assert resp.status_code == 403


def test_org_scoped_permission_class_has_permission_safe(owner):
    user, org, ws = owner
    factory = RequestFactory()
    request = factory.get("/api/v1/url-assets/")
    request.user = user
    perm = OrganizationScopedPermission()
    assert perm.has_permission(request, view=None) is True


def test_org_scoped_permission_class_blocks_viewer_post(viewer):
    user, org, ws = viewer
    factory = RequestFactory()
    request = factory.post("/api/v1/url-assets/")
    request.user = user
    perm = OrganizationScopedPermission()
    assert perm.has_permission(request, view=None) is False


# ---------------------------------------------------------------------------
# Idempotency helpers
# ---------------------------------------------------------------------------


def _idem_request(path="/api/v1/url-assets/", data=None, method="post"):
    factory = RequestFactory()
    body = data if isinstance(data, (bytes, str)) else None
    if method == "post":
        request = factory.post(path, data=body or b'{"a":1}', content_type="application/json")
    else:
        request = factory.get(path)
    if data is not None and not isinstance(data, (bytes, str)):
        request.data = data
    return request


def test_body_hash_stable_for_same_data():
    r1 = _idem_request(data={"url": "https://a.example/", "x": 1})
    r2 = _idem_request(data={"x": 1, "url": "https://a.example/"})
    assert idempotency.body_hash(r1) == idempotency.body_hash(r2)


def test_body_hash_differs_for_different_bodies():
    r1 = _idem_request(data={"url": "https://a.example/"})
    r2 = _idem_request(data={"url": "https://b.example/"})
    assert idempotency.body_hash(r1) != idempotency.body_hash(r2)


def test_body_hash_from_raw_body():
    r = _idem_request(data=b'{"raw":true}')
    h = idempotency.body_hash(r)
    assert isinstance(h, str)
    assert len(h) == 32


def test_acquire_lock_store_release(db):
    org_id = 42
    key = "idem-test-key"
    request = _idem_request(data={"n": 1})
    assert idempotency.acquire_lock(org_id, key, request) is True
    assert idempotency.acquire_lock(org_id, key, request) is False
    idempotency.store(org_id, key, 201, {"ok": True}, request)
    cached = idempotency.get_cached(org_id, key, request)
    assert cached is not None
    assert cached["status"] == 201
    assert cached["data"] == {"ok": True}
    # store releases lock
    assert idempotency.acquire_lock(org_id, key, request) is True
    idempotency.release_lock(org_id, key, request)
    assert idempotency.acquire_lock(org_id, key, request) is True


def test_get_cached_body_mismatch(db):
    org_id = 7
    key = "mismatch-key"
    r1 = _idem_request(data={"a": 1})
    r2 = _idem_request(data={"a": 2})
    idempotency.store(org_id, key, 200, {"ok": 1}, r1)
    with pytest.raises(idempotency.IdempotencyBodyMismatch):
        idempotency.get_cached(org_id, key, r2)


def test_idempotency_key_header():
    factory = RequestFactory()
    request = factory.post("/x/", HTTP_IDEMPOTENCY_KEY="k-1")
    assert idempotency.idempotency_key(request) == "k-1"
    assert idempotency.idempotency_key(factory.post("/x/")) is None


# ---------------------------------------------------------------------------
# Throttle classes
# ---------------------------------------------------------------------------


def test_url_submission_throttle_scope():
    assert URLSubmissionThrottle.scope == "url_submission"
    assert issubclass(URLSubmissionThrottle, object)
    t = URLSubmissionThrottle()
    assert t.scope == "url_submission"


def test_shortlink_creation_throttle_scope():
    assert ShortLinkCreationThrottle.scope == "shortlink_creation"
    t = ShortLinkCreationThrottle()
    assert t.scope == "shortlink_creation"


def test_throttle_classes_exist_and_are_distinct():
    assert URLSubmissionThrottle is not ShortLinkCreationThrottle
    assert URLSubmissionThrottle.scope != ShortLinkCreationThrottle.scope
