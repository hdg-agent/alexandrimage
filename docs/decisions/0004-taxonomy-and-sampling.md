# ADR 0004 — Taxonomy and sampling

- The coverage cell is (asset_type, style, theme): 28 × 44 × 32, of which 38,208 combinations are compatible (incompatibilities are declared in `taxonomy.yaml`). Palette, lighting, framing, detail and mood are secondary axes, sampled uniformly and tracked for entropy.
- Sampler: from 400 random compatible cells it picks the one maximising `weight / (1+n_cell)^2 / Π sqrt(1+n_axis_value)` with ±20 % jitter. Marginals stay balanced, and empty cells are preferred.
- There is no LLM prompt expansion: local templates and hand-written subject lists (12 per theme) are used. When a grid has more cells than the theme has subjects, it asks for distinct variants.
- Near-duplicates (ADR 0005) multiply the cell weight by 0.7.
