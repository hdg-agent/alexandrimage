# ADR 0005 — Local curation

- Embeddings: open_clip ViT-B-32 `laion2b_s34b_b79k` on CPU, run every 30 minutes by housekeeping.
- Near-duplicate: cosine similarity above 0.95 against an existing asset in the same cell sets `near_duplicate` and multiplies the cell weight by 0.7.
- Alignment: CLIP cosine between the image and "<asset type> of <subject>", for each subject in the job. The argmax becomes the asset's `subject` tag. A cosine below 0.18 adds the `low_alignment` flag.
- Rejection: an empty cell (foreground below 0.4 %), a truncated cell (uniform-cut fallback), or a crop smaller than 48 px. Rejected assets are kept, never deleted.
- No aesthetic predictor is used, because it would mean an extra model download for limited benefit.
