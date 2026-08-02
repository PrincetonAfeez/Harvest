# ADR-0003: Outbound Requests Pass Through SSRF Policy

Harvest accepts arbitrary customer URLs, so outbound networking is default-deny. Unsupported schemes, private/internal IP ranges, unsafe redirects, oversize responses, and excessive hops are rejected before evidence is stored.
