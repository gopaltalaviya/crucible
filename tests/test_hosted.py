"""The web app behind a public host name: `python -m crucible.hosted`. The checks of `crucible serve` stay, for that name only."""

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from crucible import hosted, server

ROOT = Path(__file__).resolve().parent.parent
NAME = "crucible.example.org"


class HostedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = hosted.make_hosted([NAME, "other.example.org"], 0, bind="127.0.0.1")
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def ask(self, method="GET", path="/", body=None, host=NAME, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(c.close)
        c.request(method, path, body, {"Host": host, **{k.replace("_", "-"): v for k, v in headers.items()}})
        r = c.getresponse()
        return r, r.read()

    def test_every_file_of_the_page_is_served_with_the_security_headers(self):
        for path in server.STATIC:
            r, body = self.ask(path=path)
            self.assertEqual(r.status, 200, path)
            self.assertTrue(body)
            for name, value in server.HEADERS.items():
                self.assertEqual(r.getheader(name), value, path)

    def test_each_configured_name_is_accepted_and_no_other(self):
        self.assertEqual(self.ask(host="other.example.org")[0].status, 200)
        self.assertEqual(self.ask(host=NAME.upper())[0].status, 200)
        for host in ("evil.example", f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"{NAME}:8080", f"{NAME}.evil.example", ""):
            self.assertEqual(self.ask(host=host)[0].status, 403, host)

    def test_a_forwarded_host_is_not_believed(self):
        self.assertEqual(self.ask(host="evil.example", X_Forwarded_Host=NAME)[0].status, 403)

    def test_posts_come_from_the_page_itself_over_https(self):
        body = json.dumps({"example": "weak_subnet"})
        good = {"Content_Type": "application/json", "Origin": f"https://{NAME}", "Sec_Fetch_Site": "same-origin"}
        r, data = self.ask("POST", "/api/run", body, **good)
        self.assertEqual(r.status, 200)
        self.assertIn("report", json.loads(data))
        for change in ({"Origin": f"http://{NAME}"}, {"Origin": "https://evil.example"}, {"Origin": "https://other.example.org"},
                       {"Origin": "null"}, {"Sec_Fetch_Site": "cross-site"}):
            self.assertEqual(self.ask("POST", "/api/run", body, **{**good, **change})[0].status, 403, change)

    def test_nothing_but_the_page_and_its_api_is_served(self):
        for path in ("/../pyproject.toml", "/crucible/server.py", "/.git/config", "/api/other", "//app.js"):
            self.assertEqual(self.ask(path=path)[0].status, 404, path)
        self.assertEqual(self.ask("DELETE", "/")[0].status, 405)

    def test_the_live_state_comes_from_the_configured_address(self):
        with mock.patch.object(server, "live_payload", return_value={"netuid": 814}):
            self.assertEqual(json.loads(self.ask(path="/api/live")[1]), {"netuid": 814})

    def test_a_connection_is_closed_after_its_answer(self):
        """The platform's proxy reuses connections; one that this server times out meanwhile would fail a visitor's request."""
        self.assertEqual(self.ask()[0].getheader("Connection"), "close")
        good = {"Content_Type": "application/json", "Origin": f"https://{NAME}"}
        self.assertEqual(self.ask("POST", "/api/run", json.dumps({"example": "weak_subnet"}), **good)[0].getheader("Connection"), "close")

    def test_a_shared_link_with_tracking_text_opens_the_page(self):
        self.assertEqual(self.ask(path="/?utm_source=x")[0].status, 200)
        self.assertEqual(self.ask(path="/crucible/server.py?/app.js")[0].status, 404)

    def test_head_answers_like_get_without_the_body(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:      # http.client would hide a body
            s.sendall(f"HEAD / HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
            s.shutdown(socket.SHUT_WR)
            answer = b"".join(iter(lambda: s.recv(65536), b""))
        self.assertTrue(answer.startswith(b"HTTP/1.1 200 "))
        self.assertTrue(answer.endswith(b"\r\n\r\n"))
        self.assertEqual(self.ask("HEAD", host="evil.example")[0].status, 403)


class SettingsTest(unittest.TestCase):
    def test_it_does_not_start_without_a_plain_host_name(self):
        for names in ("", "  ", "https://crucible.example.org", "crucible.example.org:443", "*", "*.example.org", "a.example.org/x"):
            with self.subTest(names), self.assertRaises(ValueError):
                hosted.settings({"CRUCIBLE_HOSTS": names, "PORT": "8080"})

    def test_it_does_not_start_with_a_bad_port(self):
        for port in ("0", "x", "70000", "-1", ""):
            with self.subTest(port), self.assertRaises(ValueError):
                hosted.settings({"CRUCIBLE_HOSTS": NAME, "PORT": port})

    def test_names_and_port_are_read_from_the_environment(self):
        self.assertEqual(hosted.settings({"CRUCIBLE_HOSTS": f"{NAME}, B.example.org", "PORT": "9000"}), ([NAME, "b.example.org"], 9000))
        self.assertEqual(hosted.settings({"CRUCIBLE_HOSTS": NAME}), ([NAME], 8080))

    def test_the_local_command_still_refuses_to_be_public(self):
        with self.assertRaises(ValueError):
            server.make_server(host="0.0.0.0")


class ProcessTest(unittest.TestCase):
    def start(self, **env):
        p = subprocess.Popen([sys.executable, "-m", "crucible.hosted"], cwd=ROOT, env={**os.environ, **env}, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def test_a_bad_setting_ends_it_with_one_line(self):
        p = self.start(CRUCIBLE_HOSTS="*")
        self.assertEqual(p.wait(30), 2)
        self.assertRegex(p.stderr.read(), r"\Aerror: CRUCIBLE_HOSTS [^\n]+\n\Z")

    @unittest.skipIf(sys.platform == "win32", "Windows has no SIGTERM to catch")
    def test_the_platforms_stop_signal_ends_it_at_once(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = self.start(CRUCIBLE_HOSTS=NAME, PORT=str(port))
        end = time.monotonic() + 30
        while time.monotonic() < end:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        p.terminate()
        self.assertEqual(p.wait(5), 0)


class ImageTest(unittest.TestCase):
    def test_the_image_does_not_run_as_root_and_holds_only_what_the_page_needs(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^USER (.+)$", text), ["web"])
        copied = {word for line in re.findall(r"(?m)^COPY (.+)$", text) for word in line.split()[:-1] if not word.startswith("--")}
        self.assertEqual(copied, {"requirements.txt", "pyproject.toml", "action.yml", "crucible", "examples"})
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
        self.assertEqual(ignored[0], "*")      # nothing goes to the build unless it is named
        self.assertEqual({line.lstrip("!") for line in ignored if line.startswith("!")}, copied)


if __name__ == "__main__":
    unittest.main()
