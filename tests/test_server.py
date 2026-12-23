"""The local web server: one test per guard. It must be safe to leave running on a developer machine."""

import contextlib
import http.client
import io
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from crucible import server


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(port=0)
        cls.port = cls.httpd.server_address[1]
        cls.host = f"127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": self.host}
        h.update(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            if v is not None:
                conn.putheader(k, v)
        if body is not None and "Content-Length" not in h:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, dict(res.getheaders()), data

    def post(self, payload, **headers):
        return self.req("POST", "/api/run", payload, headers)

    # --- what is served -------------------------------------------------------------------
    def test_serves_the_page_and_its_two_assets(self):
        for path, ctype in (("/", "text/html"), ("/app.js", "text/javascript"), ("/app.css", "text/css"),
                            ("/favicon.svg", "image/svg+xml")):
            status, h, body = self.req("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(h["Content-Type"].startswith(ctype), path)
            self.assertGreater(len(body), 100)

    def test_file_allowlist(self):
        for path in ("/index.html", "/server.py", "/../crucible/server.py", "/%2e%2e/scenario.toml",
                     "/web/app.js", "/examples/weak_subnet/scoring.py", "/app.js/", "//app.js"):
            self.assertEqual(self.req("GET", path)[0], 404, path)

    def test_security_headers_on_every_response(self):
        for method, path in (("GET", "/"), ("GET", "/nope"), ("PUT", "/"), ("GET", "/api/examples")):
            _, h, _ = self.req(method, path)
            csp = h["Content-Security-Policy"]
            self.assertIn("default-src 'none'", csp)
            self.assertIn("script-src 'self'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertNotIn("unsafe", csp)
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
            self.assertEqual(h["Cache-Control"], "no-store")
            self.assertEqual(h["Referrer-Policy"], "no-referrer")

    # --- request guards -------------------------------------------------------------------
    def test_host_check_blocks_dns_rebinding(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1:1", None):
            self.assertEqual(self.req("GET", "/", headers={"Host": host})[0], 403, host)
        self.assertEqual(self.req("GET", "/", headers={"Host": f"localhost:{self.port}"})[0], 200)

    def test_only_the_exact_loopback_host_and_port_are_accepted(self):
        p = self.port
        near_misses = (f"127.0.0.1:{p + 1}", f"127.0.0.1:{p - 1}", "127.0.0.1", "localhost", f"127.0.0.1.:{p}",
                       f"localhost.:{p}", f"LOCALHOST:{p}", f"[::1]:{p}", f"127.0.0.2:{p}", f"0.0.0.0:{p}",
                       f"127.0.0.1:{p} ", f"127.0.0.1:0{p}", f"x.127.0.0.1:{p}")
        for host in near_misses:
            self.assertEqual(self.req("GET", "/", headers={"Host": host})[0], 403, host)
        for origin in (f"http://127.0.0.1:{p + 1}", f"https://127.0.0.1:{p}", f"http://localhost.:{p}", "null"):
            self.assertEqual(self.req("GET", "/", headers={"Host": self.host, "Origin": origin})[0], 403, origin)

    def test_origin_check(self):
        ok = {"example": "weak_subnet"}
        self.assertEqual(self.post(ok, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.post(ok, Origin=f"http://127.0.0.1:{self.port}.evil.example")[0], 403)
        self.assertEqual(self.post(ok, Origin="null")[0], 403)
        self.assertEqual(self.post(ok, **{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("GET", "/api/examples", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.post(ok, Origin=f"http://127.0.0.1:{self.port}")[0], 200)

    def test_page_opens_from_a_link_but_api_stays_same_origin(self):
        cross = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        for path in ("/", "/app.js", "/app.css"):
            self.assertEqual(self.req("GET", path, headers=cross)[0], 200, path)
        self.assertEqual(self.req("GET", "/api/examples", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("GET", "/api/examples", headers={"Sec-Fetch-Site": "same-site"})[0], 403)

    def test_method_allowlist(self):
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "TRACE"):
            status, h, _ = self.req(method, "/")
            self.assertEqual(status, 405, method)
            self.assertEqual(h.get("Allow"), "GET, POST")
        self.assertEqual(self.req("POST", "/", {"example": "weak_subnet"})[0], 404)
        self.assertEqual(self.req("GET", "/api/run")[0], 405)

    def test_json_only_posts(self):
        body = json.dumps({"example": "weak_subnet"}).encode()
        for ctype in ("text/plain", "application/x-www-form-urlencoded", None):
            self.assertEqual(self.post(body, **{"Content-Type": ctype})[0], 415, ctype)

    def test_request_size_cap(self):
        big = json.dumps({"example": "weak_subnet", "pad": "x" * 5000}).encode()
        self.assertEqual(self.post(big, **{"Content-Type": "application/json"})[0], 413)
        self.assertEqual(self.post(b"{}", **{"Content-Type": "application/json", "Content-Length": "99999"})[0], 413)

    def test_content_length_required_and_numeric(self):
        for value in (None, "abc", "-1"):
            self.assertEqual(self.post(b"{}", **{"Content-Type": "application/json", "Content-Length": value})[0],
                             411 if value is None else 400, value)

    def test_parameter_shape(self):
        bad = [
            b"not json",
            [],
            {},
            {"example": "../weak_subnet"},
            {"example": "weak_subnet/../hardened_subnet"},  # resolves to a real scenario: must still be refused
            {"example": "hardened_subnet/"},
            {"example": "weak_subnet", "extra": 1},
            {"example": "weak_subnet", "set": []},
            {"example": "weak_subnet", "set": {"run.scoring": "x.py:f"}},
            {"example": "weak_subnet", "set": {"colluder.kind": "honest"}},
            {"example": "weak_subnet", "set": {"yuma.kappa": 2}},
            {"example": "weak_subnet", "set": {"yuma.kappa": "0.5"}},
            {"example": "weak_subnet", "set": {"run.seed": True}},
            {"example": "weak_subnet", "set": {"run.epochs": 2.5}},
            {"example": "weak_subnet", "set": {"run.epochs": 100000}},
            {"example": "weak_subnet", "set": {"colluder.stake": float("nan")}},
        ]
        for payload in bad:
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            status, _, data = self.post(body, **{"Content-Type": "application/json"})
            self.assertEqual(status, 400, payload)
            self.assertIn("error", json.loads(data))

    def test_response_size_cap(self):
        old = server.MAX_RESPONSE
        server.MAX_RESPONSE = 100
        try:
            status, _, data = self.post({"example": "weak_subnet"})
        finally:
            server.MAX_RESPONSE = old
        self.assertEqual(status, 500)
        self.assertNotIn(b"copycat", data)

    def test_errors_do_not_leak_paths(self):
        _, _, data = self.post({"example": "weak_subnet", "set": {"nobody.stake": 5}})
        self.assertNotRegex(data.decode(), r"[A-Za-z]:\\|/home/|/Users/|\.py")

    def test_only_loopback_binds(self):
        for host in ("0.0.0.0", "::", "192.168.1.5", "example.com"):
            with self.assertRaises(ValueError):
                server.make_server(host=host, port=0)

    # --- hardening from the security review -----------------------------------------------
    def test_missing_examples_do_not_leak_the_install_path(self):
        import tempfile
        from pathlib import Path
        old = server.ROOT
        with tempfile.TemporaryDirectory() as d:
            server.ROOT = Path(d)
            try:
                status, _, data = self.post({"example": "weak_subnet"})
            finally:
                server.ROOT = old
        self.assertEqual(status, 500)
        self.assertNotIn(Path(d).name, data.decode())
        self.assertNotRegex(data.decode(), r"[A-Za-z]:\\\\|/tmp|/home/|/Users/")

    def test_port_cannot_be_shared(self):
        import socket
        self.assertFalse(self.httpd.allow_reuse_address)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                s.bind(("127.0.0.1", self.port))
        finally:
            s.close()

    def test_idle_connections_time_out(self):
        import socket
        import time
        self.assertTrue(0 < server.Handler.timeout <= 30)
        old = server.Handler.timeout
        server.Handler.timeout = 0.5
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall(f"POST /api/run HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n"
                      "Content-Length: 100\r\n\r\n{}".encode())
            t0 = time.monotonic()
            while s.recv(4096):
                pass
            self.assertLess(time.monotonic() - t0, 4)
            s.close()
        finally:
            server.Handler.timeout = old

    def test_a_client_that_trickles_its_request_is_cut_off(self):
        # Each byte arrives well inside the idle timeout, so only a deadline for the whole request stops it.
        import socket
        import time
        old = server.REQUEST_SECONDS
        server.REQUEST_SECONDS = 1.0
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            s.sendall(f"GET / HTTP/1.1\r\nHost: {self.host}\r\n".encode())
            t0, closed = time.monotonic(), False
            while time.monotonic() - t0 < 6 and not closed:
                try:
                    s.sendall(b"X-Slow: 1\r\n")
                    s.settimeout(0.3)
                    closed = s.recv(4096) == b""
                except TimeoutError:
                    pass
                except OSError:   # reset by the server
                    closed = True
            elapsed = time.monotonic() - t0
            s.close()
        finally:
            server.REQUEST_SECONDS = old
        self.assertTrue(closed, "the server kept a trickling connection open for 6 s")
        self.assertLess(elapsed, 3)

    def test_a_client_that_goes_silent_is_cut_off_at_the_request_deadline(self):
        import socket
        import time
        old = server.REQUEST_SECONDS
        server.REQUEST_SECONDS = 1.0   # far below the 10 s idle timeout
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=8)
            s.sendall(f"GET / HTTP/1.1\r\nHost: {self.host}\r\n".encode())
            t0 = time.monotonic()
            try:
                while s.recv(4096):
                    pass
            except ConnectionResetError:
                pass
            elapsed = time.monotonic() - t0
            s.close()
        finally:
            server.REQUEST_SECONDS = old
        self.assertLess(elapsed, 3)

    def test_draining_a_refused_body_has_one_overall_limit(self):
        import socket
        import time
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(f"POST /api/run HTTP/1.1\r\nHost: {self.host}\r\nContent-Type: application/json\r\n"
                  "Content-Length: 100000\r\n\r\n".encode())
        # The server shuts its side as soon as it has replied, then drains: the reply ends with EOF at once,
        # and the connection is gone for good only when sending starts to fail.
        t0, closed, reply = time.monotonic(), False, b""
        s.settimeout(0.2)
        while time.monotonic() - t0 < 8 and not closed:
            try:
                s.sendall(b"x" * 10)   # keep sending, each piece well inside the per-read wait
                reply += s.recv(4096)
            except TimeoutError:
                pass
            except OSError:
                closed = True
            time.sleep(0.05)
        elapsed = time.monotonic() - t0
        s.close()
        self.assertTrue(reply.startswith(b"HTTP/1.1 413"), reply[:40])
        self.assertTrue(closed)
        self.assertLess(elapsed, server.LINGER_SECONDS + 2)

    def test_a_slow_reader_still_gets_the_whole_reply(self):
        # The request deadline must not carry over to the reply: a client may read it slowly.
        import socket
        import time
        old, end_headers, seen = server.REQUEST_SECONDS, server.Handler.end_headers, []

        def record(handler):
            seen.append(handler.connection.gettimeout())
            end_headers(handler)

        server.REQUEST_SECONDS = 0.5
        server.Handler.end_headers = record
        try:
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            s.settimeout(10)
            s.connect(("127.0.0.1", self.port))
            s.sendall(f"GET /app.js HTTP/1.1\r\nHost: {self.host}\r\nConnection: close\r\n\r\n".encode())
            time.sleep(1.5)   # longer than the request deadline before reading anything
            data = b""
            while chunk := s.recv(65536):
                data += chunk
            s.close()
        finally:
            server.REQUEST_SECONDS = old
            server.Handler.end_headers = end_headers
        self.assertEqual(seen, [server.Handler.timeout])   # the full write timeout, not what was left of 0.5 s
        body = data.split(b"\r\n\r\n", 1)[1]
        self.assertEqual(body, (server.WEB / "app.js").read_bytes())

    def test_open_connections_are_capped(self):
        import socket
        import time
        old = server.MAX_CONNECTIONS
        server.MAX_CONNECTIONS = 2
        httpd = server.make_server(port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(2)]
            extra = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                self.assertEqual(extra.recv(4096), b"")   # closed at once: no thread for it
            except ConnectionResetError:
                pass
            extra.close()
            held.pop().close()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            for _ in range(50):   # the freed slot comes back once its thread has ended
                try:
                    conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
                    status = conn.getresponse().status
                    break
                except (ConnectionError, http.client.RemoteDisconnected):
                    time.sleep(0.05)
                    conn.close()
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.close()
            self.assertEqual(status, 200)
            for s in held:
                s.close()
        finally:
            server.MAX_CONNECTIONS = old
            httpd.shutdown()
            httpd.server_close()

    def test_concurrent_runs_are_capped(self):
        held = 0
        while server.RUNS.acquire(blocking=False):
            held += 1
        try:
            status, _, data = self.post({"example": "weak_subnet"})
        finally:
            for _ in range(held):
                server.RUNS.release()
        self.assertGreater(held, 0)
        self.assertEqual(status, 503)
        self.assertIn("error", json.loads(data))

    def test_odd_content_lengths_are_refused_cleanly(self):
        for value in ("\u00b2", "1" * 5000, "1e3", "1234567"):
            status, _, _ = self.post(b"{}", **{"Content-Type": "application/json", "Content-Length": value})
            self.assertEqual(status, 400, repr(value[:8]))

    def test_get_failures_return_a_generic_500(self):
        old = server.examples_payload
        server.examples_payload = lambda: (_ for _ in ()).throw(RuntimeError("C:\\secret\\path"))
        try:
            status, _, data = self.req("GET", "/api/examples")
        finally:
            server.examples_payload = old
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret", data)

    def test_early_refusals_reach_the_client(self):
        # Refusing before reading the body must not reset the connection and lose the response.
        big = b'{"example": "weak_subnet", "pad": "' + b"x" * 200_000 + b'"}'
        for _ in range(60):
            self.assertEqual(self.post(big, **{"Content-Type": "application/json"})[0], 413)
            self.assertEqual(self.post(b"{}" * 2000, **{"Content-Type": "application/json", "Content-Length": None})[0], 411)

    def test_opener_isolated(self):
        self.assertEqual(self.req("GET", "/")[1].get("Cross-Origin-Opener-Policy"), "same-origin")

    # --- what it returns ------------------------------------------------------------------
    def test_examples_are_real_runs(self):
        status, _, data = self.req("GET", "/api/examples")
        self.assertEqual(status, 200)
        d = json.loads(data)
        ex = {e["id"]: e for e in d["examples"]}
        self.assertIn("copycat", ex["weak_subnet"]["report"]["profiting"])
        self.assertEqual(ex["hardened_subnet"]["report"]["profiting"], [])
        self.assertIn("PROFITS", ex["weak_subnet"]["table"])
        self.assertIn("--fail-on-profit", d["ci"])
        self.assertEqual(d["sweep"]["param"], "colluder.stake")
        self.assertTrue(any(row["profiting"] for row in d["sweep"]["rows"]))
        self.assertEqual(set(d["limits"]), set(server.SETTINGS))
        self.assertEqual({k: list(v) for k, v in server.CHOICES.items()}, d["choices"])
        self.assertEqual(len(d["attacks"]), 10)
        self.assertNotIn("honest", d["attacks"])

    def test_run_applies_settings(self):
        low = json.loads(self.post({"example": "weak_subnet", "set": {"colluder.stake": 1500}})[2])
        high = json.loads(self.post({"example": "weak_subnet", "set": {"colluder.stake": 8000}})[2])
        self.assertNotIn("junk-miners", low["report"]["profiting"])
        self.assertIn("junk-miners", high["report"]["profiting"])
        self.assertIn("junk-miners", high["table"])

    def test_run_returns_a_timeline(self):
        d = json.loads(self.post({"example": "weak_subnet", "set": {"run.epochs": 12}})[2])
        self.assertEqual(len(d["timeline"]["miners"]["copycat"]), 12)
        self.assertEqual(len(d["timeline"]["validators"]["colluder"]), 12)
        self.assertNotIn("timeline", d["report"])

    def test_the_near_copy_example_is_served_and_its_fix_can_be_chosen(self):
        d = json.loads(self.req("GET", "/api/examples")[2])
        self.assertEqual([e["id"] for e in d["examples"]], ["weak_subnet", "hardened_subnet", "near_copy_subnet"])
        self.assertTrue(all("timeline" in e for e in d["examples"]))
        self.assertEqual(json.loads(self.post({"example": "near_copy_subnet"})[2])["report"]["profiting"], ["paraphraser"])
        fixed = self.post({"example": "near_copy_subnet", "set": {"run.scoring": "scoring.py:score_near"}})
        self.assertEqual(json.loads(fixed[2])["report"]["profiting"], [])

    def test_attack_kinds_and_bond_rule_can_be_chosen(self):
        d = json.loads(self.post({"example": "weak_subnet", "set": {
            "copy-validator.kind": "late_joiner", "colluder.kind": "self_dealer", "copycat.kind": "noisy_copier",
            "yuma.version": 3, "yuma.liquid_alpha": True}})[2])
        kinds = {v["group"]: v["kind"] for v in d["report"]["verdicts"]}
        self.assertEqual((kinds["copy-validator"], kinds["colluder"], kinds["copycat"]),
                         ("late_joiner", "self_dealer", "noisy_copier"))
        self.assertEqual((d["report"]["yuma"]["version"], d["report"]["yuma"]["liquid_alpha"]), (3, True))
        self.assertEqual(d["timeline"]["validators"]["copy-validator"][0], 0.0)

    def test_choices_are_an_exact_allowlist(self):
        bad = [
            {"copy-validator.kind": "honest"}, {"copy-validator.kind": "colluder"}, {"colluder.kind": 3},
            {"copycat.kind": ["output_copier"]}, {"copycat.kind": None}, {"honest-miners.kind": "junk"},
            {"yuma.version": 4}, {"yuma.version": 3.0}, {"yuma.version": True}, {"yuma.version": "3"},
            {"yuma.liquid_alpha": 1}, {"yuma.liquid_alpha": "true"},
            {"run.scoring": "scoring.py:score"}, {"run.scoring": "../weak_subnet/scoring.py:score"},
            {"run.scoring": "scoring.py:score_near "}, {"colluder.targets": ["honest-miners"]},
        ]
        for settings in bad:
            with self.subTest(settings=settings):
                status, _, data = self.post({"example": "near_copy_subnet" if "run.scoring" in settings else "weak_subnet",
                                             "set": settings})
                self.assertEqual(status, 400, data)

    def test_a_choice_the_example_does_not_have_is_a_clean_400(self):
        for example, settings in (("near_copy_subnet", {"colluder.stake": 2000}),
                                  ("weak_subnet", {"run.scoring": "scoring.py:score_near"}),
                                  ("weak_subnet", {"yuma.liquid_alpha": True})):
            with self.subTest(example=example):
                status, _, data = self.post({"example": example, "set": settings})
                self.assertEqual(status, 400, data)
                self.assertNotIn("\\", data.decode())
                self.assertNotIn("examples", data.decode())
        status, _, data = self.post({"example": "weak_subnet", "set": {"run.scoring": "scoring.py:score_near"}})
        self.assertIn("can only be changed on near_copy_subnet", json.loads(data)["error"])

    # --- found by review ------------------------------------------------------------------
    def test_settings_do_not_depend_on_their_order(self):
        status, _, data = self.post({"example": "weak_subnet", "set": {"yuma.liquid_alpha": True, "yuma.version": 3}})
        self.assertEqual(status, 200, data)
        self.assertEqual(json.loads(data)["report"]["yuma"]["liquid_alpha"], True)

    def test_every_choice_runs_on_the_examples_that_have_it(self):
        for key, values in server.CHOICES.items():
            examples = [server.ONLY_ON[key]] if key in server.ONLY_ON else ["weak_subnet", "hardened_subnet"]
            for example in examples:
                for value in values:
                    settings = {"run.epochs": 5, key: value}
                    if key == "yuma.liquid_alpha":
                        settings["yuma.version"] = 3
                    with self.subTest(example=example, key=key, value=value):
                        status, _, data = self.post({"example": example, "set": settings})
                        self.assertEqual(status, 200, data)

    def test_every_setting_runs_at_both_ends_of_its_range(self):
        for key, (_, lo, hi) in server.SETTINGS.items():
            for value in (lo, hi):
                settings = {key: value} if key == "run.epochs" else {"run.epochs": 5, key: value}
                with self.subTest(key=key, value=value):
                    status, _, data = self.post({"example": "weak_subnet", "set": settings})
                    self.assertEqual(status, 200, data)

    def test_a_huge_number_is_a_400(self):
        body = ('{"example": "weak_subnet", "set": {"run.seed": ' + "9" * 400 + "}}").encode()
        status, _, data = self.req("POST", "/api/run", body, {"Content-Type": "application/json"})
        self.assertEqual(status, 400, data)

    def test_a_body_that_is_not_text_or_is_nested_too_deep_is_a_400(self):
        for body in (b'{"example": "\xff\xfe"}', b"[" * 4000):
            with self.subTest(body=body[:12]):
                status, _, data = self.req("POST", "/api/run", body, {"Content-Type": "application/json"})
                self.assertEqual(status, 400, data)

    def test_a_result_that_is_not_a_number_never_reaches_the_page(self):
        real = server.run_example
        server.run_example = lambda example, settings: {"report": {"x": float("nan")}, "table": "", "timeline": {}}
        try:
            status, _, data = self.post({"example": "weak_subnet"})
        finally:
            server.run_example = real
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(data), {"error": "internal error"})

    def _stderr_of_handle_error(self, exc):
        buf = io.StringIO()
        try:
            raise exc
        except Exception:
            with contextlib.redirect_stderr(buf):
                self.httpd.handle_error(None, ("127.0.0.1", 1))
        return buf.getvalue()

    def test_a_client_that_hangs_up_prints_no_traceback(self):
        # a browser closing a kept-alive connection raises these in the server thread (WinError 10053/10054)
        for exc in (ConnectionAbortedError(10053, "aborted"), ConnectionResetError(10054, "reset"), BrokenPipeError(32, "pipe")):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(self._stderr_of_handle_error(exc), "")

    def test_a_refused_request_does_not_keep_its_connection(self):
        # a kept-alive refusal would hold one of the MAX_CONNECTIONS slots for the idle timeout
        for headers in ("Host: evil.example\r\n", f"Host: {self.host}\r\nOrigin: http://evil.example\r\n"):
            with self.subTest(headers=headers.strip()), socket.create_connection(("127.0.0.1", self.port), timeout=3) as s:
                s.sendall(f"GET / HTTP/1.1\r\n{headers}\r\n".encode())
                data = b""
                while chunk := s.recv(4096):   # times out (fails) if the server keeps the connection open
                    data += chunk
                self.assertTrue(data.startswith(b"HTTP/1.1 403"), data[:40])

    def test_examples_load_only_from_a_source_checkout(self):
        # installed from a wheel, ROOT is site-packages: another package's examples/ must never be run
        with tempfile.TemporaryDirectory() as tmp:
            root, marker = Path(tmp), Path(tmp) / "ran"
            ex = root / "examples" / "weak_subnet"
            ex.mkdir(parents=True)
            root.joinpath("pyproject.toml").write_text('[project]\nname = "some-other-package"\n', encoding="utf-8")
            ex.joinpath("scenario.toml").write_text((server.ROOT / "examples/weak_subnet/scenario.toml").read_text(encoding="utf-8"), encoding="utf-8")
            real_scoring = (server.ROOT / "examples/weak_subnet/scoring.py").read_text(encoding="utf-8")
            ex.joinpath("scoring.py").write_text(f"open({str(marker)!r}, 'w').close()\n" + real_scoring, encoding="utf-8")
            real = server.ROOT
            server.ROOT = root
            try:
                with self.assertRaises(server.BadRequest) as caught:
                    server._scenario("weak_subnet")
            finally:
                server.ROOT = real
            self.assertEqual(caught.exception.status, 500)
            self.assertFalse(marker.exists(), "a scoring file outside the source checkout was run")
        self.assertTrue(server._scenario("weak_subnet").groups)   # the real checkout still loads

    def test_the_source_checkout_is_named_by_the_project_table_not_any_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.joinpath("pyproject.toml").write_text(
                '# forked from name = "crucible-subnet"\n[project]\nname = "some-other-package"\n', encoding="utf-8")
            real = server.ROOT
            server.ROOT = root
            try:
                self.assertIsNone(server._source_root())
            finally:
                server.ROOT = real
        self.assertEqual(server._source_root(), server.ROOT)

    def test_a_real_server_error_is_still_printed(self):
        self.assertIn("ValueError", self._stderr_of_handle_error(ValueError("bug")))


if __name__ == "__main__":
    unittest.main()

