# ADR 0008 — Storage budget

Measured on 2026-11-25 after 416 requests: about 25 MB per request (WebP raw 2.2 GB, PNG crops 3.3 GB, and git checkpoints duplicating both, 4.7 GB). At 18 requests per minute, and with no daily cap observed yet, the 194 GB free would have been used up in about 8 hours.

Decisions:
- Crops and derivatives are written as WebP (q92, alpha lossless-quality). The source is already lossy WebP, so PNG added size without adding fidelity. PNG crops written before this change stay as they are.
- Git versions code, docs, reports and the taxonomy only. `library/` binaries, index files and the catalogue are gitignored. The repository and the library are on the same disk, so committing binaries doubled usage without giving any backup. Git history was restarted to drop the duplicated blobs. The library remains fully described by its sidecars and by `state/pipeline.sqlite3`.
- The daemon checks free disk space before each request and sleeps while it is below `min_free_gb` (default 15 GB).
