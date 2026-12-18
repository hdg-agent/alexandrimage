# ADR 0011 — Hard links for full-frame assets

Full-frame types now make up about 90 % of requests. Their library asset is the raw image itself, with no crop, and it used to be re-encoded as a second WebP, roughly doubling disk use. The measured rate was about 10 GB per hour at 18 requests per minute, against 195 GB free.

Decision: an untransformed full-frame asset is now a **hard link** to `library/raw/<id>.webp`, so it takes no extra space. It keeps its own sidecar and its explicit name under `library/assets/<type>/<theme>/`. Derivatives such as `__seamless` are still written as separate files.
