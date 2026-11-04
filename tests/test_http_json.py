"""http_json must bound every remote body it reads, redirects included.

Run: python3 -m unittest discover -s tests
"""

import http.server
import importlib.machinery
import importlib.util
import threading
import time
import unittest
import urllib.error
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "omatrade"
loader = importlib.machinery.SourceFileLoader("omatrade", str(BIN))
spec = importlib.util.spec_from_loader("omatrade", loader)
omatrade = importlib.util.module_from_spec(spec)
loader.exec_module(omatrade)

HUGE = 1024 * 1024 * 1024  # declared, never actually sent in full
CHUNK = b"x" * 65536


class Handler(http.server.BaseHTTPRequestHandler):
    sent = {}

    def log_message(self, *args):
        pass

    def stream(self, status, headers, total):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        sent = 0
        try:
            while sent < total:
                self.wfile.write(CHUNK)
                sent += len(CHUNK)
        except OSError:
            pass
        Handler.sent[self.path] = sent

    def do_GET(self):
        if self.path == "/ok":
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/big":
            self.stream(200, {}, omatrade.MAX_RESPONSE_BYTES + len(CHUNK) * 4)
        elif self.path.startswith("/redirect-big/"):
            code = int(self.path.rsplit("/", 1)[1])
            self.stream(code, {"Location": "/ok"}, HUGE)
        elif self.path == "/redirect-small":
            body = b"moved"
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_POST = do_GET


class HttpJsonLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_small_response_parses(self):
        self.assertEqual(omatrade.http_json(self.base + "/ok"), {"ok": True})

    def test_oversized_response_refused(self):
        with self.assertRaises(ValueError):
            omatrade.http_json(self.base + "/big")

    def test_oversized_redirect_body_never_read(self):
        for code in (301, 302, 303, 307, 308):
            for body in (None, {"q": 1}):
                with self.subTest(code=code, post=body is not None):
                    started = time.monotonic()
                    with self.assertRaises(urllib.error.HTTPError) as cm:
                        omatrade.http_json(f"{self.base}/redirect-big/{code}", body)
                    cm.exception.close()
                    self.assertEqual(cm.exception.code, code)
                    # Draining 1 GiB, or waiting out the socket timeout on it,
                    # would take far longer than this.
                    self.assertLess(time.monotonic() - started, 3)

    def test_redirect_not_followed(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            omatrade.http_json(self.base + "/redirect-small")
        cm.exception.close()
        self.assertEqual(cm.exception.code, 302)

    def test_failures_are_oserror_for_cache_fallback(self):
        with self.assertRaises(OSError) as cm:
            omatrade.http_json(self.base + "/redirect-small")
        cm.exception.close()


if __name__ == "__main__":
    unittest.main()
