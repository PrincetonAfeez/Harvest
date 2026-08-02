"""SSRF-safe outbound HTTP fetcher."""

import hashlib
import http.client
import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from urllib.parse import urljoin, urlsplit


class FetchPolicyError(Exception):
    pass


class FetchNetworkError(Exception):
    def __init__(self, message: str, category: str = "network") -> None:
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class FetchPolicy:
    allowed_schemes: tuple[str, ...] = ("http", "https")
    redirect_hop_limit: int = 10
    connect_timeout: float = 5.0
    read_timeout: float = 10.0
    total_timeout: float = 30.0
    max_response_bytes: int = 2_000_000
    fetch_body: bool = True
    user_agent: str = "HarvestBot/1.0 (+https://example.invalid/harvest)"
    tls_verify: bool = True


@dataclass(frozen=True)
class RedirectRecord:
    source_url: str
    status_code: int
    location: str
    target_url: str
    resolved_ips: tuple[str, ...]


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int | None
    response_headers: dict[str, str]
    body: bytes
    body_preview: str
    content_type: str
    content_length: int | None
    body_hash: str
    redirect_chain: list[dict]
    dns_resolution: dict[str, list[str]]
    resolved_ip_class: str
    timing: dict[str, float]
    failure_category: str = ""
    failure_detail: str = ""


# Cloud metadata endpoints that are routable but must never be reachable.
_METADATA_ADDRESSES = {"169.254.169.254", "fd00:ec2::254", "100.100.100.200"}


