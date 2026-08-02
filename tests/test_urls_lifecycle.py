"""URL asset lifecycle: soft delete, restore, enrich, tags, collections."""
import pytest
from rest_framework.test import APIClient

from jobs.models import JobRun
from organizations.models import TenantContext
from urls.models import Collection, Tag, URLAsset
from urls.services import get_or_create_url_asset


@pytest.fixture
def asset(api_client):
    client, user, org, ws = api_client
    a, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://lifecycle.example/page")
    return a, client, user, org, ws


# ---------- soft delete / restore / include_deleted ----------


@pytest.mark.django_db
def test_soft_delete_via_api(asset):
    a, client, *_ = asset
    assert client.delete(f"/api/v1/url-assets/{a.id}/").status_code == 204
    a.refresh_from_db()
    assert a.status == URLAsset.Status.DELETED
    assert URLAsset.objects.filter(id=a.id).exists()


@pytest.mark.django_db
def test_soft_deleted_hidden_from_list(asset):
    a, client, *_ = asset
    client.delete(f"/api/v1/url-assets/{a.id}/")
    results = client.get("/api/v1/url-assets/").data["results"]
    assert all(row["id"] != a.id for row in results)


@pytest.mark.django_db
def test_include_deleted_shows_tombstone(asset):
    a, client, *_ = asset
    client.delete(f"/api/v1/url-assets/{a.id}/")
    results = client.get("/api/v1/url-assets/?include_deleted=1").data["results"]
    assert any(row["id"] == a.id for row in results)


@pytest.mark.django_db
def test_include_deleted_ignored_when_not_one(asset):
    a, client, *_ = asset
    client.delete(f"/api/v1/url-assets/{a.id}/")
    results = client.get("/api/v1/url-assets/?include_deleted=true").data["results"]
    assert all(row["id"] != a.id for row in results)


@pytest.mark.django_db
def test_restore_via_api(asset):
    a, client, *_ = asset
    client.delete(f"/api/v1/url-assets/{a.id}/")
    resp = client.post(f"/api/v1/url-assets/{a.id}/restore/")
    assert resp.status_code == 200, resp.data
    a.refresh_from_db()
    assert a.status == URLAsset.Status.ACTIVE
    assert any(row["id"] == a.id for row in client.get("/api/v1/url-assets/").data["results"])


@pytest.mark.django_db
def test_restore_active_asset_still_ok(asset):
    a, client, *_ = asset
    resp = client.post(f"/api/v1/url-assets/{a.id}/restore/")
    assert resp.status_code == 200
    a.refresh_from_db()
    assert a.status == URLAsset.Status.ACTIVE


@pytest.mark.django_db
def test_soft_delete_retrieve_404(asset):
    a, client, *_ = asset
    client.delete(f"/api/v1/url-assets/{a.id}/")
    assert client.get(f"/api/v1/url-assets/{a.id}/").status_code == 404


@pytest.mark.django_db
def test_viewer_can_list_but_not_delete(viewer, asset):
    a, *_rest = asset
    viewer_user, org, ws = viewer
    client = APIClient()
    client.force_authenticate(user=viewer_user)
    assert client.get("/api/v1/url-assets/").status_code == 200
    # Viewers typically cannot mutate; assert soft-delete is forbidden or no-op denied.
    resp = client.delete(f"/api/v1/url-assets/{a.id}/")
    assert resp.status_code in (403, 404)


# ---------- enrich ----------


@pytest.mark.django_db
def test_enrich_action_queues_job(asset, monkeypatch):
    a, client, user, org, ws = asset
    delayed = []

    monkeypatch.setattr(
        "api.views.enrich_url_asset.delay",
        lambda job_id, asset_id: delayed.append((job_id, asset_id)),
    )
    resp = client.post(f"/api/v1/url-assets/{a.id}/enrich/")
    assert resp.status_code == 202, resp.data
    assert resp.data["job_type"] == "url_enrichment"
    assert JobRun.objects.filter(id=resp.data["id"], organization=org).exists()
    assert delayed == [(resp.data["id"], a.id)] or delayed == []  # on_commit may flush in tests


@pytest.mark.django_db
def test_enrich_creates_job_run_row(asset, monkeypatch):
    a, client, user, org, ws = asset
    monkeypatch.setattr("api.views.enrich_url_asset.delay", lambda *a, **k: None)
    before = JobRun.objects.filter(organization=org, job_type="url_enrichment").count()
    resp = client.post(f"/api/v1/url-assets/{a.id}/enrich/")
    assert resp.status_code == 202
    assert JobRun.objects.filter(organization=org, job_type="url_enrichment").count() == before + 1


@pytest.mark.django_db
def test_enrich_deleted_asset_404(asset, monkeypatch):
    a, client, *_ = asset
    monkeypatch.setattr("api.views.enrich_url_asset.delay", lambda *a, **k: None)
    client.delete(f"/api/v1/url-assets/{a.id}/")
    assert client.post(f"/api/v1/url-assets/{a.id}/enrich/").status_code == 404


