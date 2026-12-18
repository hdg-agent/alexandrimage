# ADR 0002 — Cost guard

The guard is built into `OpenRouterClient`, and it is the only code path that posts to a model. It has four layers:

1. **Whitelist.** A model is allowed only if its id ends in `:free` and every price is exactly zero, in both `/models` (both listings: the default one omits image models, so `output_modalities=image` is fetched too) and `/images/models/<id>/endpoints`. The whitelist is refreshed every hour. A request is refused if the whitelist is stale.
2. **Inline usage.** `usage.cost` is checked on each response.
3. **Generation endpoint.** `/generation?id=` is called when an id is present. The `/images` endpoint returns none, so in practice layer 4 replaces it.
4. **Key spend.** `GET /key` gives the key's total spend. Its value at the first start is stored as the baseline, and any increase above it halts.

Any non-zero or unparsable cost writes `state/HALT` and `state/incidents.jsonl`. The daemon exits with code 3, the supervisor does not restart it, and `start.sh` refuses to run. Only a human deleting `state/HALT` re-enables the pipeline.
A model that disappears from the whitelist (for example when it expires) is **not** a cost incident, since nothing was sent. The daemon sleeps and re-checks.