def _decode_transitional(ip: ipaddress._BaseAddress) -> ipaddress._BaseAddress:
    """Unwrap IPv4-mapped, NAT64 and 6to4 IPv6 addresses to the embedded IPv4."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return ip
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    # NAT64 well-known prefix 64:ff9b::/96 embeds the IPv4 in the low 32 bits.
    packed = ip.packed
    if packed[:12] == b"\x00\x64\xff\x9b" + b"\x00" * 8:
        return ipaddress.IPv4Address(packed[12:])
    return ip


def ip_is_blocked(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    ip = _decode_transitional(ip)
    return any(
        [
            ip.is_private,
            ip.is_loopback,
            ip.is_link_local,
            ip.is_multicast,
            ip.is_reserved,
            ip.is_unspecified,
            str(ip) in _METADATA_ADDRESSES,
            str(address) in _METADATA_ADDRESSES,
        ]
    )


def classify_ip(address: str) -> str:
    ip = _decode_transitional(ipaddress.ip_address(address))
    if ip_is_blocked(address):
        return "blocked"
    return "public" if ip.is_global else "other"


def resolve_and_validate(hostname: str, port: int) -> tuple[str, ...]:
    host = (hostname or "").strip().strip("[]")
    # Decimal / hex encodings some resolvers accept (e.g. http://2130706433/) — never DNS them.
    if host.isdigit() or host.lower().startswith("0x"):
        raise FetchPolicyError(f"Non-canonical numeric host rejected: {hostname}")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        address = str(literal)
        # Reject non-canonical text forms (octal-ish dotted quads, etc.) when Python parses them.
        if host != address and hostname.strip() not in {address, f"[{address}]"}:
            raise FetchPolicyError(f"Non-canonical IP host rejected: {hostname}")
        if ip_is_blocked(address):
            raise FetchPolicyError(f"Blocked unsafe address for {hostname}: {address}")
        return (address,)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchNetworkError(f"DNS resolution failed for {hostname}.", category="dns") from exc
    addresses = tuple(dict.fromkeys(info[4][0] for info in infos))
    if not addresses:
        raise FetchNetworkError(f"DNS resolution returned no addresses for {hostname}.", category="dns")
    blocked = [addr for addr in addresses if ip_is_blocked(addr)]
    if blocked:
        raise FetchPolicyError(f"Blocked unsafe resolved address for {hostname}: {', '.join(blocked)}")
    return addresses


class PinnedHTTPConnection(HTTPConnection):
    def __init__(self, host: str, pinned_ip: str, read_timeout: float | None = None, *args, **kwargs):
        self._pinned_ip = pinned_ip
        self._read_timeout = read_timeout
        super().__init__(host, *args, **kwargs)

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._read_timeout is not None:
            self.sock.settimeout(self._read_timeout)


class PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, host: str, pinned_ip: str, tls_verify: bool = True, read_timeout: float | None = None, *args, **kwargs):
        self._pinned_ip = pinned_ip
        self._tls_verify = tls_verify
        self._read_timeout = read_timeout
        super().__init__(host, *args, **kwargs)

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        context = ssl.create_default_context()
        if not self._tls_verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        self.sock = context.wrap_socket(raw_sock, server_hostname=self.host)
        if self._read_timeout is not None:
            self.sock.settimeout(self._read_timeout)


class Fetcher:
    def fetch(self, url: str, policy: FetchPolicy | None = None) -> FetchResult:
        policy = policy or FetchPolicy()
        requested_url = url
        current_url = url
        redirect_chain: list[RedirectRecord] = []
        dns_resolution: dict[str, list[str]] = {}
        started = time.monotonic()
        deadline = started + policy.total_timeout
        headers: dict[str, str] = {}
        body = b""
        status_code: int | None = None
        final_url = current_url
        resolved_ip_class = "public"

        for _hop in range(policy.redirect_hop_limit + 1):
            if time.monotonic() > deadline:
                raise FetchNetworkError("Fetch exceeded total timeout.", category="timeout")
            parts = urlsplit(current_url)
            if parts.scheme not in policy.allowed_schemes:
                raise FetchPolicyError(f"Unsupported URL scheme: {parts.scheme}")
            hostname = parts.hostname
            if not hostname:
                raise FetchPolicyError("URL host is required.")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            resolved_ips = resolve_and_validate(hostname, port)
            dns_resolution[hostname] = list(resolved_ips)
            pinned_ip = resolved_ips[0]
            resolved_ip_class = classify_ip(pinned_ip)

            path = parts.path or "/"
            if parts.query:
                path = f"{path}?{parts.query}"
            conn_cls = PinnedHTTPSConnection if parts.scheme == "https" else PinnedHTTPConnection
            conn_kwargs = {"timeout": policy.connect_timeout, "read_timeout": policy.read_timeout}
            if conn_cls is PinnedHTTPSConnection:
                conn_kwargs["tls_verify"] = policy.tls_verify
            conn = conn_cls(hostname, pinned_ip, port=port, **conn_kwargs)
            default_port = 443 if parts.scheme == "https" else 80
            host_header = hostname if port == default_port else f"{hostname}:{port}"
            try:
                method = "GET" if policy.fetch_body else "HEAD"
                conn.request(method, path, headers={"Host": host_header, "User-Agent": policy.user_agent, "Accept": "*/*"})
                response = conn.getresponse()
                status_code = response.status
                headers = {key.lower(): value for key, value in response.getheaders()}
                if status_code in {301, 302, 303, 307, 308} and headers.get("location"):
                    target = urljoin(current_url, headers["location"])
                    redirect_chain.append(
                        RedirectRecord(current_url, status_code, headers["location"], target, resolved_ips)
                    )
                    current_url = target
                    final_url = target
                    continue
                body = self._read_capped(response, policy.max_response_bytes) if policy.fetch_body else b""
                final_url = current_url
                break
            except TimeoutError as exc:
                raise FetchNetworkError("Fetch timed out.", category="timeout") from exc
            except ssl.SSLError as exc:
                raise FetchNetworkError(f"TLS error: {exc}", category="tls_error") from exc
            except (OSError, http.client.HTTPException) as exc:
                raise FetchNetworkError(f"Network error: {exc}", category="network") from exc
            finally:
                conn.close()
        else:
            raise FetchPolicyError("Redirect hop limit exceeded.")

        elapsed = time.monotonic() - started
        body_hash = hashlib.sha256(body).hexdigest() if body else ""
        preview = body[:4096].decode("utf-8", errors="replace")
        return FetchResult(
            requested_url=requested_url,
            final_url=final_url,
            status_code=status_code,
            response_headers=headers,
            body=body,
            body_preview=preview,
            content_type=headers.get("content-type", ""),
            content_length=int(headers["content-length"]) if headers.get("content-length", "").isdigit() else None,
            body_hash=body_hash,
            redirect_chain=[record.__dict__ for record in redirect_chain],
            dns_resolution=dns_resolution,
            resolved_ip_class=resolved_ip_class,
            timing={"total": elapsed},
        )

    @staticmethod
    def _read_capped(response: HTTPResponse, max_bytes: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(min(65536, max_bytes + 1 - total))
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > max_bytes:
                raise FetchPolicyError("Response body exceeded the configured size cap.")
            chunks.append(chunk)
