import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class VercelEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vercel_entry", ROOT / "api" / "index.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.handler = mod.handler
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), mod.handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def post(self, body, ctype="application/json"):
        req = urllib.request.Request(self.base + "/api/run", data=body, headers={"Content-Type": ctype})
        return urllib.request.urlopen(req, timeout=30)

    def test_examples(self):
        with urllib.request.urlopen(self.base + "/api/examples", timeout=60) as r:
            self.assertIn("examples", json.loads(r.read()))

    def test_run(self):
        with self.post(json.dumps({"example": "weak_subnet"}).encode()) as r:
            self.assertIn("report", json.loads(r.read()))

    def test_bad_run_is_400(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(b'{"example": "nope"}')
        self.assertEqual(e.exception.code, 400)

    def test_wrong_type_is_415(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.post(b"{}", "text/plain")
        self.assertEqual(e.exception.code, 415)

    def test_a_refused_body_is_read_first(self):
        """Closing a connection with unread data resets it, and the caller may never see the answer."""
        for path, ctype, status in (("/api/run", "text/plain", 415), ("/api/other", "application/json", 404)):
            h = self.handler.__new__(self.handler)
            h.path, h.rfile, sent = path, io.BytesIO(b"{}"), []
            h.headers = {"Content-Type": ctype, "Content-Length": "2"}
            h._send = lambda code, body, sent=sent: sent.append(code)
            h.do_POST()
            self.assertEqual((sent, h.rfile.read()), ([status], b""), path)

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.base + "/api/other", timeout=10)
        self.assertEqual(e.exception.code, 404)

    def test_config_routes_api_and_serves_web(self):
        cfg = json.loads((ROOT / "vercel.json").read_text())
        self.assertEqual(cfg["outputDirectory"], "public")
        self.assertIn("crucible/web", cfg["buildCommand"])


if __name__ == "__main__":
    unittest.main()
