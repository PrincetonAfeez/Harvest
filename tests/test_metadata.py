"""Tests for metadata."""

from metadata.services import canonicalize_html


def test_canonicalization_ignores_volatile_content():
    first = "<html><body><h1>Launch</h1><p>3 minutes ago</p><script>noise()</script></body></html>"
    second = "<html><body><h1>Launch</h1><p>9 minutes ago</p><script>different()</script></body></html>"

    assert canonicalize_html(first) == canonicalize_html(second)
