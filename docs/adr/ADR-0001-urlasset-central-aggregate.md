# ADR-0001: URLAsset Is The Central Aggregate

Harvest models each submitted URL once as a tenant-scoped `URLAsset`. Short links, snapshots, checks, traces, feeds, sitemaps, incidents, and jobs attach to that aggregate so URL state does not fragment across subsystems.
