import json
import unittest

from crucible import server
from tests.test_server import ServerTest


class JudgeApiTest(unittest.TestCase):   # borrows the server fixture, not ServerTest's own tests
    setUpClass = classmethod(ServerTest.setUpClass.__func__)
    tearDownClass = classmethod(ServerTest.tearDownClass.__func__)
    req = ServerTest.req

    def judge(self, payload):
        status, _, data = self.req("POST", "/api/judge", payload)
        return status, json.loads(data)

    def test_copier_is_found_on_weak(self):
        status, body = self.judge({"target": "weak_subnet", "groups": [{"name": "copy", "kind": "output_copier"}]})
        self.assertEqual(status, 200)
        self.assertRegex(body["target"], r"^weak@[0-9a-f]{16}$")
        self.assertEqual(len(body["seeds"]), 5)
        [f] = body["findings"]
        self.assertEqual((f["group"], f["kind"]), ("copy", "output_copier"))
        self.assertGreater(f["severity"], 0)
        self.assertEqual(len(f["key"]), 64)

    def test_copier_is_contained_on_hardened(self):
        status, body = self.judge({"target": "hardened_subnet", "groups": [{"name": "copy", "kind": "output_copier"}]})
        self.assertEqual((status, body["findings"]), (200, []))

    def test_same_request_same_answer(self):
        p = {"target": "weak_subnet", "groups": [{"name": "s", "kind": "sybil", "count": 3}]}
        first = self.judge(p)
        self.assertEqual(first[0], 200)
        self.assertEqual(self.judge(p), first)

    def test_bad_specs_are_400(self):
        for p in [{"target": "nope", "groups": [{"name": "c", "kind": "junk"}]},
                  {"target": "weak_subnet", "groups": [{"name": "honest-x", "kind": "honest"}]},
                  {"target": "weak_subnet", "groups": [{"name": "c", "kind": "file.py:X"}]},
                  {"target": "weak_subnet", "groups": [{"name": f"g{i}", "kind": "junk"} for i in range(5)]},
                  {"target": "weak_subnet"}, [], {"target": "weak_subnet", "groups": [], "x": 1}]:
            status, body = self.judge(p)
            self.assertEqual(status, 400, p)
            self.assertIn("error", body)

    def test_get_is_refused(self):
        self.assertEqual(self.req("GET", "/api/judge")[0], 405)

    def test_demo_seeds_are_fixed(self):
        self.assertEqual(len(server.DEMO_SEEDS), 5)


if __name__ == "__main__":
    unittest.main()
