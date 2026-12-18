#!/usr/bin/env bash
# Launch the Alexandrie explorer on http://127.0.0.1:7878 (builds once), plus the local CLIP text encoder
# on 127.0.0.1:7879 that powers the "Idée" (semantic) search mode.
# ROOT=demo scripts/explorer.sh   browses the bundled demo sample instead of your own library.
set -eu
cd "$(dirname "$0")/.."
cargo build -q --release --manifest-path explorer/Cargo.toml
if ! curl -s -o /dev/null "http://127.0.0.1:7879/encode?q=ping"; then
  mkdir -p state
  setsid nohup uv run assetlib textserver > state/textserver.log 2>&1 < /dev/null &
  echo "CLIP text encoder starting (≈20 s) on 127.0.0.1:7879"
fi
exec explorer/target/release/alexandrie --root "${ROOT:-$(pwd)}" --port "${PORT:-7878}"
