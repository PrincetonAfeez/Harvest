"""Unit tests for metadata change summarization and HTML canonicalize."""
from types import SimpleNamespace

from metadata.services import _detect_changes, canonicalize_html
from metadata.summarize import _trunc, summarize_change


def test_trunc():
    assert _trunc("short") == "short"
    assert _trunc("x" * 60) == "x" * 60
    assert _trunc("x" * 61).endswith("…")
    assert len(_trunc("x" * 61)) == 60
    assert _trunc("  padded  ") == "padded"
    assert _trunc("") == ""


def test_summarize_change_each_key_and_empty_multi():
    previous = SimpleNamespace(title="Old Title " + ("y" * 80))
    new_values = {
        "title": "New Title",
        "canonical_url": "https://example.com/canonical",
        "content_type": "text/html; charset=utf-8",
    }

    assert summarize_change(previous, new_values, []) == ""

    assert 'title changed from "' in summarize_change(previous, new_values, ["title"])
    assert summarize_change(previous, new_values, ["meta_description"]) == "The page's meta description changed."
    assert "canonical URL changed" in summarize_change(previous, new_values, ["canonical"])
    assert summarize_change(previous, new_values, ["og_image"]) == "The page's Open Graph image changed."
    assert summarize_change(previous, new_values, ["content_hash"]) == "The page's page content changed."
    assert "content type changed to" in summarize_change(previous, new_values, ["content_type"])
    assert summarize_change(previous, new_values, ["unknown_field"]) == "The page's unknown_field changed."

    multi = summarize_change(previous, new_values, ["title", "og_image", "content_hash"])
    assert multi.startswith("The page changed:")
    assert "title changed" in multi
    assert "Open Graph image changed" in multi
    assert "page content changed" in multi
    assert multi.endswith(".")


def test_canonicalize_html_basic():
    html = """
    <html><head><title>Hi</title>
    <script>var x=1;</script>
    <style>.a{}</style>
    </head><body>
    Hello World posted 5 minutes ago
    csrf_token = 'abc123'
    2024-01-02T03:04:05Z
    </body></html>
    """
    out = canonicalize_html(html)
    assert "script" not in out
    assert "var x" not in out
    assert "hello world" in out
    assert "minutes ago" not in out
    assert "csrf" not in out
    assert "2024-01-02" not in out

    region = canonicalize_html(html, watched_region="<p>Only This Region</p>")
    assert region == "only this region"


def test_detect_changes():
    assert _detect_changes(None, {"content_hash": "a"}) == []

    previous = SimpleNamespace(
        content_hash="hash1",
        title="T1",
        meta_description="D1",
        canonical_url="https://a.example/",
        open_graph={"image": "https://img/1.png"},
        content_type="text/html",
    )
    same = {
        "content_hash": "hash1",
        "title": "T1",
        "meta_description": "D1",
        "canonical_url": "https://a.example/",
        "open_graph": {"image": "https://img/1.png"},
        "content_type": "text/html",
    }
    assert _detect_changes(previous, same) == []

    changed = {
        "content_hash": "hash2",
        "title": "T2",
        "meta_description": "D2",
        "canonical_url": "https://b.example/",
        "open_graph": {"image": "https://img/2.png"},
        "content_type": "text/plain",
    }
    assert _detect_changes(previous, changed) == [
        "content_hash",
        "title",
        "meta_description",
        "canonical",
        "og_image",
        "content_type",
    ]