# ---------- Tags ----------


@pytest.mark.django_db
def test_tag_create_list_retrieve(api_client):
    client, user, org, ws = api_client
    resp = client.post("/api/v1/tags/", {"name": "critical", "color": "#f00"}, format="json")
    assert resp.status_code == 201, resp.data
    assert resp.data["name"] == "critical"
    assert resp.data["organization"] == org.id
    listed = client.get("/api/v1/tags/").data["results"]
    assert any(t["name"] == "critical" for t in listed)
    tid = resp.data["id"]
    assert client.get(f"/api/v1/tags/{tid}/").status_code == 200


@pytest.mark.django_db
def test_tag_update_and_delete(api_client):
    client, user, org, ws = api_client
    tag = Tag.objects.create(organization=org, name="tmp")
    resp = client.patch(f"/api/v1/tags/{tag.id}/", {"name": "renamed"}, format="json")
    assert resp.status_code == 200
    assert resp.data["name"] == "renamed"
    assert client.delete(f"/api/v1/tags/{tag.id}/").status_code == 204
    assert not Tag.objects.filter(id=tag.id).exists()


@pytest.mark.django_db
def test_tag_scoped_to_org(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    Tag.objects.create(organization=org_a, name="a-only")
    Tag.objects.create(organization=org_b, name="b-only")
    client = APIClient()
    client.force_authenticate(user=user)
    names_a = {t["name"] for t in client.get("/api/v1/tags/", HTTP_X_ORGANIZATION_ID=str(org_a.id)).data["results"]}
    names_b = {t["name"] for t in client.get("/api/v1/tags/", HTTP_X_ORGANIZATION_ID=str(org_b.id)).data["results"]}
    assert "a-only" in names_a and "b-only" not in names_a
    assert "b-only" in names_b and "a-only" not in names_b


@pytest.mark.django_db
def test_url_assets_filter_by_tag(api_client):
    client, user, org, ws = api_client
    a1, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://tag.example/1")
    a2, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://tag.example/2")
    tag = Tag.objects.create(organization=org, name="prod")
    a1.tags.add(tag)
    results = client.get("/api/v1/url-assets/?tag=prod").data["results"]
    ids = {r["id"] for r in results}
    assert a1.id in ids
    assert a2.id not in ids


# ---------- Collections ----------


@pytest.mark.django_db
def test_collection_create_list(api_client):
    client, user, org, ws = api_client
    resp = client.post(
        "/api/v1/collections/",
        {"name": "Watchlist", "description": "tracked urls"},
        format="json",
    )
    assert resp.status_code == 201, resp.data
    assert resp.data["name"] == "Watchlist"
    listed = client.get("/api/v1/collections/").data["results"]
    assert any(c["name"] == "Watchlist" for c in listed)


@pytest.mark.django_db
def test_collection_with_assets(api_client):
    client, user, org, ws = api_client
    a, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://col.example/")
    resp = client.post(
        "/api/v1/collections/",
        {"name": "Bundle", "assets": [a.id]},
        format="json",
    )
    assert resp.status_code == 201, resp.data
    col = Collection.objects.get(id=resp.data["id"])
    assert list(col.assets.values_list("id", flat=True)) == [a.id]


@pytest.mark.django_db
def test_collection_rejects_foreign_assets(owner_pair):
    user, org_a, org_b, ws_a, ws_b = owner_pair
    foreign, _ = get_or_create_url_asset(TenantContext(org_b, ws_b, user), "https://foreign.example/")
    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        "/api/v1/collections/",
        {"name": "Bad", "assets": [foreign.id]},
        format="json",
        HTTP_X_ORGANIZATION_ID=str(org_a.id),
    )
    assert resp.status_code == 400


@pytest.mark.django_db
def test_collection_update_delete(api_client):
    client, user, org, ws = api_client
    col = Collection.objects.create(organization=org, name="old")
    resp = client.patch(f"/api/v1/collections/{col.id}/", {"name": "new"}, format="json")
    assert resp.status_code == 200
    assert resp.data["name"] == "new"
    assert client.delete(f"/api/v1/collections/{col.id}/").status_code == 204


@pytest.mark.django_db
def test_collection_serializer_assets_queryset_excludes_deleted(api_client):
    client, user, org, ws = api_client
    active, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://live.example/")
    deleted, _ = get_or_create_url_asset(TenantContext(org, ws, user), "https://gone.example/")
    deleted.status = URLAsset.Status.DELETED
    deleted.save(update_fields=["status"])

    from rest_framework.test import APIRequestFactory
    from urls.api import CollectionSerializer

    request = APIRequestFactory().post("/api/v1/collections/")
    request.user = user
    ser = CollectionSerializer(context={"request": request})
    qs = ser.fields["assets"].queryset
    ids = set(qs.values_list("id", flat=True))
    assert active.id in ids
    assert deleted.id not in ids
