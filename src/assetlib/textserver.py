"""Tiny local HTTP service that turns a text query into a CLIP vector (same model as the image embeddings).

The Rust explorer calls it for semantic search: GET http://127.0.0.1:7879/encode?q=<text> -> [512 floats].
Bound to 127.0.0.1 only. Results are cached in memory.
"""

from __future__ import annotations

import json
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .embed import Embedder

_EMB: Embedder | None = None


@lru_cache(maxsize=4096)
def encode(text: str) -> list[float]:
    assert _EMB is not None
    # CLIP was trained on captions: a light prefix helps short queries
    vec = _EMB.text([f"an image of {text}"])[0]
    return [round(float(x), 6) for x in vec]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        u = urlparse(self.path)
        if u.path != "/encode":
            self.send_error(404)
            return
        q = (parse_qs(u.query).get("q") or [""])[0].strip()[:300]
        if not q:
            self.send_error(400, "missing q")
            return
        body = json.dumps(encode(q)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # quiet
        return


def serve(port: int = 7879) -> None:
    global _EMB
    _EMB = Embedder()
    encode("warm up")
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"CLIP text encoder on http://127.0.0.1:{port}/encode", flush=True)
    srv.serve_forever()
