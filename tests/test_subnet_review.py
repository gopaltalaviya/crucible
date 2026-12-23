"""Regression tests for attacks on the subnet's own incentive code."""
import json
import socket
import threading
import time
import unittest
from pathlib import Path

from crucible.subnet.judge import judge
from crucible.subnet.protocol import ProtocolError
from crucible.subnet.score import Ledger
from crucible.subnet.spec import parse_spec
from crucible.subnet.targets import load_target
from crucible.subnet.validator import fetch
from crucible.subnet.verify import seeds_from
from tests.test_subnet_node import COPY, NodeTest

ROOT = Path(__file__).resolve().parent.parent / "examples"


def raw_server(reply: bytes, drip: float = 0.0):
    """A TCP server that answers every connection with fixed bytes, optionally one byte at a time."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()

    def loop():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            try:
                c.recv(4096)
                if drip:
                    for b in reply:
                        c.sendall(bytes([b]))
                        time.sleep(drip)
                else:
                    c.sendall(reply)
            except OSError:
                pass
            finally:
                c.close()
    threading.Thread(target=loop, daemon=True).start()
    return s, f"http://127.0.0.1:{s.getsockname()[1]}"


def http(body: bytes, status: str = "200 OK", extra: str = "") -> bytes:
    return f"HTTP/1.0 {status}\r\nContent-Length: {len(body)}\r\n{extra}\r\n".encode() + body


class LedgerOrderTest(unittest.TestCase):
    def test_same_block_pays_once(self):
        led = Ledger()
        led.credit("k", "a", 2.0, block=10)
        led.credit("k", "b", 2.0, block=10)
        self.assertEqual(sorted(c for _, _, c in led.credits()), [0.0, 2.0])

    def test_withheld_earlier_commit_revokes_later_credit(self):
        led = Ledger()
        led.credit("k", "partner", 2.0, block=200)
        led.credit("k", "withholder", 2.0, block=100)
        paid = {h: c for _, h, c in led.credits()}
        self.assertEqual(paid, {"withholder": 2.0, "partner": 0.0})


class JudgeAbuseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = load_target(ROOT / "weak_subnet", "weak")
        cls.seeds = seeds_from("0x" + "33" * 32)

    def spec(self, groups):
        return parse_spec(json.dumps({"v": 1, "target": self.t.id, "groups": groups}), self.t.limits)

    def test_duplicate_groups_give_one_finding(self):
        fs = judge(self.t, self.spec([{"name": "c1", "kind": "output_copier"},
                                      {"name": "c2", "kind": "output_copier"}]), self.seeds)
        self.assertEqual(len({f.key for f in fs}), len(fs))

    def test_padding_shielded_by_a_dummy_colluder_is_removed(self):
        plain = judge(self.t, self.spec([{"name": "g", "kind": "output_copier"}]), self.seeds)
        padded = judge(self.t, self.spec([
            {"name": "p", "kind": "junk"},
            {"name": "c", "kind": "colluder", "stake": 1, "targets": ["g", "p"]},
            {"name": "g", "kind": "output_copier"}]), self.seeds)
        key = plain[0].key
        self.assertIn(key, [f.key for f in padded if f.group == "g"])


class FetchTest(unittest.TestCase):
    def test_deep_json_is_refused_not_raised(self):
        s, url = raw_server(http(b"[" * 20000))
        try:
            with self.assertRaises(ProtocolError):
                fetch(url, "a" * 64, allow_private=True)
        finally:
            s.close()

    def test_garbage_status_is_refused(self):
        s, url = raw_server(b"NONSENSE\r\n\r\n")
        try:
            with self.assertRaises((ProtocolError, OSError)):
                fetch(url, "a" * 64, allow_private=True)
        finally:
            s.close()

    def test_slow_drip_hits_total_deadline(self):
        s, url = raw_server(http(b"{}" * 2000), drip=0.05)
        try:
            t0 = time.monotonic()
            with self.assertRaises(OSError):
                fetch(url, "a" * 64, allow_private=True, deadline=1.0)
            self.assertLess(time.monotonic() - t0, 3.0)
        finally:
            s.close()

    def test_redirect_is_not_followed(self):
        s, url = raw_server(http(b"", "302 Found", "Location: http://169.254.169.254/\r\n"))
        try:
            with self.assertRaises(ProtocolError):
                fetch(url, "a" * 64, allow_private=True)
        finally:
            s.close()

    def test_private_address_refused_by_default(self):
        for url in ["http://127.0.0.1:8091", "http://169.254.169.254", "http://10.0.0.5:80", "http://[::1]:80"]:
            with self.assertRaises(ProtocolError):
                fetch(url, "a" * 64)


class ValidatorAbuseTest(NodeTest):
    def serve_raw(self, uid, hotkey, reply, block=10):
        s, url = raw_server(reply)
        self.addCleanup(s.close)
        self.chain.commits.append((uid, hotkey, block, "crucible:1:" + "b" * 64))
        self.chain.urls[uid] = url

    def test_hostile_replies_do_not_stop_weights(self):
        self.serve_raw(3, "evil1", http(b"[" * 20000))
        self.serve_raw(4, "evil2", http(json.dumps({"spec": '{"target": []}', "nonce": ""}).encode()))
        self.miner(1, "alice", COPY, block=12)
        self.validator().step()
        self.assertIn(1, self.chain.weights)

    def test_chain_error_is_retried_not_settled(self):
        self.miner(1, "alice", COPY, block=10)
        real = self.chain.block_hash
        self.chain.block_hash = lambda n: (_ for _ in ()).throw(RuntimeError("pruned"))
        with self.assertRaises(RuntimeError):
            self.validator().step()
        self.assertIsNone(self.chain.weights)        # nothing is set on a guess
        self.chain.block_hash = real
        self.validator().step()
        self.assertIn(1, self.chain.weights)

    def test_a_recommit_keeps_the_finding_before_it(self):
        self.miner(1, "alice", COPY, block=20)
        self.chain.block = 300
        self.validator().step()
        first = self.chain.weights
        self.assertIn(1, first)
        self.chain.commits.clear()
        self.miner(1, "alice", [{"name": "j", "kind": "junk"}], block=290)   # the chain now shows only this one
        self.chain.block = 310
        self.validator().step()
        self.assertEqual(self.chain.weights, first)


if __name__ == "__main__":
    unittest.main()
