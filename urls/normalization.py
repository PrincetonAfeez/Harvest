"""URL normalization utilities."""

import hashlib
import posixpath
import secrets
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.core.exceptions import ValidationError

SUPPORTED_SCHEMES = {"http", "https"}

# Common multi-label public suffixes so registered-domain extraction does not
# treat "bbc.co.uk" as "co.uk". Falls back to tldextract when installed.
_MULTI_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "gov.uk", "ac.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "id.au",
    "co.nz", "net.nz", "org.nz", "govt.nz",
    "co.jp", "or.jp", "ne.jp", "ac.jp", "go.jp",
    "com.br", "net.br", "org.br", "gov.br",
    "co.in", "net.in", "org.in", "gen.in", "firm.in",
    "com.cn", "net.cn", "org.cn", "gov.cn",
    "co.za", "org.za", "gov.za",
    "com.sg", "com.hk", "com.mx", "com.tr", "com.ar",
}

try:  # optional, more accurate PSL-based extraction
    import tldextract as _tldextract  # noqa: F401

    _TLD_EXTRACT = _tldextract.TLDExtract(suffix_list_urls=())  # offline snapshot only
except Exception:  # pragma: no cover - fallback path
    _TLD_EXTRACT = None


@dataclass(frozen=True)
class NormalizedURL:
    original_url: str
    normalized_url: str
    scheme: str
    hostname: str
    registered_domain: str
    port: int | None
    path: str
    query_hash: str


def registered_domain_for(hostname: str) -> str:
    hostname = hostname.strip(".")
    if not hostname:
        return ""
    if _TLD_EXTRACT is not None:
        extracted = _TLD_EXTRACT(hostname)
        if extracted.domain and extracted.suffix:
            return f"{extracted.domain}.{extracted.suffix}"
    parts = hostname.split(".")
    if len(parts) <= 2:
        return hostname
    last_two = ".".join(parts[-2:])
    if last_two in _MULTI_LABEL_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return last_two


def normalize_url(raw_url: str) -> NormalizedURL:
    raw_url = raw_url.strip()
    parts = urlsplit(raw_url)
    if not parts.scheme or not parts.netloc:
        raise ValidationError("URL must include a scheme and host.")
    scheme = parts.scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ValidationError("Only http and https URLs are supported.")

    hostname = (parts.hostname or "").lower().strip(".")
    if not hostname:
        raise ValidationError("URL must include a host.")

    port = parts.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None

    path = posixpath.normpath(parts.path or "/")
    if not path.startswith("/"):
        path = f"/{path}"
    # posixpath preserves a leading "//"; collapse to a single leading slash.
    while path.startswith("//"):
        path = path[1:]
    if parts.path.endswith("/") and not path.endswith("/") and path != "/":
        path += "/"

    query_items = sorted(parse_qsl(parts.query, keep_blank_values=True))
    query = urlencode(query_items, doseq=True)
    netloc = hostname if port is None else f"{hostname}:{port}"
    normalized_url = urlunsplit((scheme, netloc, path, query, ""))
    query_hash = hashlib.sha256(query.encode("utf-8")).hexdigest() if query else ""

    return NormalizedURL(
        original_url=raw_url,
        normalized_url=normalized_url,
        scheme=scheme,
        hostname=hostname,
        registered_domain=registered_domain_for(hostname),
        port=port,
        path=path,
        query_hash=query_hash,
    )


def public_id() -> str:
    return secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
