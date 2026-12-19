"""`tribe serve`: loopback-only HTTP, GET /usage?account=<alias>[&force=1]."""
from __future__ import annotations

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .usage import Store, compact


def make_handler(cfg, store: Store):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj):
            body = json.dumps(obj, separators=(",", ":")).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != "/usage":
                return self._send(404, {"status": "error", "error": "not_found"})
            q = parse_qs(url.query)
            mode = "force" if q.get("force", [""])[0] == "1" else "auto"
            try:
                if "account" in q:
                    acc = cfg.find(q["account"][0])
                    if acc is None:
                        return self._send(404, {"status": "error", "error": "unknown_account"})
                    c = store.state(acc, mode)
                    return self._send(200, compact(cfg, acc, c, time.time()))
                states = [(a, store.state(a, mode)) for a in cfg.accounts]
                now = time.time()
                return self._send(200, [compact(cfg, a, c, now) for a, c in states])
            except Exception as e:
                return self._send(500, {"status": "error", "error": type(e).__name__})

        def log_message(self, fmt, *a):
            sys.stderr.write("%s %s\n" % (time.strftime("%F %T"), fmt % a))

    return Handler


def cmd_serve(cfg, args: list) -> int:
    port = cfg.port
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg, Store(cfg)))
    print(f"tribe serve: http://127.0.0.1:{port}/usage", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
