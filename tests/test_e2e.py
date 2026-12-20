"""End to end: the real server, the real page in headless Chrome, and the model, checked against each other.

Every run the page asks for is run again here through the model; the page must show exactly that result.
Needs Node and Chrome (or set CRUCIBLE_CHROME). Without them the test is reported as skipped, never passed."""

import json
import os
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from crucible import server

DRIVER = Path(__file__).resolve().parent / "e2e" / "browser.mjs"
CANDIDATES = ("C:/Program Files/Google/Chrome/Application/chrome.exe",
              "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def find_chrome() -> str | None:
    if os.environ.get("CRUCIBLE_CHROME"):
        return os.environ["CRUCIBLE_CHROME"]
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        if shutil.which(name):
            return shutil.which(name)
    return next((c for c in CANDIDATES if Path(c).is_file()), None)


def attacks(report: dict) -> list[dict]:
    return [v for v in report["verdicts"] if v["profits"] is not None]


class EndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node, cls.chrome = shutil.which("node"), find_chrome()
        if not cls.node or not cls.chrome:
            raise unittest.SkipTest("needs node and Chrome (set CRUCIBLE_CHROME)")
        cls.httpd = server.make_server(port=0)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_port}/"
        cls.pages = {}
        for width in (1280, 390):
            r = subprocess.run([cls.node, str(DRIVER), cls.url, cls.chrome, str(width)],
                               capture_output=True, text=True, timeout=180, check=False)
            if r.returncode != 0:
                cls.httpd.shutdown()
                raise AssertionError(f"browser driver failed at {width}px: {r.stderr[-2000:]}")
            cls.pages[width] = json.loads(r.stdout)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_no_console_errors_exceptions_or_csp_reports(self):
        for width, page in self.pages.items():
            self.assertEqual(page["problems"], [], width)

    def test_hero_stats_are_the_servers_example_runs(self):
        data = json.loads(server.examples_payload())
        weak = next(e for e in data["examples"] if e["id"] == "weak_subnet")["report"]
        hard = next(e for e in data["examples"] if e["id"] == "hardened_subnet")["report"]
        expected = {"stat-weak": f"{len(weak['profiting'])} of {len(attacks(weak))}",
                    "stat-hard": f"{len(hard['profiting'])} of {len(attacks(hard))}",
                    "stat-epochs": str(weak["epochs"]), "stat-attacks": str(len(data["attacks"]))}
        for width, page in self.pages.items():
            self.assertEqual(page["statsError"], "", width)
            self.assertEqual(page["stats"], expected, width)

    def test_every_preset_shows_exactly_what_the_model_computes(self):
        for width, page in self.pages.items():
            self.assertEqual(len(page["presets"]), 6)
            for preset, shown in page["presets"].items():
                with self.subTest(width=width, preset=preset):
                    self.assertEqual(shown["newRuns"], 1)
                    self.assertEqual(shown["error"], "")
                    run = page["runs"][shown["runIndex"]]
                    expected = server.run_example(run["request"]["example"], run["request"]["set"])
                    self.assertEqual(run["response"]["report"], json.loads(json.dumps(expected["report"])))
                    report = expected["report"]
                    self.assertEqual(shown["rows"], [
                        {"group": v["group"],
                         "verdict": "Benchmark" if v["profits"] is None else "Profits" if v["profits"] else "Contained"}
                        for v in report["verdicts"]])
                    self.assertEqual(shown["paid"], f"{len(report['profiting'])} of {len(attacks(report))}")
                    for group in report["profiting"]:
                        self.assertIn(group, shown["headline"])
                    self.assertTrue(shown["command"].startswith(
                        f"$ crucible run examples/{run['request']['example']}/scenario.toml"))
                    self.assertEqual(shown["lines"], len(report["verdicts"]))   # one line per group across both charts

    def test_the_presets_ask_for_the_runs_they_name(self):
        examples = {p: s["runIndex"] for p, s in self.pages[1280]["presets"].items()}
        requests = {p: self.pages[1280]["runs"][i]["request"] for p, i in examples.items()}
        self.assertEqual(requests["p-near"]["example"], "near_copy_subnet")
        self.assertEqual(requests["p-fixed"]["set"].get("run.scoring"), "scoring.py:score_near")
        self.assertEqual(requests["p-collude"]["set"].get("colluder.stake"), 5000)
        self.assertEqual(requests["p-late3"]["set"].get("yuma.version"), 3)

    def test_no_horizontal_overflow_at_phone_and_desktop_width(self):
        for width, page in self.pages.items():
            self.assertLessEqual(page["overflow"], 0, width)


if __name__ == "__main__":
    unittest.main()
