# Prompting guide (winning templates)

All prompts are English, assembled by `assetlib.sampler.build_prompt`.

## Grid sheet (icons, props, sprites… 4×4 / characters, vehicles… 3×3)
```
A set of {k} {asset phrase}: {subject_1}, …, {subject_k}. Style: {style}. Colour palette: {palette}.
[Lighting: … Framing: … Mood: …  (non-flat types only)] {Detail}.
Layout: exactly {k} items arranged in a strict {r}x{c} grid, one item per cell, each item complete, centered and
separated by wide empty gutters, nothing touching or overlapping, on a solid flat light grey (#E6E6E6) uniform
background with no shadows on the background. No text, no letters, no watermark, no signature.
```
Why: the explicit count, the subject list (kept in row-major order), "wide empty gutters" and a named flat background colour give gutter-detectable sheets (17 of 18 calibration images cut cleanly).

## Single scene / background / banner
`{phrase}. Style … palette … lighting … framing … mood. No text…` at the type's ratio (16:9, 9:16, 2:1, 3:2, 4:3).

## Seamless texture / pattern
`… seamless tileable … flat top-down view, uniform lighting, edges wrap perfectly. Full-frame, edge to edge, no vignette, no border, no focal object, perfectly tileable.`
Seam score is checked automatically; failing tiles get an offset-blend `__seamless` derivative.

## Avoid
Text inside images is always excluded ("No text, no letters"). Neon on black uses a black background.
