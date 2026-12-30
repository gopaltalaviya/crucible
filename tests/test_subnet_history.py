"""The chain shows one commitment per hotkey. A validator reads what each one replaced, so a later commitment never
hides an earlier finding, and it pays nobody on a history it has not finished reading."""

import io
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from crucible.subnet import validator as node
from crucible.subnet.miner import make_server, on_chain
from crucible.subnet.protocol import DELAY, DEPTH, ProtocolError, parse_commit
from crucible.subnet.spec import NONCE_BYTES
from crucible.subnet.validator import WINDOW, Validator, fetch
from tests.test_subnet_node import COPY, JUNK, NodeCase
from tests.test_subnet_review import http, raw_server

A = "a" * 64
RING = [{"name": "r", "kind": "sybil", "count": 3}]


@contextmanager
def slow_judging():
    """Every replay takes a whole turn's time on the validator's clock, so a turn is one spec."""
    skipped, judge = [0.0], node.findings_of

    def slow(*a):
        skipped[0] += node.DEADLINE
        return judge(*a)
    clock = SimpleNamespace(monotonic=lambda: time.monotonic() + skipped[0])
    with mock.patch.object(node, "findings_of", slow), mock.patch.object(node, "time", clock):
        yield


class HistoryCase(NodeCase):
    def again(self, uid, hotkey, groups, block):
        """The hotkey commits another spec from the same folder; the chain shows only the new one."""
        self.chain.commits = [c for c in self.chain.commits if c[1] != hotkey]
        url = self.chain.urls.get(uid)
        text = self.miner(uid, hotkey, groups, block, serve=False)
        if url:
            self.chain.urls[uid] = url
        return text

    def fresh(self, name="late", **kw):
        kw = {"allow_private": True, **kw}
        return Validator(self.chain, {self.t.id: self.t}, Path(self.dir.name) / f"{name}.json", burn_uid=0, cap=50.0, **kw)

    def rounds(self, v, n=6):
        for _ in range(n):
            w = v.step()
        return w


