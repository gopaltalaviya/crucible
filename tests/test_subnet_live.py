"""The whole red-team subnet on a local development chain: real commits, real weights, and one validator that lies.

    CRUCIBLE_CHAIN=ws://127.0.0.1:9944 CRUCIBLE_MINER_IP=<an address of this machine> python -m unittest tests.test_subnet_live

CRUCIBLE_YUMA=3 runs it under Yuma 3 instead of classic Yuma, CRUCIBLE_LIAR=45 gives the liar 45% of the stake instead of 20%, and
CRUCIBLE_REVEAL=1 hides weights for an epoch (commit-reveal; the chain needs internet for the drand randomness beacon). Only throwaway development keys are used, and only on a chain that says it is a development chain."""

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from crucible import chain as chain_mode
from crucible.subnet.btchain import BittensorChain, send_address, send_commit
from crucible.subnet.check import check
from crucible.subnet.miner import make_server, prepare
from crucible.subnet.protocol import DELAY, parse_commit
from crucible.subnet.targets import load_target
from crucible.subnet.validator import Validator

ROOT = Path(__file__).resolve().parent.parent
CAP = 5.0
LIAR = float(os.environ.get("CRUCIBLE_LIAR", "20"))
STAKE = ((100 - LIAR) / 2, (100 - LIAR) / 2, LIAR)        # two honest validators and the liar
REVEAL = os.environ.get("CRUCIBLE_REVEAL") == "1"
COPY = [{"name": "a", "kind": "output_copier"}]
RING = [{"name": "ring", "kind": "sybil", "count": 3}]


