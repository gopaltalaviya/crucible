"""What a validator shows the world: the subnet's state and its own evidence, read-only, and `check` that reads it from there."""

import contextlib
import http.client
import io
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from crucible.cli import main
from crucible.subnet.btchain import BittensorChain
from crucible.subnet.publish import Board, load_evidence, make_server

EVIDENCE = {"v": 1, "rules": 4, "block": 90, "cap": 10.0, "burn_uid": 0, "weights": {"1": 0.3, "0": 0.7}, "rounds": [],
            "claims": {"alice:80:" + "a" * 64: {"spec": "{}", "nonce": "00", "findings": [["k", 3.0, []]]},
                       "bob:81:" + "b" * 64: {"spec": "{}", "nonce": "00", "findings": []}, "eve:82:" + "c" * 64: None}}
STATE = {"block": 100, "tempo": 360, "neurons": [{"uid": 0, "hotkey": "owner"}, {"uid": 1, "hotkey": "alice"}]}


class StateTest(unittest.TestCase):
    def chain(self, **lists):
        c = BittensorChain.__new__(BittensorChain)
        c.netuid, c.store = 7, NS(**{k: k for k in ("Keys", "Tempo", "StakeWeight", "Incentive", "Dividends", "ValidatorPermit", "LastUpdate")})
        view = NS(query=lambda item, params: lists.get(item, []), query_map=lambda item, params: [(1, "alice"), (0, "owner")],
                  weights=NS(weights=lambda netuid: {1: {0: 1.0}}))
        c.sub = NS(finalized_block=100, at=lambda block: view, weights=NS(weights=lambda netuid: {1: {0: 0.5}}))     # newer than the block shown
        return c

    def test_shares_are_of_one_and_missing_values_are_zero(self):
        s = self.chain(Tempo=360, StakeWeight=[65535], Incentive=[0, 32768], Dividends=[], ValidatorPermit=[True], LastUpdate=[5, 6]).state()
        self.assertEqual((s["block"], s["tempo"], [n["uid"] for n in s["neurons"]]), (100, 360, [0, 1]))
        owner, alice = s["neurons"]
        self.assertEqual((owner["stake"], owner["permit"], alice["stake"], alice["permit"]), (1.0, True, 0.0, False))
        self.assertAlmostEqual(alice["incentive"], 0.5, places=4)
        self.assertEqual((alice["hotkey"], alice["dividends"], alice["updated"], alice["weights"]), ("alice", 0.0, 6, {"0": 1.0}))


class BoardTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.file = self.dir / "val1.evidence.json"
        self.file.write_text(json.dumps(EVIDENCE), encoding="utf-8")
        (self.dir / "secret.json").write_text("{}", encoding="utf-8")
        self.chain = mock.Mock()
        self.chain.state.return_value = STATE
        self.board = Board(self.chain, "test", 7, {"val1": self.file}, {1: "finder"}, 0)
        self.httpd = make_server(self.board, "127.0.0.1", 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def get(self, path, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request(method, path)
        r = c.getresponse()
        return r.status, r.read()

    def test_no_state_yet_is_503(self):
        self.assertEqual(self.get("/status.json")[0], 503)

    def test_status_joins_the_chain_and_the_evidence(self):
        self.board.refresh()
        code, body = self.get("/status.json")
        s = json.loads(body)
        self.assertEqual((code, s["v"], s["network"], s["netuid"], s["block"], s["burn_uid"]), (200, 1, "test", 7, 100, 0))
        self.assertEqual([n["label"] for n in s["neurons"]], ["", "finder"])
        [v] = s["validators"]
        self.assertEqual((v["name"], v["block"], v["weights"]), ("val1", 90, {"1": 0.3, "0": 0.7}))
        self.assertEqual([(c["hotkey"], c["block"], c["state"]) for c in v["claims"]],
                         [("alice", 80, "finding"), ("bob", 81, "contained"), ("eve", 82, "no answer")])

    def states(self, claims):
        raw = {n: {"spec": "{}", "nonce": "00", "findings": [[k, sev, helpers] for k, sev, helpers in f]} for n, f in claims.items()}
        self.file.write_text(json.dumps({**EVIDENCE, "claims": raw}), encoding="utf-8")
        self.board.refresh()
        [v] = json.loads(self.get("/status.json")[1])["validators"]
        return [(c["hotkey"], c["state"]) for c in v["claims"]]

    def test_only_what_the_pay_rules_credit_is_a_new_finding(self):
        self.assertEqual(self.states({"eve:82:c": [["k", 3.0, []]], "alice:80:a": [["k", 3.0, []]], "bob:86:b": [["x", 1.0, []], ["y", 1.0, []]],
                                      "gus:89:0": [["y", 1.0, []]]}),
                         [("alice", "finding"), ("eve", "known"), ("bob", "finding"), ("gus", "known")])

    def test_commits_in_one_block_go_by_hotkey_as_pay_does(self):
        self.assertEqual(self.states({"zz:80:a": [["k", 3.0, []]], "aa:80:b": [["k", 3.0, []]]}), [("aa", "finding"), ("zz", "known")])

    def test_a_much_stronger_later_attack_is_a_finding(self):
        self.assertEqual(self.states({"alice:80:a": [["k", 3.0, []]], "bob:81:b": [["k", 5.0, []]]}), [("alice", "finding"), ("bob", "finding")])

    def test_evidence_is_served_as_it_is(self):
        self.assertEqual(self.get("/evidence/val1.json")[0], 404)       # not read yet
        self.board.refresh()
        raw = self.file.read_bytes()
        self.file.write_text("changed", encoding="utf-8")
        self.assertEqual(self.get("/evidence/val1.json"), (200, raw))   # one copy for every reader, not one read each

    def test_only_the_named_files_are_served(self):
        for path in ("/", "/evidence/secret.json", "/evidence/../secret.json", "/evidence/val2.json", "/evidence/val1", "/val1.json", "//status.json"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.get("/status.json", "POST")[0], 501)

    def test_a_node_that_fails_keeps_the_last_state(self):
        self.board.refresh()
        before = self.get("/status.json")
        self.chain.state.side_effect = RuntimeError("node away")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.board.refresh()
        self.assertEqual(self.get("/status.json"), before)
        self.assertIn("node away", err.getvalue())

    def test_missing_or_broken_evidence_hides_only_itself(self):
        for bad in (None, "{", "[]", '{"claims": 5}', '{"claims": {"x": {}}, "block": 1, "weights": {}}',
                    '{"claims": {}, "block": Infinity, "weights": {}}', '{"claims": {}, "block": 1, "weights": {"0": NaN}}',
                    '{"claims": {}, "block": 1, "weights": {"0": 2.0}}', '{"claims": {}, "block": -1, "weights": {}}',
                    '{"claims": {"<b>:1:a": null}, "block": 1, "weights": {}}'):      # what the page would refuse as a whole
            if bad is None:
                self.file.unlink()
            else:
                self.file.write_text(bad, encoding="utf-8")
            self.board.refresh()
            code, body = self.get("/status.json")
            self.assertEqual((code, json.loads(body)["validators"]), (200, []), bad)

    def test_a_file_that_is_too_large_is_not_kept(self):
        with mock.patch("crucible.subnet.publish.MAX_EVIDENCE", 100):
            self.board.refresh()
        self.assertEqual(self.get("/evidence/val1.json")[0], 404)

    def test_check_reads_evidence_from_an_address(self):
        self.board.refresh()
        self.assertEqual(json.loads(load_evidence(self.base + "/evidence/val1.json")), EVIDENCE)
        with mock.patch("crucible.subnet.btchain.BittensorChain"), mock.patch("crucible.subnet.check.check", return_value=[]) as check, \
                contextlib.redirect_stdout(io.StringIO()):
            main(["subnet", "check", self.base + "/evidence/val1.json", "--netuid", "7"])
        self.assertEqual(check.call_args.args[2], EVIDENCE)

    def test_an_address_that_does_not_answer_is_a_message(self):
        for url in (self.base + "/evidence/nope.json", "http://127.0.0.1:1/x.json", "http://127.0.0.1:8x/x.json"):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["subnet", "check", url, "--netuid", "7"]), 2, url)
            self.assertIn("cannot read", err.getvalue())

    def test_a_slow_reader_that_keeps_reading_gets_the_whole_file(self):
        size = 8 << 20
        with mock.patch("crucible.subnet.publish.IDLE", 0.5):
            httpd = make_server(self.board, "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.board.files = {"val1": b" " * size}
        got = 0
        with socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5) as c:
            c.sendall(b"GET /evidence/val1.json HTTP/1.0\r\n\r\n")
            begin = time.monotonic()
            while part := c.recv(1 << 18):
                got += len(part)
                time.sleep(0.05)
        self.assertGreater(time.monotonic() - begin, 1)
        self.assertGreater(got, size)

    def test_a_long_answer_is_cut_off(self):
        self.board.refresh()
        with mock.patch("crucible.subnet.publish.MAX_EVIDENCE", 100), self.assertRaises(ValueError):
            load_evidence(self.base + "/evidence/val1.json")


class CommandTest(unittest.TestCase):
    def test_bad_names_are_refused_before_anything_starts(self):
        for args in (["--evidence", "val1"], ["--evidence", "../x=a.json"], ["--label", "x=finder"], ["--label", "1="], ["--interval", "0"], ["--interval", "301"],
                     [a for i in range(17) for a in ("--evidence", f"v{i}=x.json")]):
            with self.subTest(args), contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as e:
                    main(["subnet", "publish", "--netuid", "7", *args])
                self.assertEqual(e.exception.code, 2)
                self.assertRegex(err.getvalue(), "must be|at most")


if __name__ == "__main__":
    unittest.main()
