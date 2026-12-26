"""What strangers can send: connections to a miner, addresses and evidence files to a validator or a checker."""

import copy
import io
import json
import socket
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from crucible.subnet import check, miner, validator
from crucible.subnet.protocol import ProtocolError, parse_commit
from tests.test_subnet_node import COPY, NodeCase

RULES = {"cap": 5.0, "burn_uid": 0, "allow_private": True}


class IdleConnections(NodeCase):
    """A rival that makes the finder look silent could be paid for a copy of its finding."""

    def flood(self, count):
        host, port = self.miners[0].server.server_address[:2]
        for _ in range(count):
            s = socket.create_connection((host, port), timeout=5)
            self.addCleanup(s.close)
            s.sendall(b"GET /spec/")        # begins a request and never ends it
            yield s

    def test_the_oldest_connection_makes_room_for_a_new_one(self):
        with mock.patch.object(miner, "MAX_OPEN", 8, create=True):
            digest = parse_commit(self.miner(1, "alice", COPY, block=10))
            idle = list(self.flood(20))
            self.assertIn("spec", validator.fetch(self.miners[0].url, digest, True, 5.0))
            idle[0].settimeout(3)
            try:
                self.assertEqual(idle[0].recv(1), b"")
            except ConnectionError:
                pass        # closed as well
            self.assertLessEqual(len(self.miners[0].server.open), 8)

    def test_an_idle_connection_is_closed(self):
        with mock.patch.object(miner, "IDLE", 0.3, create=True):
            self.miner(1, "alice", COPY, block=10)
            s = next(self.flood(1))
            s.settimeout(5)
            self.assertEqual(s.recv(1), b"")

    def test_the_miner_does_not_tell_its_python_version(self):
        self.miner(1, "alice", COPY, block=10)
        s = next(self.flood(1))
        s.sendall(b"x HTTP/1.0\r\n\r\n")
        self.assertNotIn(b"Python", s.recv(4096))


class Addresses(unittest.TestCase):
    def test_only_public_addresses_are_asked(self):
        for host in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "224.0.0.1", "[::1]", "[::127.0.0.1]", "[::ffff:10.0.0.1]",
                     "[64:ff9b::a9fe:a9fe]", "[2002:a9fe:a9fe::1]", "[ff0e::1]", "[fec0::1]", "[5f00::1]", "192.88.99.1"):
            with self.subTest(host), self.assertRaisesRegex(ProtocolError, "not a public address"):
                validator._address(f"http://{host}:8091", False)
        for host in ("8.8.8.8", "[2001:4860:4860::8888]"):
            with self.subTest(host):
                self.assertEqual(validator._address(f"http://{host}:8091", False)[2], 8091)


class Evidence(NodeCase):
    def setUp(self):
        super().setUp()
        self.miner(1, "alice", COPY, block=10)
        self.v = self.validator()
        self.v.step()
        self.evidence = json.loads(self.v.evidence.read_text(encoding="utf-8"))

    def rows(self, change):
        e = copy.deepcopy(self.evidence)
        change(e)
        return check.check(self.chain, {self.t.id: self.t}, e, **RULES)

    def test_a_malformed_claim_is_the_validators_problem_not_the_nodes(self):
        h = "a" * 64
        for name in (f"bob:{'9' * 5000}:{h}", f"bob:-1:{h}", f"bob:10:{h[:-1]}", "bob", f"b\x1b[2Jb:10:{h}", f"bob:999999:{h}", f"bob:\u0661:{h}"):
            with self.subTest(name[:20]):
                rows = self.rows(lambda e, name=name: e["claims"].update({name: None}))
                self.assertEqual([r.level for r in rows], ["problem"])
                self.assertIn("claim", rows[0].text)

    def test_a_weight_too_large_for_a_number_is_a_problem(self):
        self.assertEqual(self.rows(lambda e: e["weights"].update({"1": 10**400}))[0].level, "problem")
        self.assertIn("problem", [r.level for r in self.rows(lambda e: e["rounds"][-1][1].update({"1": 10**400}))])

    def test_evidence_cannot_write_to_the_terminal(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = check.report([check.Row("problem", "a\x1b[1A\x1b[2K\rb\nok        weights: equal \u202e")])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue().count("\n"), 2)
        self.assertTrue(all(c.isprintable() for c in out.getvalue().replace("\n", "")))

    def test_only_claims_on_chain_are_kept_from_a_peer(self):
        self.miner(2, "bob", COPY, block=20, serve=False)
        name = next(f"bob:20:{parse_commit(t)}" for _, h, _, t in self.chain.commits if h == "bob")
        peer = Path(self.dir.name) / "peer.json"
        peer.write_text(json.dumps({"claims": {name: {"spec": "x"}, **{f"x{i}:1:{'a' * 64}": {"spec": "x"} for i in range(50)}}}), encoding="utf-8")
        self.v.peers = [peer]
        self.v.step()
        self.assertEqual(list(self.v.shared), [name])


