# ADR 0012 — Full-frame images only

Status: accepted, 2026-11-26. Supersedes ADR 0010 for new jobs.

The operator wants a varied catalogue of complete images, each with its exact prompt, for future reuse. With `full_frame_only=1`, the sampler draws only from single-image types: 34 types × 44 styles × 32 themes, minus the incompatible combinations. Queued grid jobs were removed. Grid assets already produced stay in the library and are shown under "Éléments découpés" in the catalogue.
The coverage-driven sampling (ADR 0004) still balances type, style and theme within the full-frame set, and every image keeps its prompt in its sidecar and in the catalogue viewer.

## Incident, 2026-11-26/27
The daemon that was running had been started on 2026-11-25, before `full_frame_only` existed, so its sampler code was stale. When it topped up the queue at 09:52 UTC on 2026-11-26, it added 447 grid jobs, and 391 of them ran on 2026-11-27. Those runs produced cut-out elements instead of full images. The grid jobs left in the queue were removed. Rule: restart the supervisor after any sampler change, since `assetlib set` only changes data, not loaded code.
