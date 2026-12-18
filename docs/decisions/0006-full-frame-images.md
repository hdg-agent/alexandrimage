# ADR 0006 — Full-frame image types (taxonomy v2)

At the operator's request, 13 full-frame image types were added: posters, art_prints, abstract_art, portraits, still_life, album_covers, book_covers, cityscapes, panoramas, postcards, comic_panels, concept_art and murals. Each one is a single image per output, at ratios from 2:3 to 2:1, so a request yields 6 assets.

Their cells start empty, and the coverage sampler favours empty cells. New jobs therefore lean toward these types until the marginals rebalance. The queued jobs are cut back to 300 so the new types enter the queue right away.
