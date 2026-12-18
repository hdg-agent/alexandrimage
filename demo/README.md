# Demo sample

A small library for trying the explorer without generating anything:

```bash
cargo build --release --manifest-path explorer/Cargo.toml
explorer/target/release/alexandrie --root demo
```

It holds 120 images picked from the first run (2026-11-24 to 2026-11-28): 12 series of six full-frame variations, two or three per room, and 48 elements cut from three grid sheets. Each series is one prompt sent once with `n=6`.

- `library/index.json` uses the same format as a real library, with each entry's `path` pointing to its 640 px preview so that the sample stays small. Sidecars and raw files are left out.
- `library/embeddings.f32` holds the CLIP vectors of these 120 images, in index order, so similar images work.
- `library/taxonomy.json` feeds the remix workshop.

## Licence

These images were generated with `recraft/recraft-v4.1-flash-v2:free` through OpenRouter's free tier. They are not covered by the repository's MIT licence. They are shared for demonstration only, under Recraft's terms for free-tier outputs: no commercial use and no use for AI training.