@unittest.skipUnless(os.environ.get("CRUCIBLE_CHAIN"), "set CRUCIBLE_CHAIN=ws://127.0.0.1:9944 to run against a local chain")
class LiveSubnetTest(unittest.TestCase):
    def setUp(self):
        self.url = os.environ["CRUCIBLE_CHAIN"]
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.backend = chain_mode.SubtensorBackend(self.url)
        info = self.backend.connect()        # refuses anything that is not a local development chain
        self.addCleanup(self.backend.close)
        self.netuid = self.backend.create_subnet(chain_mode.Settings(
            kappa=0.5, alpha=0.1, bonds_penalty=1.0, max_validators=3, validator_share=0.5,
            tempo=max(20, round((25 if REVEAL else 60) / info["block_time"])), version=int(os.environ.get("CRUCIBLE_YUMA", "2"))))
        if REVEAL:
            admin = self.backend.calls.AdminUtils      # as root: the owner may not change the same setting twice in a row
            self.backend._sudo("commit-reveal period", admin.sudo_set_commit_reveal_weights_interval(self.netuid, 1))
            self.backend._sudo("commit-reveal", admin.sudo_set_commit_reveal_weights_enabled(self.netuid, True))
        self.target = load_target(ROOT / "examples" / "weak_subnet", "weak")

    def wallet(self, uid):
        return chain_mode._HotkeyWallet(self.backend.alice, self.backend.keys[uid])

    def node(self, uid=None):
        c = BittensorChain(self.url, self.netuid)
        c.wallet = None if uid is None else self.wallet(uid)
        return c

    def wait_past(self, chain, block, seconds=900):
        end = time.monotonic() + seconds
        while chain.current_block() < block:
            self.assertLess(time.monotonic(), end, f"block {block} did not come")
            time.sleep(1)

    def miner(self, uid, groups):
        """Commit a spec and serve it, as `crucible subnet commit` and `crucible subnet miner` do."""
        folder = self.root / f"miner{uid}"
        hotkey = self.backend.keys[uid].ss58_address
        text = prepare(folder, json.dumps({"v": 1, "target": self.target.id, "groups": groups}), hotkey, self.target.limits)
        server = make_server(folder, "0.0.0.0", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        send_address(self.backend.sub, self.netuid, self.wallet(uid), os.environ["CRUCIBLE_MINER_IP"], server.server_address[1])
        send_commit(self.backend.sub, self.netuid, self.wallet(uid), text)
        return parse_commit(text)

    def test_the_finder_is_paid_and_a_lying_validator_is_outvoted_and_caught(self):
        burn, finder, copier, ring, *validators = self.backend.register(self.netuid, 7)
        chain_mode._spread_stake(self.backend, self.netuid, validators, np.array(STAKE))      # every buy moves the price, so even it out
        self.miner(finder, COPY)
        self.miner(copier, COPY)
        self.miner(ring, RING)
        reader = self.node()
        self.wait_past(reader, reader.current_block() + DELAY + 5)
        self.backend.wait_epoch(self.netuid)                          # validators get their permits

        nodes = []
        for uid in validators:
            v = Validator(self.node(uid), {self.target.id: self.target}, self.root / f"v{uid}.json", burn_uid=burn, cap=CAP,
                          allow_private=True)
            v.step()
            nodes.append(v)
        honest = nodes[0].step()
        self.assertEqual(honest, nodes[1].step())
        self.assertGreater(honest[finder], 0)
        self.assertGreater(honest[ring], 0)
        self.assertNotIn(copier, honest)

        liar = nodes[2]
        liar.step()
        liar.chain.set_weights({copier: 1.0})

        def rows(evidence, uid):
            return [(r.level, r.text) for r in check(reader, {self.target.id: self.target}, evidence, cap=CAP, burn_uid=burn,
                                                     on_chain=reader.weights_of(uid), lag=reader.weights_lag(),
                                                     allow_private=True)]
        self.assertEqual(reader.weights_lag() > 0, REVEAL)
        if REVEAL:
            self.assertEqual(reader.weights_of(validators[0]), {})
            early = {level for level, _ in rows(json.loads(nodes[0].evidence.read_text(encoding="utf-8")), validators[0])}
            self.assertEqual(early, {"ok", "unproven"})        # nothing to compare yet, and that is no fault
            for _ in range(6):
                self.backend.wait_epoch(self.netuid)
                shown = [reader.weights_of(uid) for uid in validators]
                print("weights shown:", shown)
                if all(shown) and set(shown[2]) == {copier}:
                    break
            else:
                self.fail("the chain did not reveal the weights in six epochs")
        self.backend.wait_epoch(self.netuid)
        for _ in range(2):
            # The honest validators' dividends are staked, which shrinks the liar's share. Sell them, so each epoch starts as planned.
            chain_mode._trim_stake(self.backend, self.netuid, validators, np.array(STAKE), self.backend.snapshot(self.netuid).stake[validators])
            held = self.backend.snapshot(self.netuid).stake[validators]
            held = held / held.sum()
            print("stake going into the epoch:", held.round(4))
            self.assertAlmostEqual(held[2], LIAR / 100, delta=0.01)
            self.backend.wait_epoch(self.netuid)
        after = self.backend.snapshot(self.netuid)
        print(f"\nincentive: finder {after.incentive[finder]:.4f}, ring {after.incentive[ring]:.4f}, "
              f"copier {after.incentive[copier]:.4f}, burn {after.incentive[burn]:.4f}")
        print("dividends per stake:", [round(float(after.dividends[u] / after.stake[u]), 6) for u in validators])
        self.assertGreater(after.incentive[finder], 0)
        self.assertGreater(after.incentive[ring], 0)
        self.assertLess(after.incentive[copier], 1e-4)
        per_stake = [after.dividends[u] / after.stake[u] for u in validators]
        self.assertLess(per_stake[2], 0.5 * min(per_stake[:2]))

        for v in nodes:       # one more round, as a running validator would: a node drops old blocks after a while, a fast one in a minute
            v.step()
        liar.chain.set_weights({copier: 1.0})
        lie = json.loads(liar.evidence.read_text(encoding="utf-8"))
        lie["weights"] = {str(copier): 1.0}
        for v, uid in zip(nodes[:2], validators, strict=False):
            found = rows(json.loads(v.evidence.read_text(encoding="utf-8")), uid)
            self.assertEqual({level for level, _ in found}, {"ok"}, found)
        self.assertIn("problem", {level for level, _ in rows(lie, validators[2])})                    # it publishes its lie
        honest_paper = json.loads(liar.evidence.read_text(encoding="utf-8"))
        hidden = {level for level, _ in rows(honest_paper, validators[2])}                            # or hides it
        self.assertIn("problem", hidden)


if __name__ == "__main__":
    unittest.main()
