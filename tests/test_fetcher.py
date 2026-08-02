"""Tests for fetcher."""

import socket

import pytest

from fetching.fetcher import FetchPolicyError, ip_is_blocked, resolve_and_validate


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1"],
)
def test_ip_policy_blocks_internal_addresses(address):
    assert ip_is_blocked(address)


def test_resolver_rejects_multi_record_with_any_private_ip(monkeypatch):
    def fake_getaddrinfo(host, port, type=socket.SOCK_STREAM):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(FetchPolicyError):
        resolve_and_validate("example.test", 443)
