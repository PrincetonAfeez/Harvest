# ADR-0013: SSRF Uses Resolve Once, Validate All IPs, And Connect To Pinned IP

The fetcher resolves the hostname, validates every returned IPv4 and IPv6 address, rejects private/internal/cloud-metadata ranges including IPv4-mapped IPv6, then opens the socket to a pinned validated IP while preserving Host and TLS SNI. Redirect targets repeat the same resolve-validate-pin process.
