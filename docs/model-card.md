# Model card: recraft/recraft-v4.1-flash-v2:free (via OpenRouter)

| Property | Value |
|---|---|
| Endpoint | `POST /api/v1/images` (not chat/completions) |
| Input | text only (no reference images, `supports_image_reference: false`) |
| Output | WebP, 1024×1024 at 1:1 (other ratios: 2:1, 1:2, 3:2, 2:3, 4:3, 3:4, 5:4, 4:5, 16:9, 9:16, auto) |
| Images per request | `n` = 1…6 (6 used) |
| Latency | ≈2.6–4 s for n=6 |
| Price | 0 on all fields (`/models` + `/images/models/<id>/endpoints`), `usage.cost` = 0 |
| Response | `data[].b64_json` + `media_type`, `usage` (≈25k image tokens for n=6), no generation id, no rate-limit headers |
| Passthrough | `controls` (not used yet) |
| Expiry | listed as 2026-11-28 |

## Observed behaviour (calibration, ADR 0003)
- Strong prompt adherence on grid layouts: 3×3 and 4×4 grids reproduce the requested subjects in row-major order.
- Clean flat backgrounds when asked ("solid flat light grey uniform background"); slight per-image tone drift (#d0d0d0 to #f0f0f0), handled by border-median background estimation.
- Styles tested: flat vector, 16-bit pixel art (both crisp). Large stylistic range expected from Recraft (vector-oriented model).
- Occasional layout deviation in 4×4 (1 of 6: 5 columns). Detected; cut by uniform fallback with truncation flags.

## Limits
- Free-tier outputs: conservative licence: non-commercial, no AI training (ADR 0001).
- Quota (measured 2026-11-25): **about 1,000 requests per UTC day** for the account. On 2026-11-25 a daily 429 arrived at 10:02 UTC after 993 counted requests. Per-minute pacing was lowered automatically to 16.2 rpm after two 429s. No rate-limit headers are returned.
- Quota (initial note): no rate-limit headers. Per-minute pacing set at 18 rpm with no 429 so far; daily cap measured from the first daily 429 (stored as `daily_cap_observed`, see `assetlib status`).
