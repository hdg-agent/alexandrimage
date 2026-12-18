# ADR 0003 — Calibration results and storage

Calibration used 2 requests (n=6 each), recorded on 2026-11-24 and stored in `recon/probe/`.
- The output is **WebP at 1024×1024**, 0.35 to 0.9 MB per image. n=6 is honoured. Latency is about 2.6 s. No rate-limit headers are returned and there is no generation id. `usage.cost` is 0.
- Grids: 3×3 icons were clean in 6/6 images, and the subject order was respected. In 4×4 pixel-art props, 6/6 images held 16 items. Gutter detection worked on 5/6; the 6th used a non-uniform layout, so the uniform fallback cut it and truncated cells are flagged.
- Decision: 4×4 for flat or small subjects (icons, pictograms, emojis, stickers, props, sprites, logo marks, badges, avatars, tilesets, UI), 3×3 for characters, creatures, vehicles, mascots, buildings, isometric assets, empty states and card frames, and singles for scenes, landscapes, backgrounds, banners, textures, patterns, maps and diagrams. Expected yield is about 55 primary assets per request.
- Storage: raw files keep the provider's bytes untouched (`.webp`). Re-encoding to PNG would add size and drop provider metadata (Recraft ToS §8.2). Crops are written as PNG.
- Git: the calibration images were kept out of version control (no `git-lfs`); see ADR 0008 for the storage policy.
