# ADR 0013 — Rust prompt/image explorer

The operator wants a dedicated application to explore images together with their prompts, with search.

- The explorer is a local web app written in Rust (axum + tower-http). It ships as one binary, and the page is embedded with `include_str!`. It binds to 127.0.0.1 only.
- Data comes from `library/index.json`, so no new store is needed. On load it builds an in-memory inverted index over prompt and tag tokens; for about 57k entries the index holds roughly 1k tokens. Search is an AND over prefix-matched words and answers in milliseconds.
- API:
  - `GET /api/search` (q, facets, view, sort, seed, offset, limit), which returns hits and facet counts;
  - `GET /api/asset/{i}`;
  - `GET /api/info`;
  - `POST /api/reload`.
  Images and thumbnails are served from `library/`.
- The default view is full-frame images, matching ADR 0012. The static `library/catalog/index.html` is kept as a server-less fallback.

## v2 (2026-12-04): design built around the collection
- **Rooms**: Affiches, Œuvres, Mondes, Couvertures & récits, Fonds & matières, and Éléments (the grid cut-outs). They group the 53 types the way someone browsing would look for them.
- **Justified gallery at true aspect ratios.** 70 % of the full-frame images are not square (2:3, 16:9, 2:1), so square crops wasted the posters and panoramas.
- **Series.** Each prompt produced 6 variations, so by default the gallery shows one image per series with a ×6 badge, and the viewer shows the whole series.
- **Prompt anatomy.** The viewer splits each prompt into style, theme, palette, lighting, framing, mood, detail and colours. Every part is clickable and filters the gallery.
- **Similar images.** CLIP vectors are exported by `assetlib index` to `library/embeddings.f32`. Brute-force cosine takes about 20 ms; results exclude the same series and keep one image per series.
- **Atlas.** A style × theme matrix per room, showing coverage and a representative image per cell.
- **Shelf.** Favourites are kept in localStorage and can be exported as a JSON list of prompts.
- The look is a dark "reading room" palette with a serif display face (system fonts only, no network). All state lives in the URL hash.

## v3 (2026-12-04, night session)
- **"Idée" search mode** (semantic search). `assetlib textserver` serves CLIP text vectors on 127.0.0.1:7879, with the same ViT-B-32 model as the image embeddings. The Rust server asks it for the query vector over a plain HTTP/1.0 socket, so no new crate is needed, then ranks the filtered set by cosine. If the encoder is down, the server falls back to word search and the UI says so.
- **640 px previews** for the 16,722 full-frame images, in `library/catalog/medium/` (721 MB, generated in parallel by `assetlib index`), so the justified gallery stays sharp. Cut-out elements keep the 256 px thumbnails, and an image falls back to its thumbnail if the preview fails to load.
- **Remix workshop.** From the viewer, every brick of the anatomy (type, subject, style, palette, lighting, framing, mood, detail) can be changed, and the prompt is rebuilt with the sampler's own template from `library/taxonomy.json`. Checked on 40 random assets: the rebuilt prompt matched the stored prompt exactly every time. The result can be copied or sent to the semantic search.
