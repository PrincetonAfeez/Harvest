"""Hardened XML parsing for untrusted feed/sitemap bodies."""

from defusedxml.ElementTree import fromstring as _defused_fromstring

MAX_XML_BYTES = 10_000_000  # 10 MB safety cap


class MalformedXML(ValueError):
    pass


def safe_fromstring(xml_text: str, max_bytes: int = MAX_XML_BYTES):
    if xml_text is None:
        raise MalformedXML("Empty XML document.")
    encoded = xml_text.encode("utf-8", errors="replace") if isinstance(xml_text, str) else xml_text
    if len(encoded) > max_bytes:
        raise MalformedXML(f"XML document exceeds {max_bytes} byte limit.")
    try:
        return _defused_fromstring(xml_text)
    except Exception as exc:  # defusedxml raises EntitiesForbidden / ParseError subclasses
        raise MalformedXML(str(exc)) from exc
