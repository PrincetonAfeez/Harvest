"""Tests for fetcher pinning."""

import socket

import pytest

from fetching.fetcher import (
    PinnedHTTPConnection,
    classify_ip,
    ip_is_blocked,
    resolve_and_validate,
)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",       # IPv4-mapped loopback
        "::ffff:169.254.169.254",  # IPv4-mapped metadata
        "64:ff9b::7f00:1",         # NAT64-embedded 127.0.0.1
        "2002:7f00:1::",           # 6to4-embedded 127.0.0.0/8
    ],
)
def test_transitional_and_ipv6_addresses_blocked(address):
    assert ip_is_blocked(address)


def test_public_address_not_blocked():
    assert not ip_is_blocked("93.184.216.34")
    assert classify_ip("93.184.216.34") == "public"


def test_connection_uses_pinned_ip_not_hostname(monkeypatch):
    """DNS-rebinding defense: the socket connects to the validated pinned IP."""
    captured = {}

    class FakeSock:
        def settimeout(self, *_):
            pass

    def fake_create_connection(address, *args, **kwargs):
        captured["address"] = address
        return FakeSock()

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    conn = PinnedHTTPConnection("example.com", "93.184.216.34", port=80, timeout=5.0)
    conn.connect()
    assert captured["address"] == ("93.184.216.34", 80)


def test_resolver_blocks_when_any_record_is_private(monkeypatch):
    def fake_getaddrinfo(host, port, type=socket.SOCK_STREAM):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.5", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    from fetching.fetcher import FetchPolicyError

    with pytest.raises(FetchPolicyError):
        resolve_and_validate("example.test", 443)
