"""Domain services for metadata."""

import hashlib
import re
from html.parser import HTMLParser

from audit.services import emit_event
from organizations.models import TenantContext
from urls.models import URLAsset

from .models import ContentSnapshot, MetadataSnapshot

VOLATILE_PATTERNS = [
    re.compile(r"\b\d+\s+(seconds?|minutes?|hours?)\s+ago\b", re.I),
    re.compile(r"\bcsrf[-_]?token\b\s*[:=]\s*['\"][^'\"]+['\"]", re.I),
    re.compile(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\b"),
]


class MetadataHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self._in_title = False
        self.meta_description = ""
        self.canonical_url = ""
        self.open_graph: dict[str, str] = {}
        self.twitter_card: dict[str, str] = {}
        self.headings: dict[str, list[str]] = {"h1": [], "h2": []}
        self._heading: str | None = None
        self.language = ""
        self.favicon_url = ""
        self.links: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key.lower(): value or "" for key, value in attrs}
        if tag == "html":
            self.language = attrs_dict.get("lang", "")
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            name = attrs_dict.get("name", "").lower()
            prop = attrs_dict.get("property", "").lower()
            content = attrs_dict.get("content", "")
            if name == "description":
                self.meta_description = content
            if prop.startswith("og:"):
                self.open_graph[prop[3:]] = content
            if name.startswith("twitter:"):
                self.twitter_card[name[8:]] = content
        if tag == "link" and attrs_dict.get("rel"):
            rel = attrs_dict["rel"].lower()
            if "canonical" in rel:
                self.canonical_url = attrs_dict.get("href", "")
            if "icon" in rel:
                self.favicon_url = attrs_dict.get("href", "")
        if tag == "a" and attrs_dict.get("href"):
            self.links.append(attrs_dict["href"])
        if tag in {"h1", "h2"}:
            self._heading = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in {"h1", "h2"}:
            self._heading = None

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title += text
        if self._heading:
            self.headings[self._heading].append(text)
        self.text_parts.append(text)


def canonicalize_html(html: str, watched_region: str = "") -> str:
    source = watched_region or html
    for pattern in VOLATILE_PATTERNS:
        source = pattern.sub("", source)
    source = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", source, flags=re.I | re.S)
    source = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", source)).strip().lower()
    return source


def _detect_changes(previous: MetadataSnapshot | None, new: dict) -> list[str]:
    if previous is None:
        return []
    changes = []
    if previous.content_hash and previous.content_hash != new["content_hash"]:
        changes.append("content_hash")
    if previous.title != new["title"]:
        changes.append("title")
    if previous.meta_description != new["meta_description"]:
        changes.append("meta_description")
    if previous.canonical_url != new["canonical_url"]:
        changes.append("canonical")
    if previous.open_graph.get("image") != new["open_graph"].get("image"):
        changes.append("og_image")
    if previous.content_type != new["content_type"]:
        changes.append("content_type")
    return changes


def extract_snapshots(
    ctx: TenantContext,
    url_asset: URLAsset,
    html: str,
    content_type: str = "text/html",
    content_length: int | None = None,
    watched_region: str = "",
) -> tuple[MetadataSnapshot, ContentSnapshot]:
    html_hash = hashlib.sha256(html.encode("utf-8")).hexdigest()
    # Idempotency: a job retry (or an unchanged re-fetch of the same bytes) must
    # not create duplicate snapshots. If the latest content snapshot already has
    # this exact raw hash, reuse it (T9).
    latest_content = ContentSnapshot.objects.filter(url_asset=url_asset).order_by("-created_at").first()
    if latest_content is not None and latest_content.html_hash == html_hash:
        latest_metadata = MetadataSnapshot.objects.filter(url_asset=url_asset).order_by("-created_at").first()
        if latest_metadata is not None:
            return latest_metadata, latest_content

    parser = MetadataHTMLParser()
    parser.feed(html)
    canonical = canonicalize_html(html, watched_region)
    canonical_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    text = " ".join(parser.text_parts)
    text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""
    heading_counts = {key: len(value) for key, value in parser.headings.items()}
    external = sum(1 for href in parser.links if href.startswith(("http://", "https://")))
    internal = len(parser.links) - external

    new_values = {
        "title": parser.title[:512],
        "meta_description": parser.meta_description,
        "canonical_url": parser.canonical_url,
        "open_graph": parser.open_graph,
        "content_type": content_type,
        "content_hash": canonical_hash,
    }
    previous = (
        MetadataSnapshot.objects.filter(url_asset=url_asset).order_by("-created_at").first()
    )
    changes = _detect_changes(previous, new_values)
    from harvest.flags import flag_enabled

    from .summarize import summarize_change

    if changes and flag_enabled("ai_summaries"):
        change_summary = summarize_change(previous, new_values, changes)
    else:
        change_summary = ""

    metadata = MetadataSnapshot.objects.create(
        organization=ctx.organization,
        workspace=url_asset.workspace,
        url_asset=url_asset,
        title=new_values["title"],
        meta_description=parser.meta_description,
        canonical_url=parser.canonical_url,
        open_graph=parser.open_graph,
        twitter_card=parser.twitter_card,
        headings=parser.headings,
        language=parser.language,
        favicon_url=parser.favicon_url,
        content_type=content_type,
        content_length=content_length if content_length is not None else len(html.encode("utf-8")),
        content_hash=canonical_hash,
        change_summary=change_summary,
    )
    content = ContentSnapshot.objects.create(
        organization=ctx.organization,
        workspace=url_asset.workspace,
        url_asset=url_asset,
        html_hash=html_hash,
        canonical_hash=canonical_hash,
        text_hash=text_hash,
        text_preview=text[:1000],
        word_count=len(text.split()),
        heading_counts=heading_counts,
        link_counts={"internal": internal, "external": external},
        extracted_links=parser.links[:500],
    )
    emit_event(ctx.organization, "MetadataExtracted", "URLAsset", url_asset.id,
               {"snapshot": metadata.id}, url_asset.workspace)
    if changes:
        emit_event(ctx.organization, "MetadataChanged", "URLAsset", url_asset.id,
                   {"changes": changes, "snapshot": metadata.id, "summary": change_summary}, url_asset.workspace)
    return metadata, content