if __name__ == "__main__":
    unittest.main()


class UnreadableClaims(NodeCase):
    """Claims only the evidence names. The chain may fail to answer for them, and a validator may have invented them for that."""
    def setUp(self):
        super().setUp()
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.v = self.validator()
        self.v.step()
        self.evidence = json.loads(self.v.evidence.read_text(encoding="utf-8"))
        real = self.chain.commitment

        def commitment(hotkey, block):
            if hotkey in self.unread:
                raise RuntimeError("State discarded")
            return real(hotkey, block)
        self.unread = {"x"}
        self.chain.commitment = commitment

    def rows(self, change=lambda e: None):
        e = copy.deepcopy(self.evidence)
        change(e)
        return check.check(self.chain, {self.t.id: self.t}, e, **RULES)

    def levels(self, rows, text):
        return [r.level for r in rows if text in r.text]

    def test_an_invented_claim_does_not_hide_a_lie(self):
        def lie(e):
            e["claims"]["x:1:" + "0" * 64] = None
            e["weights"]["2"] = e["weights"].pop("1")
        rows = self.rows(lie)
        self.assertEqual(self.levels(rows, "x:1:"), ["unproven"])
        self.assertIn("problem", self.levels(rows, "weights: the rules give"))

    def test_a_finder_that_left_and_cannot_be_read_is_no_lie(self):
        """bob copied alice, who left. With her commitment unreadable the weights look wrong, and they are not."""
        self.chain.commits = [c for c in self.chain.commits if c[1] != "alice"]
        self.chain.block += 1
        self.v.step()
        self.evidence = json.loads(self.v.evidence.read_text(encoding="utf-8"))
        self.assertEqual([r.text for r in self.rows() if r.level == "problem"], [])
        self.unread = {"alice"}
        rows = self.rows()
        self.assertEqual([r.text for r in rows if r.level == "problem"], [])
        self.assertEqual(self.levels(rows, "weights: "), ["unproven"])

    def test_the_reads_for_invented_claims_are_limited(self):
        asked = []
        real = self.chain.commitment
        self.chain.commitment = lambda h, b: (asked.append(h), real(h, b))[1]
        with mock.patch.object(check, "LEFT_READS", 5):
            rows = self.rows(lambda e: e["claims"].update({f"y{i}:1:" + "0" * 64: None for i in range(50)}))
        self.assertEqual(sum(h.startswith("y") for h in asked), 5)
        self.assertEqual(self.levels(rows, "45 more"), ["unproven"])

    def test_a_verdict_before_the_seeds_exist_is_a_problem(self):
        name = next(n for n in self.evidence["claims"] if n.startswith("bob:"))
        self.chain.block_hash = mock.Mock(side_effect=RuntimeError("no such block"))
        late = {**self.evidence, "block": 25, "claims": {name: self.evidence["claims"][name]}}
        self.chain.block = 25
        rows = check.check(self.chain, {self.t.id: self.t}, late, **RULES)
        self.assertEqual(self.levels(rows, "before its seeds"), ["problem"])


class BrokenState(NodeCase):
    def test_a_broken_state_file_is_put_aside_and_the_pay_is_the_same(self):
        """A machine can stop in the middle of a write. Everything that decides pay can be read from the chain again."""
        self.miner(1, "alice", COPY, block=10)
        v = self.validator()
        paid = v.step()
        good = v.state.read_text(encoding="utf-8")
        parts = json.loads(good)
        [name] = parts["settled"]
        inside = [{**parts, **change} for change in (
            {"rounds": [5]}, {"rounds": [[]]}, {"rounds": [[1, [2]]]}, {"settled": {name: 5}}, {"settled": {name: [["k", "x", []]]}},
            {"settled": {"alice": []}}, {"seen": {"alice": "x"}}, {"last": {"alice": None}}, {"tried": {name: "x"}}, {"specs": {}},
            {"specs": {name: 5}}, {"before": {"alice:10": 5}}, {"pending": {name: 5}})]
        for broken in (*map(json.dumps, inside), "", good[:40], "[]", '{"settled": []}', '{"rounds": {}}', '{"since": "x"}', "\0" * 50):
            with self.subTest(broken[-90:]), redirect_stdout(io.StringIO()) as out:
                v.state.write_text(broken, encoding="utf-8")
                again = self.validator()
                self.assertIn("could not be read", out.getvalue())
                self.assertEqual(v.state.with_suffix(".broken").read_text(encoding="utf-8"), broken)
                self.assertEqual(again.step(), paid)
