"""Tiny threaded HTTP server for the fixture site (app on 127.0.0.1, fake IdP on localhost)."""
from __future__ import annotations

import functools
import http.server
import socketserver
import threading
from pathlib import Path

SITE = Path(__file__).parent / "fixtures" / "site"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def log_request(self, code="-", size="-"):
        # record every request so tests can prove what a crawler did and did not touch
        self.server.requests.append((self.command, self.path.split("?")[0], str(code)))


class FixtureServer:
    def __init__(self, site: Path | None = None):
        handler = functools.partial(_Quiet, directory=str(site or SITE))
        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.httpd.requests = []
        self.requests = self.httpd.requests
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()

    def app(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"