class PayTest(HistoryCase):
    def test_a_second_finding_keeps_the_first_and_a_waiting_copy_gets_nothing(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.chain.block = 200
        early = self.fresh("early")
        first = self.rounds(early)[1]
        self.again(1, "alice", RING, block=100)
        w = self.rounds(early)
        self.assertGreater(w[1], first)
        self.assertNotIn(2, w)
        self.assertEqual(self.rounds(self.fresh()), w)      # a validator that joins later agrees

    def test_a_copy_is_never_paid_while_a_late_validator_catches_up(self):
        self.miner(1, "alice", JUNK, block=5)
        self.again(1, "alice", COPY, block=10)
        self.again(1, "alice", RING, block=60)
        self.miner(2, "bob", COPY, block=20)
        self.chain.block = 200
        v = self.fresh()
        for _ in range(5):
            self.assertNotIn(2, v.step())
        self.assertGreater(v.step().get(1, 0), 0)

    def test_an_unreadable_history_sets_no_weights_and_is_tried_again(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.again(1, "alice", JUNK, block=60)
        read, v = self.chain.commitment, self.fresh()

        def down(hotkey, block):
            raise ConnectionError("no archive node")
        self.chain.commitment = down
        for _ in range(3):
            with self.assertRaises(ConnectionError):
                v.step()
        self.assertIsNone(self.chain.weights)
        self.chain.commitment = read
        w = self.rounds(v)
        self.assertGreater(w.get(1, 0), 0)
        self.assertNotIn(2, w)

    def test_a_node_that_limits_history_reads_is_caught_up_with_across_restarts(self):
        self.miner(1, "alice", COPY, block=10)
        for i in range(DEPTH - 1):
            self.again(1, "alice", JUNK, block=20 + i)
        read = self.chain.commitment
        for _ in range(DEPTH):                      # each run is a new process that gets one read
            left = [1]

            def limited(hotkey, block, left=left):
                if not left:
                    raise ConnectionError("rate limit")
                left.pop()
                return read(hotkey, block)
            self.chain.commitment = limited
            try:
                self.fresh().step()
            except ConnectionError:
                continue
            break
        else:
            self.fail("never caught up")

    def test_old_blocks_are_read_once_for_hotkeys_that_hold_other_data(self):
        for block in (10, 20, 30):
            self.chain.record("other", block, "other data")
        self.chain.commits.append((3, "other", 30, "other data"))
        v = self.fresh()
        v.step()
        self.chain.commitment = lambda *a: self.fail("read twice")
        v.step()

    def test_a_hotkey_that_leaves_and_returns_is_not_waited_for_again(self):
        self.miner(1, "alice", COPY, block=30)
        self.chain.block = 200
        for i in range(DEPTH):
            self.again(2, "mallory", JUNK, block=1 + i)       # older than alice's, never served
        v = self.fresh()
        self.assertIn(1, self.rounds(v, DEPTH))
        shown = self.chain.commits
        for _ in range(2):
            self.chain.commits = [c for c in shown if c[1] != "mallory"]
            self.assertIn(1, v.step())
            self.chain.commits = shown
            self.assertIn(1, v.step())

    def test_no_weights_are_set_until_the_first_pass_over_old_commitments_is_done(self):
        self.miner(2, "mallory", JUNK, block=1)
        for i in range(1, 6):
            self.again(2, "mallory", JUNK, block=1 + i)       # all served, and each has to be judged
        self.miner(1, "alice", COPY, block=30)
        self.chain.block = 200
        with slow_judging():
            for _ in range(5):
                self.assertEqual(self.fresh().step(), {})          # also across restarts
                self.assertIsNone(self.chain.weights)
            self.assertIn(1, self.fresh().step())
        self.assertIn(1, self.chain.weights)

    def test_new_commitments_cannot_keep_a_new_validator_waiting(self):
        self.miner(1, "alice", COPY, block=10)
        self.chain.block = 200
        v = self.fresh()
        for turn in range(3):
            for i in range(2 * node.BUDGET):
                self.again(50 + i, f"s{i}", JUNK, block=190 + 30 * turn)
            v.step()
            self.chain.block += 30
        self.assertIn(1, self.chain.weights)

    def test_a_running_validator_never_pays_a_copy_before_it_tried_the_original(self):
        self.miner(3, "carol", JUNK, block=10)
        self.chain.block = 200
        v = self.fresh()
        self.assertEqual(v.step(), {0: 1.0})                   # caught up
        self.miner(1, "alice", JUNK, block=205)
        self.again(1, "alice", COPY, block=210)
        self.miner(2, "bob", COPY, block=215)
        self.chain.block = 300
        with slow_judging():
            self.assertEqual(v.step(), {0: 1.0})               # alice's turn went to her older commitment
            w = v.step()
        self.assertIn(1, w)
        self.assertNotIn(2, w)

    def test_a_hotkey_that_left_is_not_paid_and_not_judged_again_when_it_returns(self):
        self.miner(1, "alice", COPY, block=10)
        v = self.fresh()
        w = v.step()
        self.assertIn(1, w)
        shown, self.chain.commits = self.chain.commits, []
        self.assertEqual(v.step(), {0: 1.0})
        self.chain.commits = shown
        v._ask = lambda *a: self.fail("judged twice")
        self.assertEqual(v.step(), w)

    def test_a_restart_does_not_start_the_catching_up_over(self):
        self.miner(1, "alice", COPY, block=10)
        self.assertIn(1, self.fresh().step())
        for i in range(2 * node.BUDGET):
            self.again(50 + i, f"s{i}", JUNK, block=110)
        self.chain.block = 200
        self.assertIn(1, self.fresh().step())

    def test_a_silent_or_recommitting_miner_does_not_hold_back_an_earlier_finder(self):
        self.miner(1, "alice", COPY, block=10)
        self.chain.block = 200
        v = self.fresh()
        for turn in range(4):
            self.again(2, "mallory", COPY, block=150 + turn)      # never served
            self.assertGreater(v.step().get(1, 0), 0)

    def test_a_silent_earlier_miner_holds_back_a_finder_for_a_few_rounds_at_most(self):
        for i in range(DEPTH):
            self.again(2, "mallory", COPY, block=1 + i)
        self.chain.urls.pop(2, None)
        self.miner(1, "alice", COPY, block=10)
        self.chain.block = 200
        self.assertGreater(self.rounds(self.fresh(), DEPTH).get(1, 0), 0)

    def test_a_kept_finding_does_not_start_a_new_period(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.again(1, "alice", JUNK, block=100)
        self.chain.block = 10 + 7200 * 5 + 1
        self.assertEqual(self.rounds(self.fresh()), {0: 1.0})

    def test_a_busy_finder_keeps_its_finding_and_the_copy_that_waits_gets_nothing(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=25)
        for i in range(8):
            self.again(1, "alice", JUNK, block=60 + i)
        self.chain.block = 200
        w = self.rounds(self.fresh())
        self.assertIn(1, w)
        self.assertNotIn(2, w)

    def test_a_copy_never_earns_however_late_it_comes(self):
        """The finding's own pay has long ended, and its finder has moved on to other attacks."""
        self.miner(1, "alice", COPY, block=10)
        for i in range(8):
            self.again(1, "alice", JUNK, block=30 + i)
        for windows in (1, 2, 3):
            self.miner(2, "bob", COPY, block=10 + windows * WINDOW - 5)
            self.chain.block = 10 + windows * WINDOW + 200
            self.assertEqual(self.rounds(self.fresh(f"v{windows}")), {0: 1.0}, windows)

    def test_a_finding_is_never_pushed_out_and_every_validator_agrees(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=15)
        self.chain.block = 200
        early = self.fresh("early")
        self.assertIn(1, self.rounds(early))
        for i in range(DEPTH + 5):
            self.again(1, "alice", JUNK, block=20 + i)
        w = self.rounds(early)
        self.assertIn(1, w)
        self.assertNotIn(2, w)
        self.assertEqual(self.rounds(self.fresh()), w)

    def test_a_finder_cannot_sell_the_same_attack_again_after_its_pay_has_ended(self):
        self.miner(1, "alice", COPY, block=10)
        for i in range(DEPTH):
            self.again(1, "alice", JUNK, block=WINDOW + 20 + i)
        self.again(1, "alice", COPY, block=2 * WINDOW + 100)
        self.miner(2, "bob", COPY, block=2 * WINDOW + 110)
        self.chain.block = 2 * WINDOW + 200
        self.assertEqual(self.rounds(self.fresh()), {0: 1.0})

    def test_only_so_many_commitments_count_in_one_period(self):
        self.miner(1, "alice", JUNK, block=20)
        for i in range(1, DEPTH):
            self.again(1, "alice", JUNK, block=20 + i)
        self.again(1, "alice", COPY, block=100)         # one too many
        self.chain.block = 200
        self.assertEqual(self.rounds(self.fresh()), {0: 1.0})
        self.again(1, "alice", COPY, block=WINDOW + 60)     # a new period
        self.chain.block = WINDOW + 200
        self.assertIn(1, self.rounds(self.fresh("later")))

    def test_slow_answers_that_do_not_help_hold_a_finder_back_no_longer_than_silence(self):
        skipped = [0.0]

        def slow(url, digest, allow_private=False, deadline=node.DEADLINE):
            if url == "slow":
                skipped[0] += deadline
                raise ProtocolError("reply is not JSON")
            return fetch(url, digest, allow_private, deadline)
        for i in range(5):
            self.again(2, "mallory", COPY, block=1 + i)
        self.chain.urls[2] = "slow"
        self.miner(1, "alice", COPY, block=30)
        self.chain.block = 200
        clock = SimpleNamespace(monotonic=lambda: time.monotonic() + skipped[0])
        with mock.patch.object(node, "fetch", slow), mock.patch.object(node, "time", clock):
            self.assertIn(1, self.fresh().step())

    def test_a_turn_is_measured_in_time_so_many_worthless_specs_cost_no_more_rounds(self):
        self.miner(2, "mallory", JUNK, block=1)
        for i in range(1, 6):
            self.again(2, "mallory", JUNK, block=1 + i)
        self.miner(1, "alice", COPY, block=30)
        self.chain.block = 200
        self.assertIn(1, self.fresh().step())

    def test_judging_that_takes_long_does_not_count_the_rest_as_tried(self):
        self.miner(1, "alice", JUNK, block=10)
        self.again(1, "alice", COPY, block=20)
        self.miner(2, "bob", COPY, block=30)
        with slow_judging():
            v = self.fresh()
            self.assertEqual(v.step(), {})
            self.assertEqual(v.tried, {})
            w = v.step()
        self.assertIn(1, w)
        self.assertNotIn(2, w)

    def test_a_silent_hotkey_costs_one_turn_whatever_it_committed(self):
        for i in range(DEPTH):
            self.again(2, "mallory", COPY, block=1 + i)
        self.chain.urls[2] = "http://127.0.0.1:9"        # nothing listens there
        self.miner(1, "alice", COPY, block=10)
        self.chain.block = 200
        self.assertGreater(self.fresh().step().get(1, 0), 0)

    def test_a_spec_a_miner_lost_does_not_delay_the_others_it_still_has(self):
        lost = parse_commit(self.miner(1, "alice", JUNK, block=5))
        self.again(1, "alice", COPY, block=10)
        (Path(self.dir.name) / "alice" / f"{lost}.json").unlink()
        self.miner(2, "bob", COPY, block=20)
        w = self.fresh().step()
        self.assertIn(1, w)
        self.assertNotIn(2, w)

    def test_a_node_error_does_not_count_as_a_try(self):
        self.miner(1, "alice", COPY, block=10)
        v, good = self.fresh(), self.chain.block_hash

        def down(n):
            raise ConnectionError("node")
        self.chain.block_hash = down
        with self.assertRaises(ConnectionError):
            v.step()
        self.assertEqual((v.tried, v.last), ({}, {}))
        self.chain.block_hash = good
        self.assertIn(1, v.step())

    def test_commitments_of_another_kind_are_skipped_not_fatal(self):
        self.miner(1, "alice", COPY, block=10)
        self.chain.record("alice", 30, "other data")
        self.again(1, "alice", JUNK, block=60)
        self.assertIn(1, self.rounds(self.fresh()))

    def test_state_survives_a_restart_without_reading_or_judging_again(self):
        self.miner(1, "alice", COPY, block=10)
        self.again(1, "alice", RING, block=60)
        w = self.rounds(self.fresh())
        again = self.fresh()
        again._ask = lambda *a: self.fail("judged twice")
        self.chain.commitment = lambda *a: self.fail("read twice")
        self.assertEqual(again.step(), w)


class UpgradeTest(HistoryCase):
    """The specs a validator was given outlive its verdicts, so a finder that is offline during an upgrade does not lose to its copier."""

    def offline_finder(self):
        self.miner(1, "alice", COPY, block=10)
        self.miner(2, "bob", COPY, block=20)
        self.chain.block = 200
        v = self.fresh("v")
        paid = self.rounds(v)
        self.assertIn(1, paid)
        self.chain.urls[1] = "http://127.0.0.1:9"       # nobody answers there
        return v, paid

    def test_new_rules_judge_again_without_asking_the_miners(self):
        v, paid = self.offline_finder()
        with mock.patch.object(node, "RULES", node.RULES + 1):
            self.assertEqual(self.rounds(self.fresh("v")), paid)
        self.assertEqual(v.state.with_suffix(".broken").exists(), False)

    def test_specs_wait_for_their_turn_after_new_rules(self):
        _, paid = self.offline_finder()
        with mock.patch.object(node, "RULES", node.RULES + 1), mock.patch.object(node, "BUDGET", 1):
            v = self.fresh("v")
            v.last["alice"] = 200       # bob's turn comes first, so alice's spec has to be kept for a round
            v.last["bob"] = 100
            self.assertEqual(self.rounds(v), paid)

    def test_a_broken_state_takes_the_specs_from_its_own_evidence(self):
        v, paid = self.offline_finder()
        v.state.write_text("{", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.rounds(self.fresh("v")), paid)


class ReplyTest(HistoryCase):
    """Only the committed spec itself settles a commitment."""

    def test_a_bad_reply_does_not_settle_an_honest_commitment(self):
        self.miner(1, "alice", COPY, block=10)
        good, v = self.chain.urls[1], self.fresh()
        wrong = json.dumps({"spec": json.dumps({"v": 1, "target": self.t.id, "groups": JUNK}), "nonce": "00" * NONCE_BYTES})
        for reply in (http(b"", "404 Not Found"), http(b"not json"), http(b"{}"), http(wrong.encode())):
            s, self.chain.urls[1] = raw_server(reply)
            self.assertEqual(v.step(), {0: 1.0})
            s.close()
        for url in ("http://0.0.0.0:0", "http://[::1", "http://2001:db8::1:8091", "http://127.0.0.1:99999"):
            self.chain.urls[1] = url
            self.assertEqual(v.step(), {0: 1.0}, url)
        self.chain.urls[1] = good
        self.assertGreater(v.step().get(1, 0), 0)

    def test_a_malformed_address_is_refused(self):
        for url in ("http://[::1", "http://2001:db8::1:8091", "http://127.0.0.1:99999"):
            with self.assertRaises(ProtocolError, msg=url):
                fetch(url, A, allow_private=True)

    def test_a_validator_does_not_fetch_private_addresses_by_default(self):
        self.miner(1, "alice", COPY, block=10)
        self.assertEqual(self.fresh(allow_private=False).step(), {0: 1.0})
        self.assertIn(1, self.fresh("local").step())

    def test_a_contained_attack_is_judged_once(self):
        self.miner(1, "alice", JUNK, block=10)
        v = self.fresh()
        v.step()
        with mock.patch.object(node, "fetch", side_effect=AssertionError("fetched again")):
            self.assertEqual(v.step(), {0: 1.0})


class ServeTest(HistoryCase):
    """A spec stays private until its commitment is too old to be beaten."""

    def test_on_chain_lists_only_settled_commitments_old_and_new(self):
        first = self.miner(1, "alice", COPY, block=10, serve=False)
        second = self.again(1, "alice", RING, block=60)
        a, b = parse_commit(first), parse_commit(second)
        for block, want in ((10 + DELAY - 1, set()), (10 + DELAY, {a}), (60 + DELAY - 1, {a}), (60 + DELAY, {a, b})):
            self.chain.block = block
            self.assertEqual(set(on_chain(self.chain, "alice", {})), want, block)

    def test_a_node_without_old_state_still_releases_the_newest_spec(self):
        self.miner(1, "alice", COPY, block=10, serve=False)
        newest = parse_commit(self.again(1, "alice", RING, block=60))
        self.chain.block, read, out = 200, self.chain.commitment, []

        def recent(hotkey, block):
            if block < 100:
                raise ConnectionError("state discarded")
            return read(hotkey, block)
        self.chain.commitment = recent
        with self.assertRaises(ConnectionError):
            for digest in on_chain(self.chain, "alice", {}):
                out.append(digest)
        self.assertEqual(out, [newest])

    def test_a_running_miner_reads_old_blocks_once(self):
        self.miner(1, "alice", COPY, block=10, serve=False)
        self.again(1, "alice", RING, block=60)
        self.chain.block, read, blocks, known = 200, self.chain.commitment, [], {}

        def counted(hotkey, block):
            blocks.append(block)
            return read(hotkey, block)
        self.chain.commitment = counted
        for _ in range(3):
            self.assertEqual(len(list(on_chain(self.chain, "alice", known))), 2)
        self.assertEqual(blocks.count(200), 3)
        self.assertEqual(len(blocks), 3 + 2)

    def test_an_unreleased_spec_is_not_served(self):
        digest = parse_commit(self.miner(1, "alice", COPY, block=10, serve=False))
        released = set()
        server = make_server(Path(self.dir.name) / "alice", "127.0.0.1", 0, released)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/spec/{digest}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url)  # noqa: S310
            self.assertEqual(e.exception.code, 404)
            e.exception.close()
            released.add(digest)
            with urllib.request.urlopen(url) as r:  # noqa: S310
                self.assertEqual(r.status, 200)
        finally:
            server.shutdown()
            server.server_close()


class LoopTest(unittest.TestCase):
    def test_a_failed_round_is_reported_and_the_next_one_runs(self):
        from crucible.subnet.cli import run_rounds
        calls = []

        class V:
            def step(self):
                calls.append(1)
                if len(calls) == 1:
                    raise RuntimeError("node down")
                return {0: 1.0}
        self.assertEqual(run_rounds(V(), interval=0, limit=2), 0)
        self.assertEqual(len(calls), 2)
        calls.clear()
        self.assertEqual(run_rounds(V(), interval=0, limit=1), 1)

    def test_catching_up_does_not_wait_the_full_interval(self):
        from crucible.subnet import cli
        replies = [{}, {}, {0: 1.0}, {0: 1.0}]
        v = mock.Mock(step=lambda: replies.pop(0))
        with mock.patch.object(cli.time, "sleep") as sleep:
            cli.run_rounds(v, interval=360, limit=4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 1, 360])


if __name__ == "__main__":
    unittest.main()
