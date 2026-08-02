"""Minimal robots.txt parser with longest-match Allow/Disallow and Crawl-delay."""
from urllib.parse import urlsplit


class RobotsRules:
    def __init__(self, rules: list[tuple[str, bool]], crawl_delay: float | None) -> None:
        # rules: list of (path_prefix, allowed)
        self._rules = rules
        self.crawl_delay = crawl_delay

    def allowed(self, url: str, default: bool = True) -> bool:
        path = urlsplit(url).path or "/"
        best_len = -1
        decision = default
        for prefix, is_allowed in self._rules:
            if path.startswith(prefix) and len(prefix) > best_len:
                best_len = len(prefix)
                decision = is_allowed
        return decision


def parse_robots(body: str, user_agent: str = "*") -> RobotsRules:
    ua = user_agent.lower()
    groups: dict[str, dict] = {}
    current_agents: list[str] = []
    for raw in body.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field = field.strip().lower()
        value = value.strip()
        if field == "user-agent":
            current_agents = [value.lower()]
            groups.setdefault(value.lower(), {"rules": [], "delay": None})
        elif field in {"allow", "disallow"} and current_agents:
            for agent in current_agents:
                if value:
                    groups[agent]["rules"].append((value, field == "allow"))
                elif field == "disallow":
                    # "Disallow:" with empty value means allow-all
                    groups[agent]["rules"].append(("/", True))
        elif field == "crawl-delay" and current_agents:
            try:
                delay = float(value)
            except ValueError:
                delay = None
            for agent in current_agents:
                groups[agent]["delay"] = delay

    selected = groups.get(ua) or groups.get("*") or {"rules": [], "delay": None}
    return RobotsRules(selected["rules"], selected["delay"])
