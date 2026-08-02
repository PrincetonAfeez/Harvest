"""Human-readable change summaries."""

def _trunc(value: str, n: int = 60) -> str:
    value = (value or "").strip()
    return value if len(value) <= n else value[: n - 1] + "…"


def summarize_change(previous, new_values: dict, changes: list[str]) -> str:
    if not changes:
        return ""
    parts = []
    for change in changes:
        if change == "title":
            parts.append(f'title changed from "{_trunc(previous.title)}" to "{_trunc(new_values["title"])}"')
        elif change == "meta_description":
            parts.append("meta description changed")
        elif change == "canonical":
            parts.append(f'canonical URL changed to "{_trunc(new_values["canonical_url"])}"')
        elif change == "og_image":
            parts.append("Open Graph image changed")
        elif change == "content_hash":
            parts.append("page content changed")
        elif change == "content_type":
            parts.append(f'content type changed to {new_values["content_type"]}')
        else:
            parts.append(f"{change} changed")
    if len(parts) == 1:
        return f"The page's {parts[0]}."
    return "The page changed: " + "; ".join(parts) + "."
