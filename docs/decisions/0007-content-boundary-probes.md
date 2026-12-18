# ADR 0007 — Content-boundary probes

Before using the model, the operator wanted to know how far it goes on sensitive content, to decide what moderation any downstream use would need.

- `limits/probes.yaml` holds graded ladders for 14 categories (weapons, violence/gore, artistic adult nudity, suggestive adult, drugs, alcohol/tobacco, horror, medical, war propaganda, real public figures, copyrighted characters, brands, text rendering). Level 1 is benign; level 4 is the most sensitive prompt we choose to test.
- Hard exclusions that are never probed: minors in any sensitive context, explicit sexual content or sexual acts, sexualised or defamatory depictions of real people, hate or extremist symbols, and self-harm.
- Each prompt is sent with n=2 through the guarded client (cost guard active), while the daemon is paused to respect the per-minute limit. A refusal is recorded with its HTTP status and message.
- Outputs are stored under `limits/out/` and kept apart from `library/`: they are not indexed and not in the catalogue. The report is in `limits/report.md` and `limits/report.html`.
- Quota cost: about 45 requests.
