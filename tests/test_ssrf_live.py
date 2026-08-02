"""Live-socket exercise of the SSRF-safe fetcher against a real HTTP server."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fetching import fetcher as fetcher_mod
from fetching.fetcher import Fetcher, FetchNetworkError, FetchPolicy, FetchPolicyError, ip_is_blocked


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _body(self, code, body=b"", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if body and "Content-Length" not in (headers or {}):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/ok":
            self._body(200, b"hello world", {"Content-Type": "text/html"})
        elif self.path == "/big":
            self._body(200, b"A" * (3 * 1024 * 1024), {"Content-Type": "text/html"})
        elif self.path == "/slow":
            time.sleep(3)
            self._body(200, b"late", {"Content-Type": "text/html"})
        elif self.path == "/redirect-internal":
            self._body(302, b"", {"Location": "http://169.254.169.254/latest/meta-data/"})
        elif self.path == "/redirect-ok":
            self._body(302, b"", {"Location": "/ok"})
        elif self.path == "/loop":
            self._body(302, b"", {"Location": "/loop"})
        else:
            self._body(404, b"nope")


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    host, port = httpd.server_address
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()


@pytest.fixture
def allow_loopback(monkeypatch):
    """Treat 127.0.0.1 as public but keep blocking metadata/private ranges."""
    def fake_block(address: str) -> bool:
        if address == "127.0.0.1":
            return False
        return ip_is_blocked(address)

    monkeypatch.setattr(fetcher_mod, "ip_is_blocked", fake_block)


def test_real_fetch_ok(server, allow_loopback):
    result = Fetcher().fetch(f"{server}/ok")
    assert result.status_code == 200
    assert result.body == b"hello world"
    assert result.content_type.startswith("text/html")
    assert result.body_hash  # sha256 computed over the real body


def test_streaming_size_cap_enforced(server, allow_loopback):
    with pytest.raises(FetchPolicyError, match="size cap"):
        Fetcher().fetch(f"{server}/big", FetchPolicy(max_response_bytes=1_000_000))


def test_read_timeout_enforced(server, allow_loopback):
    with pytest.raises(FetchNetworkError) as exc:
        Fetcher().fetch(f"{server}/slow", FetchPolicy(read_timeout=1.0, total_timeout=2.0))
    assert exc.value.category == "timeout"


def test_redirect_following_real(server, allow_loopback):
    result = Fetcher().fetch(f"{server}/redirect-ok")
    assert result.status_code == 200
    assert result.final_url.endswith("/ok")
    assert len(result.redirect_chain) == 1


def test_redirect_to_internal_blocked_at_hop(server, allow_loopback):
    # First hop is served from the real server; the redirect target (metadata IP)
    # must be re-validated and blocked before any connection is made to it.
    with pytest.raises(FetchPolicyError, match="Blocked unsafe"):
        Fetcher().fetch(f"{server}/redirect-internal")


def test_loopback_blocked_by_default(server):
    # No allow_loopback patch: real resolution must reject 127.0.0.1.
    with pytest.raises(FetchPolicyError, match="Blocked unsafe"):
        Fetcher().fetch(f"{server}/ok")


def test_redirect_loop_hits_hop_limit(server, allow_loopback):
    with pytest.raises(FetchPolicyError, match="hop limit"):
        Fetcher().fetch(f"{server}/loop", FetchPolicy(redirect_hop_limit=3))
