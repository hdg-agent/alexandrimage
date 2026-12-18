# Alexandrimage

**A zero-cost pipeline that builds a large, varied, searchable library of generated images, and a fast local explorer to browse them with their prompts.**

![The Alexandrie explorer: home page with its six rooms](docs/screenshots/home.webp)

Alexandrimage has two parts:

- **`assetlib`** (Python) generates images through [OpenRouter](https://openrouter.ai) using **only free models**, behind a hard cost guard. It samples prompts from a coverage taxonomy (type × style × theme, plus palette, lighting, framing, mood and detail), cuts grid sheets into single assets, scores and de-duplicates them with CLIP, and writes an index, a static catalogue and progress reports.
- **Alexandrie** (Rust, `explorer/`) is a local web app to explore the result: rooms, a justified gallery at true aspect ratios, word and semantic search, facets, the exact prompt of every image, visually similar images, a style × theme atlas, and a shelf of favourite prompts.

Its first run (24 to 28 November 2026) produced 20,838 images from 3,473 requests, for a total cost of **$0**. See the [run report](docs/run-report-2026-11.md).

> The explorer's interface is in French. The code, the docs and the prompts are in English.

| Gallery | Viewer |
|---|---|
| ![Gallery of the "Mondes" room](docs/screenshots/gallery.webp) | ![Viewer with the prompt, metadata and the series of six variations](docs/screenshots/viewer.webp) |

![Atlas: style × theme matrix of the "Œuvres" room](docs/screenshots/atlas.webp)

## How it works

```mermaid
flowchart LR
    S["Sampler<br/>prompts from<br/>taxonomy.yaml"] --> D["Daemon<br/>SQLite queue,<br/>pacing, quotas"]
    D --> G{{"Cost<br/>guard"}}
    G -->|"free, $0"| API["OpenRouter<br/>free image<br/>model"]
    API --> P["Slicer + CLIP<br/>cut-outs,<br/>curation"]
    P --> I[("library/<br/>index, embeddings,<br/>previews")]
    I --> E["Alexandrie<br/>explorer"]
```

The supervisor (`scripts/supervise.sh`) keeps three loops alive: the generation daemon, the slicing workers and housekeeping (curation, index, catalogue and reports every 30 minutes). Each stage reads and writes files and SQLite only, so any of them can stop and resume without losing work.

Flat assets (icons, stickers, sprites, props…) are requested as 3×3 or 4×4 sheets on a flat grey background, then cut along the empty gutters, so one request yields up to 16 assets. Scenes, posters and textures are requested as single full-frame images, six variations per prompt.

![A 4×4 sticker sheet returned by the model, and the 16 assets cut from it](docs/screenshots/grid-slicing.webp)

The design decisions are recorded as ADRs in [`docs/decisions/`](docs/decisions/). Good starting points:

- [Taxonomy and sampling](docs/decisions/0004-taxonomy-and-sampling.md): prompts are built from [`taxonomy.yaml`](taxonomy.yaml) by a coverage-driven sampler, with no LLM involved.
- [Calibration and storage](docs/decisions/0003-calibration-and-storage.md) and the [prompting guide](docs/prompting-guide.md): why grid sheets use 3×3 or 4×4 layouts with wide gutters on a flat grey background.
- [Curation](docs/decisions/0005-curation.md): CLIP alignment, near-duplicate detection and rejection rules.
- [Rust explorer](docs/decisions/0013-rust-explorer.md).
- [Model card](docs/model-card.md) and [content-boundary probes](docs/decisions/0007-content-boundary-probes.md): what the model can do, and how its content limits were tested.

## Try the explorer on the demo sample

The repository ships a small sample library in [`demo/`](demo/) (120 images with their prompts), so you can try the explorer without generating anything. You need a recent stable Rust toolchain.

```bash
cargo build --release --manifest-path explorer/Cargo.toml
explorer/target/release/alexandrie --root demo
# then open http://127.0.0.1:7878
```

Word search, facets, series and similar images work out of the box. The "Idée" (semantic) search mode also needs the local CLIP text encoder: run `uv run assetlib textserver` in another terminal, or start both with `ROOT=demo scripts/explorer.sh`.

## Generate your own library

### Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/). `uv sync` installs everything, including CPU-only PyTorch and `open_clip` (about 1 GB).
- An OpenRouter API key. A dedicated key with a $0 spending limit is a good extra safety net.
- A free image model on OpenRouter. **Free models come and go:** the one used for the first run, `recraft/recraft-v4.1-flash-v2:free`, expired on 2026-11-28. Look for a current image model whose id ends in `:free` in the [model list](https://openrouter.ai/models?output_modalities=image), then select it with `uv run assetlib set models <id>`. The guard refuses any model that is not free.
- Disk space: about 25 MB per request with grid slicing (ADR 0008).

### Set up

```bash
uv sync
mkdir -p state && install -m 600 /dev/null state/openrouter.key
$EDITOR state/openrouter.key      # paste the key; state/ is gitignored
```

To use an environment variable instead, set `ASSETLIB_USE_ENV_KEY=1` and `OPENROUTER_API_KEY`. To authenticate through a proxy, point `OPENROUTER_BASE_URL` at it.

### Run

```bash
uv run assetlib start        # detached supervisor: generation daemon, slicing workers, housekeeping every 30 min
uv run assetlib status       # throughput, quota, queue, coverage, entropy, near-duplicates, total cost
uv run assetlib pause        # or: resume
uv run assetlib stop         # graceful stop
```

The supervisor restarts the daemon after a crash, with exponential backoff. The daemon:

- spaces requests just under the per-minute limit;
- sleeps until UTC midnight when the daily quota is used up (on a daily 429, or at the configured `daily_cap`);
- resumes cleanly after a crash: each job has a stable hash, and a job with a recorded generation is never sent again;
- sleeps while free disk space is below `min_free_gb` (15 GB by default).

Nothing restarts the supervisor after a reboot: run `assetlib start` again.

Settings are stored in SQLite and changed with `uv run assetlib set <key> <value>`: `rpm`, `n_per_request`, `grid_override`, `queue_target`, `daily_cap`, `models`, `single_boost`, `full_frame_only`, `min_free_gb`.

Other commands: `assetlib index` rebuilds the index, the embeddings and the static catalogue; `assetlib report --final` writes the final report; `assetlib --help` lists them all. Set `ASSETLIB_GIT_CHECKPOINT=1` if you want housekeeping to commit the project folder every hour (local commits only, never pushed).

### The cost guard

Every request goes through a single client, and the guard has four layers (see [ADR 0002](docs/decisions/0002-cost-guard.md)):

1. **Whitelist.** A model is allowed only if its id ends in `:free` and every listed price is exactly zero. The whitelist is refreshed every hour, and a request is refused if it is stale.
2. **Inline cost.** `usage.cost` is checked on every response.
3. **Generation cost**, when the API returns a generation id.
4. **Key spend.** The key's total spend is read from `/key` and compared with its value at the first start.

```mermaid
flowchart TD
    REQ[Request ready] --> W{Model on the free whitelist,<br/>refreshed less than 1 h ago?}
    W -->|no| REF[Refuse: nothing is sent]
    W -->|yes| SEND[Send the request]
    SEND --> COST{usage.cost = 0<br/>and key spend unchanged?}
    COST -->|yes| OK[Store the images]
    COST -->|no, or unreadable| HALT[Write state/HALT and stop everything<br/>until a human deletes it]
```

The first non-zero or unreadable cost writes `state/HALT` and stops everything. Nothing restarts until a human reviews `state/incidents.jsonl` and deletes `state/HALT`.

### Library layout

All of this is generated, stays on disk and is gitignored.

```
library/raw/<job>-<i>.webp (+ .json)       provider bytes, untouched; the sidecar holds prompt, model, params, sha256, timing, licence
library/assets/<type>/<theme>/<subject>__<style>__<id>.webp (+ .json)
                                            single images and grid cut-outs; the sidecar points to the raw file and crop box
   …__transparent.webp, …__seamless.webp   derived assets ("derived": true)
library/index.json, library/index.csv      one row per asset
library/embeddings.f32                     CLIP vectors, aligned with index.json
library/catalog/                           static catalogue (open index.html, no server needed) and 640 px previews
reports/                                   progress reports, final report, contact sheets
state/                                     SQLite queue and settings, logs, locks, HALT and PAUSE flags, API key
```

To reproduce an asset, open its sidecar: it names `source_raw` and `crop_box`, and the raw sidecar holds the exact `prompt`, `model` and `params`. The model is not seeded, so sending the same request again gives a different image.

## Development

```bash
uv run pytest
uv run ruff check src tests scripts
uv run mypy
cargo test --manifest-path explorer/Cargo.toml
```

The explorer's page is embedded in the binary (`include_str!`), so rebuild after editing `explorer/src/index.html`. To reload the data without restarting: `curl -X POST localhost:7878/api/reload`.

## Licence

The code is released under the [MIT licence](LICENSE).

The sample images in `demo/` and the screenshots in `docs/screenshots/` were generated with Recraft through OpenRouter's free tier. They are **not** covered by the MIT licence: they are shared for demonstration only, under Recraft's terms for free-tier outputs (no commercial use, no use for AI training). See [ADR 0001](docs/decisions/0001-licences.md). Each provider sets its own terms for the images you generate, so check them before you reuse anything.
