# ADR-0016: Change Detection Canonicalizes Before Hashing

Metadata and content snapshots compute comparison hashes from canonicalized meaningful content, not raw bytes. Volatile timestamps, script/style blocks, whitespace churn, and known token patterns are stripped before hashing.
