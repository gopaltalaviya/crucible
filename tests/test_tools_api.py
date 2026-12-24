"""The owner tools and the judge's replay in the web app: bundled rules only, exact choices, the same answer as the commands."""

import json
import unittest
from unittest import mock

from crucible import server
from crucible.breaking import check_fix, price
from tests.test_server import ServerTest


class ToolsApi(unittest.TestCase):   # borrows the server fixture, not ServerTest's own tests
    setUpClass = classmethod(ServerTest.setUpClass.__func__)
    tearDownClass = classmethod(ServerTest.tearDownClass.__func__)
    req = ServerTest.req

    def post(self, path, payload):
        status, _, data = self.req("POST", path, payload)
        return status, json.loads(data)

    def test_price_is_what_the_command_gives(self):
        status, data = self.post("/api/price", {"rule": "ranked", "copying": 0})
        self.assertEqual(status, 200)
        real = price(str(server.ROOT / "examples" / "ranked_subnet" / "scoring.py") + ":score", dim=36)
        self.assertEqual([(r["attack"], r["bond_rule"], r["percent"]) for r in data["rows"]],
                         [(r.attack, r.bond_rule, r.percent) for r in real.rows])
        self.assertEqual((data["percent"], data["attack"]), (real.lowest.percent, real.lowest.attack))
        self.assertNotIn(str(server.ROOT), json.dumps(data))
        self.assertTrue(data["command"].startswith("crucible price examples/ranked_subnet/scoring.py:score"))

    def test_fix_check_is_what_the_command_gives(self):
        status, data = self.post("/api/fix-check", {"before": "weak", "after": "ranked"})
        self.assertEqual(status, 200)
        at = str(server.ROOT / "examples")
        real = check_fix(f"{at}/weak_subnet/scoring.py:score", f"{at}/ranked_subnet/scoring.py:score", dim=36)
        self.assertEqual([(r["attack"], r["bond_rule"], r["state"]) for r in data["rows"]],
                         [(r.attack, r.bond_rule, r.state) for r in real.rows])
        self.assertEqual(data["clean"], real.clean)
        self.assertNotIn(str(server.ROOT), json.dumps(data))

    def test_only_the_offered_choices_run(self):
        with mock.patch("crucible.breaking.run", side_effect=AssertionError("must not run")):
            for path, bodies in {
                "/api/price": [[], {}, {"rule": "ranked"}, {"rule": "../x", "copying": 0}, {"rule": ["weak"], "copying": 0},
                               {"rule": "weak", "copying": 5}, {"rule": "weak", "copying": True}, {"rule": "weak", "copying": False},
                               {"rule": "weak", "copying": "10"}, {"rule": "weak", "copying": 10.0}, {"rule": "weak", "copying": 0, "x": 1},
                               {"rule": "examples/weak_subnet/scoring.py:score", "copying": 0}],
                "/api/fix-check": [[], {}, {"before": "weak"}, {"before": "weak", "after": "weak"}, {"before": "weak", "after": "nope"},
                                   {"before": {}, "after": "weak"}, {"before": "weak", "after": "hardened", "spec": "x"}],
            }.items():
                for body in bodies:
                    with self.subTest(path=path, body=body):
                        self.assertEqual(self.post(path, body)[0], 400)

    def test_the_same_guards_as_every_other_post(self):
        for path in ("/api/price", "/api/fix-check"):
            self.assertEqual(self.req("GET", path)[0], 405)
            self.assertEqual(self.req("POST", path, {"rule": "weak", "copying": 0}, headers={"Origin": "http://evil.example"})[0], 403)

    def test_a_second_ask_is_answered_from_memory(self):
        body = {"rule": "weak", "copying": 10}
        first = self.post("/api/price", body)
        with mock.patch("crucible.breaking.run", side_effect=AssertionError("ran again")):
            self.assertEqual(self.post("/api/price", body), first)

    def test_a_known_answer_needs_no_free_slot_but_a_new_one_does(self):
        body = {"rule": "weak", "copying": 20}
        first = self.post("/api/price", body)
        self.assertEqual(first[0], 200)
        for _ in range(2):
            self.assertTrue(server.RUNS.acquire(blocking=False))
        try:
            self.assertEqual(self.post("/api/price", body), first)
            with mock.patch.dict(server._CACHE):
                server._CACHE.pop("price:weak:20")
                self.assertEqual(self.post("/api/price", body)[0], 503)
        finally:
            server.RUNS.release(2)
        with mock.patch.dict(server._CACHE):        # a refusal must not have used up a slot
            server._CACHE.pop("price:weak:20")
            self.assertEqual(self.post("/api/price", body), first)

    def test_the_judge_shows_each_seed(self):
        copier = [{"name": "copy", "kind": "output_copier"}]
        _, weak = self.post("/api/judge", {"target": "weak_subnet", "groups": copier})
        _, hard = self.post("/api/judge", {"target": "hardened_subnet", "groups": copier})
        self.assertEqual([s["profits"] for s in weak["replay"]], [True] * 15)
        self.assertEqual([s["fixed"] for s in weak["replay"]], [True] * 10 + [False] * 5)
        self.assertEqual([s["seed"] for s in weak["replay"]][10:], weak["seeds"])
        self.assertFalse(all(s["profits"] for s in hard["replay"]))

    def test_the_judge_shows_the_pay_the_subnet_rules_give(self):
        copier = [{"name": "copy", "kind": "output_copier"}]
        _, weak = self.post("/api/judge", {"target": "weak_subnet", "groups": copier})
        pay = weak["pay"]
        self.assertAlmostEqual(pay["first"], weak["findings"][0]["severity"] / server.CAP, places=3)
        self.assertEqual(pay["copy"], 0)
        self.assertAlmostEqual(pay["first"] + pay["copy"] + pay["burned"], 1)
        _, hard = self.post("/api/judge", {"target": "hardened_subnet", "groups": copier})
        self.assertEqual(hard["pay"], {"first": 0, "copy": 0, "burned": 1})

    def test_the_page_gets_the_number_of_seeds_from_the_server(self):
        self.assertEqual(json.loads(server.examples_payload())["seeds"], 15)


if __name__ == "__main__":
    unittest.main()
