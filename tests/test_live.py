"""The page's view of a running subnet: read from one configured address, checked value by value, and honest when there is none."""

import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from crucible import live
from crucible.server import BadRequest, make_server

GOOD = {"v": 1, "network": "test", "netuid": 7, "at": 1000, "block": 100, "tempo": 360, "burn_uid": 0,
        "neurons": [{"uid": 1, "hotkey": "5Alice", "label": "finder", "stake": 0.0, "incentive": 0.5, "dividends": 0.0, "permit": False,
                     "updated": 6, "weights": {"0": 1.0}}],
        "validators": [{"name": "val1", "block": 90, "weights": {"1": 0.3, "0": 0.7},
                        "claims": [{"hotkey": "5Alice", "block": 80, "state": "finding"}]}]}


class LiveTest(unittest.TestCase):
    def setUp(self):
        live.forget()
        self.addCleanup(live.forget)
        test = self
        self.body, self.asked = json.dumps(GOOD).encode(), 0

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                test.asked += 1
                self.send_response(200 if self.path == "/status.json" else 404)
                self.end_headers()
                self.wfile.write(test.body)

            def log_message(self, *a):
                pass
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.url = f"http://127.0.0.1:{httpd.server_address[1]}"

    def ask(self, url=None):
        with mock.patch.dict("os.environ", {"CRUCIBLE_LIVE_URL": self.url if url is None else url}):
            return live.live_payload()

    def refused(self, status, url=None):
        with self.assertRaises(BadRequest) as e:
            self.ask(url)
        self.assertEqual(e.exception.status, status)
        return str(e.exception)

    def test_a_good_state_is_passed_on_with_its_address(self):
        with mock.patch("time.time", return_value=1030.0):
            self.assertEqual(self.ask(), {**GOOD, "source": self.url, "age": 30})      # by this machine's clock, not the visitor's

    def test_many_visitors_are_one_request(self):
        for _ in range(5):
            self.ask()
        self.assertEqual(self.asked, 1)

    def test_a_slow_server_holds_one_visitor_and_the_rest_get_the_last_state(self):
        self.ask()
        started, release = threading.Event(), threading.Event()

        def slow(url):
            started.set()
            release.wait(10)
        with mock.patch.object(live, "FRESH", -1.0), mock.patch.object(live, "_read", slow), mock.patch.dict("os.environ", {"CRUCIBLE_LIVE_URL": self.url}):
            def first():
                with self.assertRaises(BadRequest):
                    live.live_payload()
            t = threading.Thread(target=first)
            t.start()
            self.addCleanup(t.join)
            self.addCleanup(release.set)
            self.assertTrue(started.wait(5))
            begin = time.monotonic()
            self.assertEqual(live.live_payload()["netuid"], 7)
            self.assertLess(time.monotonic() - begin, 1)
            live.forget()                           # nothing to show yet: wait a moment, then say so
            with mock.patch.object(live, "JOIN", 0.1), self.assertRaises(BadRequest) as e:
                live.live_payload()
            self.assertEqual(e.exception.status, 502)
            self.assertLess(time.monotonic() - begin, 3)
            release.set()
            t.join()

    def test_visitors_who_come_together_share_the_first_read(self):
        read, got = live._read, []

        def slow(url):
            time.sleep(0.2)
            return read(url)
        with mock.patch.object(live, "_read", slow), mock.patch.dict("os.environ", {"CRUCIBLE_LIVE_URL": self.url}):
            threads = [threading.Thread(target=lambda: got.append(live.live_payload()["netuid"])) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual((got, self.asked), ([7] * 5, 1))

    def test_failures_are_remembered_too(self):
        self.body = b"{"
        for _ in range(3):
            self.refused(502)
        self.assertEqual(self.asked, 1)

    def test_a_server_that_does_not_speak_http_is_a_failure_like_any_other(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def answer():
            c, _ = listener.accept()
            c.recv(1000)
            c.sendall(b"garbage\r\n\r\n")
            c.close()
        threading.Thread(target=answer, daemon=True).start()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        self.refused(502, url)
        self.refused(502, url)      # remembered: nobody accepts a second time
        self.refused(502, "http://127.0.0.1:8x")

    def test_slow_headers_do_not_hold_the_page(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def drip():
            c, _ = listener.accept()
            try:
                c.sendall(b"HTTP/1.0 200 OK\r\n")
                for _ in range(60):
                    c.sendall(b"X: y\r\n")
                    time.sleep(0.1)
            except OSError:
                pass
        threading.Thread(target=drip, daemon=True).start()
        start = time.monotonic()
        with mock.patch.object(live, "WAIT", 0.6):
            self.refused(502, f"http://127.0.0.1:{listener.getsockname()[1]}")
        self.assertLess(time.monotonic() - start, 3)

    def test_a_redirect_is_not_followed(self):
        test = self

        class Away(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(302)
                self.send_header("Location", test.url + "/status.json")
                self.end_headers()

            def log_message(self, *a):
                pass
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Away)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.refused(502, f"http://127.0.0.1:{httpd.server_address[1]}")
        self.assertEqual(self.asked, 0)

    def test_nothing_configured_is_said(self):
        self.assertIn("not connected", self.refused(404, ""))
        self.assertIn("not connected", self.refused(404, "file:///etc/passwd"))

    def test_an_address_that_is_down_does_not_leak_details(self):
        self.assertEqual(self.refused(502, "http://127.0.0.1:1"), "the subnet's server did not answer")

    def test_anything_unexpected_is_refused(self):
        def bad(change):
            d = json.loads(json.dumps(GOOD))
            change(d)
            return d
        for change in (lambda d: d.update(v=2), lambda d: d.update(netuid="7"), lambda d: d.update(at=True), lambda d: d.update(neurons={}),
                       lambda d: d["neurons"][0].update(incentive="1"), lambda d: d["neurons"][0].update(incentive=float("nan")),
                       lambda d: d["neurons"][0].update(label="<b>"), lambda d: d["neurons"][0].update(weights={"x": 1.0}),
                       lambda d: d["validators"][0].update(claims=[{"hotkey": "5Alice", "block": 1, "state": "<i>"}]),
                       lambda d: d["validators"][0].pop("weights"), lambda d: d.update(neurons=d["neurons"] * 300)):
            live.forget()
            self.body = json.dumps(bad(change)).encode()
            self.refused(502)
        live.forget()
        self.body = b" " * (live.MAX_STATUS + 1)
        self.refused(502)

    def test_unknown_fields_are_dropped(self):
        self.body = json.dumps({**GOOD, "extra": "x"}).encode()
        self.assertNotIn("extra", self.ask())

    def test_the_local_page_has_the_address(self):
        httpd = make_server(port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        with mock.patch.dict("os.environ", {"CRUCIBLE_LIVE_URL": self.url}):
            with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/live", timeout=5) as r:
                self.assertEqual(json.loads(r.read())["netuid"], 7)
            live.forget()
        with mock.patch.dict("os.environ", {"CRUCIBLE_LIVE_URL": ""}), self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/live", timeout=5)
        self.assertEqual(e.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
