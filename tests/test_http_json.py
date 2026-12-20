"""http_json must bound every request: how many bytes it reads, redirects and
compression included, and how long it takes, however slowly the bytes arrive.

Run: python3 -m unittest discover -s tests
"""

import gzip
import http.server
import threading
import time
import unittest
import urllib.error
from unittest import mock

from cli import omatrade

HUGE = 1024 * 1024 * 1024  # declared, never actually sent in full
CHUNK = b"x" * 65536
DRIP_SEC = 0.05


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, body, **headers):
        self.send_response(200)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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

    def drip(self, data):
        """Never silent for long, never done: no socket timeout ends this."""
        try:
            for byte in data:
                self.wfile.write(bytes([byte]))
                time.sleep(DRIP_SEC)
        except OSError:
            pass

    def do_GET(self):
        if self.path == "/ok":
            self.answer(b'{"ok": true}')
        elif self.path == "/encoding":
            asked = self.headers.get("Accept-Encoding", "")
            self.answer(
                gzip.compress(b'{"asked": "%s"}' % asked.encode()),
                Content_Encoding="gzip",
            )
        elif self.path == "/big":
            self.stream(200, {}, omatrade.MAX_RESPONSE_BYTES + len(CHUNK) * 4)
        elif self.path == "/bomb":
            self.answer(
                gzip.compress(b" " * (omatrade.MAX_RESPONSE_BYTES * 8)),
                Content_Encoding="gzip",
            )
        elif self.path == "/bad-gzip":
            self.answer(b"not gzip at all", Content_Encoding="gzip")
        elif self.path == "/cut-short":
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{"ok":')
        elif self.path == "/not-http":
            self.wfile.write(b"hello\r\n\r\n")
        elif self.path == "/deep":
            self.answer(b"[" * 1_000_000)
        elif self.path == "/drip-body":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            self.drip(b" " * 100_000)
        elif self.path == "/drip-headers":
            self.drip(b"HTTP/1.1 200 OK\r\nX-Slow: " + b"x" * 60_000)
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
        cls.server.daemon_threads = True
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_small_response_parses(self):
        self.assertEqual(omatrade.http_json(self.base + "/ok"), {"ok": True})

    def test_gzip_is_asked_for_and_unpacked(self):
        self.assertEqual(omatrade.http_json(self.base + "/encoding"), {"asked": "gzip"})

    def test_oversized_response_refused(self):
        with self.assertRaises(ValueError):
            omatrade.http_json(self.base + "/big")

    def test_oversized_gzip_refused_by_its_unpacked_size(self):
        with self.assertRaisesRegex(ValueError, "response over"):
            omatrade.http_json(self.base + "/bomb")

    def test_slow_drip_ends_at_the_deadline(self):
        for path in ("/drip-body", "/drip-headers"):
            with self.subTest(path=path):
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    omatrade.http_json(self.base + path, timeout=0.5)
                self.assertLess(time.monotonic() - started, 1.5)

    def test_requests_run_side_by_side(self):
        started = time.monotonic()
        waiting = [
            omatrade.start_json(self.base + "/drip-body", timeout=0.5) for _ in range(6)
        ]
        for answer in waiting:
            with self.assertRaises(TimeoutError):
                answer()
        self.assertLess(time.monotonic() - started, 1.5)

    def test_answers_are_parsed_one_at_a_time(self):
        parsed_on = []

        def loads(text):
            parsed_on.append(threading.current_thread())
            return {}

        waiting = [omatrade.start_json(self.base + "/ok") for _ in range(6)]
        with mock.patch.object(omatrade.json, "loads", loads):
            for answer in waiting:
                answer()
        self.assertEqual(parsed_on, [threading.current_thread()] * 6)

    def test_broken_responses_are_errors_callers_handle(self):
        for path in ("/bad-gzip", "/cut-short", "/not-http", "/deep"):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                omatrade.http_json(self.base + path)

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
