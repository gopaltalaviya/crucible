import json
import tempfile
import threading
import unittest
from pathlib import Path

from crucible.subnet.miner import make_server, prepare
from crucible.subnet.protocol import ProtocolError, parse_commit
from crucible.subnet.targets import load_target
from crucible.subnet.validator import Validator

ROOT = Path(__file__).resolve().parent.parent / "examples"
COPY = [{"name": "c", "kind": "output_copier"}]
JUNK = [{"name": "j", "kind": "junk"}]


class FakeChain:
    def __init__(self):
        self.block = 100
        self.commits = []      # (uid, hotkey, block, text)
        self.history = {}      # hotkey -> {block: text}: everything it ever committed
        self.urls = {}
        self.weights = None

    def current_block(self):
        return self.block

    def block_hash(self, n):
        return "0x" + f"{n:064x}"

    def commitments(self, block):
        return list(self.commits)

    def record(self, hotkey, block, text):
        self.history.setdefault(hotkey, {})[block] = text

    def commitment(self, hotkey, block):
        return max(((b, t) for b, t in self.history.get(hotkey, {}).items() if b <= block), default=None)

    def endpoint(self, uid):
        return self.urls.get(uid)

    def set_weights(self, w):
        self.weights = w


class Miner:
    def __init__(self, folder):
        self.server = make_server(folder, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ProtocolTest(unittest.TestCase):
    def test_parse_commit(self):
        self.assertEqual(parse_commit("crucible:1:" + "a" * 64), "a" * 64)
        for bad in ["", "crucible:2:" + "a" * 64, "crucible:1:xyz", "other:1:" + "a" * 64, "crucible:1:" + "A" * 64]:
            with self.assertRaises(ProtocolError):
                parse_commit(bad)


class NodeCase(unittest.TestCase):
    """A validator, a fake chain and miners serving real HTTP on this machine."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.t = load_target(ROOT / "weak_subnet", "weak")
        self.chain = FakeChain()
        self.miners = []

    def tearDown(self):
        for m in self.miners:
            m.close()
        self.dir.cleanup()

    def miner(self, uid, hotkey, groups, block, serve=True):
        folder = Path(self.dir.name) / hotkey
        text = prepare(folder, json.dumps({"v": 1, "target": self.t.id, "groups": groups}), hotkey, self.t.limits)
        self.chain.commits.append((uid, hotkey, block, text))
        self.chain.record(hotkey, block, text)
        if serve:
            m = Miner(folder)
            self.miners.append(m)
            self.chain.urls[uid] = m.url
        return text

    def validator(self):
        return Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / "ledger.json", burn_uid=0, cap=5.0,
                         allow_private=True)


class NodeTest(NodeCase):
    def test_finder_paid_copier_not(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.validator().step()
        self.assertGreater(self.chain.weights.get(1, 0), 0)
        self.assertNotIn(2, self.chain.weights)

    def test_stolen_spec_fails_hash(self):
        text = self.miner(1, "alice", COPY, block=10)
        self.chain.commits.append((2, "bob", 5, text))      # bob commits alice's hash earlier
        self.chain.urls[2] = self.chain.urls[1]
        self.validator().step()
        self.assertNotIn(2, self.chain.weights)
        self.assertIn(1, self.chain.weights)

    def test_unserved_and_contained_burn(self):
        self.miner(1, "alice", COPY, block=10, serve=False)
        self.miner(2, "bob", JUNK, block=10)
        self.validator().step()
        self.assertEqual(self.chain.weights, {0: 1.0})

    def test_seeds_wait_for_future_block(self):
        self.miner(1, "alice", COPY, block=95)    # its seed block is not yet produced
        self.validator().step()
        self.assertEqual(self.chain.weights, {0: 1.0})
        self.chain.block = 200
        self.validator().step()
        self.assertIn(1, self.chain.weights)

    def test_ledger_survives_restart(self):
        self.miner(1, "alice", COPY, block=10)
        self.validator().step()
        first = dict(self.chain.weights)
        self.chain.weights = None
        v = self.validator()
        v.step()
        self.assertEqual(self.chain.weights, first)

    def test_unreachable_miner_is_ignored(self):
        self.miner(1, "alice", COPY, block=10)
        self.chain.urls[1] = "http://127.0.0.1:9"        # nothing listens there
        self.validator().step()
        self.assertEqual(self.chain.weights, {0: 1.0})


if __name__ == "__main__":
    unittest.main()
