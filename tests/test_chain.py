"""Chain mode against a stand-in chain. The live check against a real local chain is at the bottom."""

import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path

import numpy as np

from crucible import chain
from crucible.chain import Backend, ChainError, Snapshot, check_endpoint, run_on_chain, settings_for
from crucible.cli import main
from crucible.scenario import load_scenario, override
from crucible.sim import World
from crucible.yuma import YumaParams, epoch

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
WEAK = EXAMPLES / "weak_subnet" / "scenario.toml"
NEAR = EXAMPLES / "near_copy_subnet" / "scenario.toml"


class FakeChain(Backend):
    START_POOL = 1000.0
    """A chain that behaves like a subnet: an owner at uid 0, a pool that sells stake with
    slippage, permits handed out at epochs, weights that persist, and Yuma at every epoch.
    Knobs let a test make it misbehave."""

    def __init__(self, owner_stake=0.0, kappa_shift=0.0, epochs_per_wait=1, slow_weights=False,
                 permits=True, block_time=0.25, duplicate_uid=False, stake_gain=2.0, deaf_to=None,
                 sneak_epoch=False, broken_numbers=None, dead_pool=False, miner_gain=0.0, forced_version=None):
        self.forced_version = forced_version
        self.stake_gain, self.deaf_to, self.sneak_epoch = stake_gain, deaf_to, sneak_epoch
        self.broken_numbers, self.dead_pool, self.miner_gain = broken_numbers, dead_pool, miner_gain
        self.owner_stake, self.kappa_shift, self.epochs_per_wait = owner_stake, kappa_shift, epochs_per_wait
        self.slow_weights, self.permits, self.block_time, self.duplicate_uid = slow_weights, permits, block_time, duplicate_uid
        self.calls, self.block, self.last_epoch = [], 100, 100

    def connect(self):
        self.calls.append("connect")
        return {"endpoint": "ws://127.0.0.1:9944", "block_time": self.block_time}

    def create_subnet(self, settings):
        self.settings = settings
        self.stake = np.array([self.owner_stake])
        self.permit = np.array([self.owner_stake > 0])
        self.weights = np.zeros((1, 1))
        self.bonds = None
        self.consensus = self.incentive = self.dividends = np.zeros(1)
        self.pool_tao, self.pool_alpha = self.START_POOL, self.START_POOL
        self.calls.append("create")
        return 7

    def register(self, netuid, count):
        first = self.stake.size
        n = first + count
        self.stake = np.concatenate([self.stake, np.zeros(count)])
        self.permit = np.concatenate([self.permit, np.zeros(count, dtype=bool)])
        grown = np.zeros((n, n))
        grown[:first, :first] = self.weights
        self.weights = grown
        self.consensus = self.incentive = self.dividends = np.zeros(n)
        self.calls.append(f"register {count}")
        uids = list(range(first, n))
        if self.duplicate_uid:
            uids[-1] = uids[0]
        return uids

    def buy_stake(self, netuid, uid, amount):
        # The stand-in pool delivers less than asked, and a larger order loses more.
        got = 0.0 if self.dead_pool is True else amount * (1.0 - 0.5 * amount / self.pool_alpha)
        self.pool_alpha -= got
        self.stake[uid] += got
        if self.dead_pool == "skewed":
            self.stake[1] += amount                 # every order also lands on a neuron that should hold none
        self.calls.append(f"stake {uid}")

    def pool(self, netuid):
        return self.pool_alpha

    def sell_stake(self, netuid, uid, amount):
        self.stake[uid] -= amount
        self.pool_alpha += amount
        self.calls.append(f"unstake {uid}")

    def set_weights(self, netuid, uid, uids, weights):
        if not self.permit[uid]:
            raise ChainError(f"uid {uid} has no permit")
        if abs(sum(weights) - 1.0) > 1e-9 or min(weights) < 0:
            raise ChainError("weights must be normalised")
        self.calls.append(f"weights {uid}")
        if uid == self.deaf_to and self.weights[uid].sum() > 0:
            return                                  # accepted, but the first weights stay
        self.weights[uid] = 0.0
        self.weights[uid, uids] = np.round(np.array(weights) * 65535) / 65535  # u16 on chain
        if self.slow_weights:
            self._epoch()

    def epoch_block(self, netuid):
        return self.last_epoch

    def _epoch(self):
        params = YumaParams(kappa=min(1.0, self.settings.kappa + self.kappa_shift), alpha=self.settings.alpha,
                            bonds_penalty=self.settings.bonds_penalty, max_validators=self.settings.max_validators,
                            validator_share=self.settings.validator_share,
                            version=self.forced_version or self.settings.version,
                            liquid_alpha=self.settings.liquid_alpha and not self.forced_version,
                            alpha_low=self.settings.alpha_low, alpha_high=self.settings.alpha_high,
                            alpha_steepness=self.settings.alpha_steepness)
        result = epoch(self.weights, self.stake, self.bonds, params,
                       prev_consensus=self.consensus if self.bonds is not None else None)
        self.bonds = result.bonds
        self.consensus, self.incentive, self.dividends = result.consensus, result.incentive, result.dividends
        self.stake = self.stake + self.stake_gain * result.dividends   # dividends are staked
        self.stake = self.stake + self.miner_gain * result.incentive   # and so is miner pay
        if self.broken_numbers == "nan":
            self.incentive = np.full_like(self.incentive, np.nan)
        elif self.broken_numbers == "zero":
            self.incentive = np.zeros_like(self.incentive)
        if self.permits:
            self.permit = self.stake > 0
        self.block += self.settings.tempo
        self.last_epoch = self.block

    def close(self):
        self.calls.append("close")

    def wait_epoch(self, netuid):
        if self.sneak_epoch and any(c.startswith("weights") for c in self.calls):
            self._epoch()                           # one ran just before the wait began
        self._epoch()
        block = self.last_epoch
        for _ in range(self.epochs_per_wait - 1):
            self._epoch()
        self.calls.append("epoch")
        return block

    def snapshot(self, netuid):
        return Snapshot(self.last_epoch, self.stake.copy(), self.permit.copy(), self.consensus.copy(),
                        self.incentive.copy(), self.dividends.copy(), self.weights.copy())


def on_fake(path=NEAR, epochs=6, rebalance=True, **knobs):
    fake = FakeChain(**knobs)
    return run_on_chain(load_scenario(path), fake, epochs=epochs, rebalance=rebalance), fake


class EndpointTest(unittest.TestCase):
    def test_local_endpoints_pass(self):
        for endpoint in ("ws://127.0.0.1:9944", "ws://127.0.0.1:9945", "ws://[::1]:9944"):
            self.assertEqual(check_endpoint(endpoint), endpoint)
        self.assertEqual(check_endpoint("ws://127.0.0.1"), "ws://127.0.0.1:9944")
        self.assertEqual(check_endpoint("ws://127.0.0.1:9944/"), "ws://127.0.0.1:9944")

    def test_anything_else_is_refused(self):
        for endpoint in ("wss://entrypoint-finney.opentensor.ai:443", "ws://10.0.0.5:9944", "ws://127.0.0.1.example.org:9944",
                         "ws://example.org/?x=127.0.0.1", "http://127.0.0.1:9944", "finney", "", "ws://[bad",
                         "ws://localhost:9944", "wss://127.0.0.1:9944", "ws://127.0.0.2:9944", "ws://0.0.0.0:9944",
                         "ws://user@127.0.0.1:9944", "ws://127.0.0.1:9944@example.org", "ws://127.0.0.1:9944#@example.org",
                         "ws://127.0.0.1:9944/?x=1", "ws://127.0.0.1:9944/rpc", "ws://127.0.0.1:99999"):
            with self.assertRaises(ChainError, msg=endpoint):
                check_endpoint(endpoint)

    def test_the_real_backend_refuses_before_it_connects(self):
        with self.assertRaisesRegex(ChainError, "local development chain"):
            chain.SubtensorBackend("wss://test.finney.opentensor.ai:443")


class SettingsTest(unittest.TestCase):
    def test_tempo_leaves_room_for_every_validator(self):
        s = settings_for(load_scenario(WEAK), validators=6, block_time=0.25, tempo=None)
        self.assertGreaterEqual(s.tempo * 0.25, 6 * chain.SECONDS_PER_WEIGHT_CALL)
        self.assertEqual(settings_for(load_scenario(WEAK), 6, 12.0, None).tempo, 20)

    def test_settings_come_from_the_scenario(self):
        s = settings_for(load_scenario(WEAK), 6, 0.25, 40)
        self.assertEqual((s.kappa, s.alpha, s.bonds_penalty, s.validator_share, s.tempo), (0.5, 0.1, 1.0, 0.5, 40))

    def test_bad_tempo(self):
        for tempo in (0, 9, 50_001):
            with self.assertRaisesRegex(ChainError, "tempo"):
                settings_for(load_scenario(WEAK), 6, 0.25, tempo)


class RunOnChainTest(unittest.TestCase):
    def test_a_faithful_chain_agrees_with_the_model(self):
        r, _ = on_fake(WEAK, epochs=8)
        self.assertEqual(r.disagreements, [])
        self.assertTrue(r.same_ranking)
        self.assertLess(r.incentive_gap, 1e-3)
        self.assertLess(r.dividends_gap, 1e-3)
        self.assertTrue(r.model_holds and r.agrees)
        self.assertEqual((r.netuid, r.epochs, len(r.gaps)), (7, 8, 8))

    def test_a_late_joiner_gets_the_same_verdict_on_chain_as_offline(self):
        # the chain run must keep per-epoch pay so the joiner is measured on the epochs it validated
        import tomllib

        from crucible.scenario import build
        raw = tomllib.loads(WEAK.read_text(encoding="utf-8"))
        raw.setdefault("yuma", {})["alpha"] = 1.0
        raw["group"] = [g for g in raw["group"] if g.get("kind") == "honest"]
        raw["group"].append({"name": "late", "kind": "late_joiner", "stake": 4000, "join": 10})
        r = run_on_chain(build(raw, WEAK), FakeChain(), epochs=12)
        late = next(v for v in r.offline if v.group == "late")
        self.assertTrue(late.profits, late.detail)
        self.assertEqual(r.disagreements, [])

    def test_pay_on_chain_is_close_to_the_offline_prediction(self):
        r, _ = on_fake(WEAK, epochs=8)
        for o, c in zip(r.offline, r.chain, strict=True):
            self.assertEqual((o.group, o.kind), (c.group, c.kind))
            self.assertAlmostEqual(o.total, c.total, delta=0.05, msg=o.group)
        self.assertAlmostEqual(sum(c.total for c in r.chain), 8.0, places=6)

    def test_order_of_operations(self):
        _, fake = on_fake(NEAR, epochs=2)
        calls = fake.calls
        self.assertEqual(calls[:3], ["connect", "create", "register 13"])
        first_epoch, first_weights = calls.index("epoch"), next(i for i, c in enumerate(calls) if c.startswith("weights"))
        last_stake = max(i for i, c in enumerate(calls) if c.startswith("stake"))
        self.assertLess(last_stake, first_epoch)       # stake, then the warm-up epoch that grants permits,
        self.assertLess(first_epoch, first_weights)    # and only then weights
        self.assertEqual(calls.count("epoch"), 1 + 2)
        self.assertEqual(sum(c.startswith("weights") for c in calls), 2 * 4)

    def test_stake_reaches_the_scenario_proportions_despite_slippage(self):
        r, fake = on_fake(WEAK, epochs=1)
        self.assertLessEqual(r.stake_error, chain.STAKE_TOLERANCE)
        self.assertEqual(sum(c.startswith("stake") for c in fake.calls), 6)     # one buy each, which lands unevenly
        self.assertGreater(sum(c.startswith("unstake") for c in fake.calls), 0) # and the excess is sold again
        self.assertGreater(fake.stake[14:].sum(), 0.8 * 600.0)

    def test_validators_come_after_miners(self):
        _, fake = on_fake(NEAR, epochs=1)
        setters = {int(c.split()[1]) for c in fake.calls if c.startswith("weights")}
        self.assertEqual(setters, {10, 11, 12, 13})    # uid 0 is the owner, 1 to 9 the miners

    def test_the_owner_stake_is_reported_and_modelled(self):
        r, fake = on_fake(NEAR, epochs=4, owner_stake=60.0, stake_gain=0.0)
        self.assertAlmostEqual(r.outside_stake, 60.0 / fake.stake.sum(), delta=1e-6)
        self.assertGreater(r.outside_stake, 0.08)
        self.assertLess(r.incentive_gap, 1e-3)      # the model check includes the owner's stake

    def test_a_chain_that_runs_another_consensus_is_caught(self):
        # Non-evaluating stake plus a colluder sits between kappa 0.5 and 0.9: the two chains pay differently.
        scenario = load_scenario(WEAK)
        r = run_on_chain(scenario, FakeChain(kappa_shift=0.4), epochs=6)
        self.assertFalse(r.model_holds)
        self.assertFalse(r.agrees)
        self.assertGreater(max(r.incentive_gap, r.dividends_gap), chain.MODEL_TOLERANCE)

    def test_a_different_verdict_is_named(self):
        # Colluder and copier hold 5000 of 9000: a majority at kappa 0.5 (offline), not at 0.9 (this chain).
        scenario = override(load_scenario(WEAK), "colluder.stake", 4000)
        r = run_on_chain(scenario, FakeChain(kappa_shift=0.4), epochs=6)
        self.assertTrue(r.disagreements)
        self.assertFalse(r.agrees)
        offline = {v.group: v for v in r.offline}
        on_chain = {v.group: v for v in r.chain}
        for group in offline:
            differs = offline[group].profits != on_chain[group].profits
            self.assertEqual(differs, group in r.disagreements, group)

    def test_the_model_check_uses_the_stake_the_epoch_ran_on(self):
        # Dividends are staked, so stake moves a lot every epoch here. The check still holds because
        # it feeds the model the stake from before each epoch, not after it.
        r, _ = on_fake(WEAK, epochs=6, stake_gain=400.0, rebalance=False)
        self.assertLess(r.incentive_gap, 1e-3)
        self.assertLess(r.dividends_gap, 1e-3)

    def test_an_epoch_that_slips_in_before_the_wait_stops_the_run(self):
        with self.assertRaisesRegex(ChainError, "second epoch"):
            on_fake(NEAR, epochs=2, sneak_epoch=True)

    def test_weights_the_chain_did_not_take_stop_the_run(self):
        with self.assertRaisesRegex(ChainError, "not the weights sent"):
            on_fake(NEAR, epochs=3, deaf_to=11)

    def test_a_validator_that_stops_voting_stops_the_run(self):
        # The copier replays a consensus of all zeros once nothing is backed; on chain its old weights would stay.
        scenario = load_scenario(WEAK)
        original = World.weights

        def weights(world):
            rows = original(world)
            if world.epochs_done > 1:
                rows[0] = 0.0
            return rows
        try:
            World.weights = weights
            with self.assertRaisesRegex(ChainError, "not the weights sent"):
                run_on_chain(scenario, FakeChain(), epochs=3)
        finally:
            World.weights = original

    def test_an_epoch_with_no_weights_pays_validators_by_stake_on_both_sides(self):
        # No validator sets weights, so the chain has no incentive and no dividends: it pays the whole
        # emission by stake (measured on a local chain), and chain mode must count that, as the model does.
        scenario = load_scenario(WEAK)
        original = World.weights
        try:
            World.weights = lambda world: np.zeros_like(original(world))
            r = run_on_chain(scenario, FakeChain(), epochs=1)
        finally:
            World.weights = original
        total = sum(g.stake * g.count for g in scenario.groups if g.role == "validator")
        for side in (r.offline, r.chain):
            for v in side:
                g = next(x for x in scenario.groups if x.name == v.group)
                expected = g.stake * g.count / total if g.role == "validator" else 0.0
                self.assertAlmostEqual(v.total, expected, delta=chain.STAKE_TOLERANCE * expected + 1e-12, msg=v.group)

    def test_numbers_that_are_not_numbers_stop_the_run(self):
        with self.assertRaisesRegex(ChainError, "sums to nan|not numbers"):
            on_fake(NEAR, epochs=2, broken_numbers="nan")

    def test_an_epoch_without_a_result_stops_the_run(self):
        with self.assertRaisesRegex(ChainError, "sums to 0.000"):
            on_fake(NEAR, epochs=2, broken_numbers="zero")

    def test_stake_that_never_arrives_stops_the_run(self):
        with self.assertRaisesRegex(ChainError, "holds no stake"):
            on_fake(NEAR, epochs=2, dead_pool=True)

    def test_stake_that_stays_out_of_proportion_stops_the_run(self):
        class Lopsided(FakeChain):
            def buy_stake(self, netuid, uid, amount):
                super().buy_stake(netuid, uid, amount)
                if uid != 10:
                    self.stake[10] += 0.4 * amount  # every order for another validator also feeds this one

            def sell_stake(self, netuid, uid, amount):
                self.calls.append(f"unstake {uid}")  # and nothing can be sold back
        with self.assertRaisesRegex(ChainError, r"stake proportions on chain \(off by \d+\.\d%\)"):
            run_on_chain(load_scenario(NEAR), Lopsided(), epochs=2)

    def test_yuma_3_and_liquid_alpha_reach_the_chain_and_the_model_check(self):
        three = override(load_scenario(WEAK), "yuma.version", 3)
        liquid = override(three, "yuma.liquid_alpha", True)
        for scenario in (three, liquid):
            fake = FakeChain()
            r = run_on_chain(scenario, fake, epochs=6)
            self.assertEqual((fake.settings.version, fake.settings.liquid_alpha), (3, scenario.yuma.liquid_alpha))
            self.assertLess(max(r.incentive_gap, r.dividends_gap), 1e-9)
            self.assertTrue(r.agrees)

    def test_a_chain_on_the_other_yuma_version_fails_the_model_check(self):
        # A subnet left on classic Yuma while the scenario says Yuma 3: with stake that moves, dividends part ways.
        three = override(load_scenario(WEAK), "yuma.version", 3)
        r = run_on_chain(three, FakeChain(forced_version=2, stake_gain=400.0), epochs=8, rebalance=False)
        self.assertGreater(r.dividends_gap, 1e-3)
        same = run_on_chain(three, FakeChain(stake_gain=400.0), epochs=8, rebalance=False)
        self.assertLess(same.dividends_gap, 1e-9)

    def test_stake_is_trimmed_every_epoch_to_the_scenarios_proportions(self):
        def validators(r):
            return {v.group: v.total for v in r.chain if v.role == "validator"}
        drifting, _ = on_fake(WEAK, epochs=8, stake_gain=20.0, rebalance=False)
        held, fake = on_fake(WEAK, epochs=8, stake_gain=20.0)
        self.assertGreater(drifting.stake_error, 0.05)
        self.assertLessEqual(held.stake_error, chain.STAKE_TOLERANCE)
        self.assertGreater(sum(c.startswith("unstake") for c in fake.calls), 6)
        first_weights = next(i for i, c in enumerate(fake.calls) if c.startswith("weights"))
        self.assertFalse(any(c.startswith("stake") for c in fake.calls[first_weights:]))   # nothing is bought after the first spread
        self.assertLess(fake.stake[10:].sum(), 600.0 * 1.2)                           # so total stake stays near what was asked for
        offline = {v.group: v.total for v in held.offline if v.role == "validator"}
        off = lambda r: max(abs(validators(r)[g] - offline[g]) for g in offline)      # noqa: E731
        self.assertLess(off(held), off(drifting) / 3)
        self.assertLess(off(held), 0.02)

    def test_a_calm_chain_is_not_trimmed(self):
        _, fake = on_fake(WEAK, epochs=4, stake_gain=0.0)
        first_weights = next(i for i, c in enumerate(fake.calls) if c.startswith("weights"))
        self.assertFalse(any("stake" in c for c in fake.calls[first_weights:]))

    def test_an_epoch_during_the_trim_stops_the_run(self):
        class Slow(FakeChain):
            def sell_stake(self, netuid, uid, amount):
                super().sell_stake(netuid, uid, amount)
                if any(c.startswith("weights") for c in self.calls) and not getattr(self, "slipped", False):
                    self.slipped = True
                    self.stake_gain = 0.0           # the slipped epoch leaves the proportions alone
                    self._epoch()
        with self.assertRaisesRegex(ChainError, "while stake was being trimmed"):
            run_on_chain(load_scenario(WEAK), Slow(stake_gain=20.0), epochs=4)

    def test_an_epoch_leaves_time_for_the_trim(self):
        with_top_up = settings_for(load_scenario(WEAK), 6, 0.25, None)
        without = settings_for(load_scenario(WEAK), 6, 0.25, None, rebalance=False)
        self.assertGreaterEqual(with_top_up.tempo * 0.25, 2 * 6 * chain.SECONDS_PER_WEIGHT_CALL)
        self.assertLess(without.tempo, with_top_up.tempo)

    def test_a_small_pool_gets_a_smaller_stake_instead_of_a_failure(self):
        # The pool a new subnet starts with follows the chain's registration price, which moves.
        class Thin(FakeChain):
            START_POOL = 80.0
        fake, lines = Thin(), []
        r = run_on_chain(load_scenario(WEAK), fake, epochs=3, log=lines.append)
        self.assertTrue(r.agrees)
        self.assertAlmostEqual(fake.stake[14:].sum(), 40.0, delta=4.0)      # half of what the pool holds
        self.assertTrue(any("pool holds 80.0" in line and "40.0" in line for line in lines), lines)
        lines = []
        run_on_chain(load_scenario(WEAK), FakeChain(), epochs=1, log=lines.append)
        self.assertFalse(any("pool holds" in line for line in lines))

    def test_an_epoch_between_reading_the_chain_and_setting_weights_stops_the_run(self):
        class Moved(FakeChain):
            def epoch_block(self, netuid):
                return super().epoch_block(netuid) + 5      # the chain has moved on since the snapshot
        for rebalance in (True, False):
            with self.assertRaisesRegex(ChainError, "an epoch ran before the weights were set"):
                run_on_chain(load_scenario(NEAR), Moved(), epochs=2, rebalance=rebalance)

    def test_a_trim_that_does_not_work_stops_the_run(self):
        class Stuck(FakeChain):
            def sell_stake(self, netuid, uid, amount):
                if any(c.startswith("weights") for c in self.calls):
                    self.calls.append(f"unstake {uid}")     # accepted, nothing sold
                else:
                    super().sell_stake(netuid, uid, amount)
        with self.assertRaisesRegex(ChainError, "could not hold the scenario's stake proportions"):
            run_on_chain(load_scenario(WEAK), Stuck(stake_gain=20.0), epochs=4)

    def test_trimming_never_sells_everything_or_dust(self):
        class Recorder(Backend):
            def __init__(self):
                self.sold = []

            def sell_stake(self, netuid, uid, amount):
                self.sold.append((uid, amount))
        target = np.array([1.0, 1.0, 2.0])
        r = Recorder()
        with self.assertRaisesRegex(ChainError, "holds no stake"):
            chain._trim_stake(r, 1, [5, 6, 7], target, np.array([0.0, 5.0, 9.0]))
        self.assertEqual(r.sold, [])
        for bad in (np.array([np.nan, 5.0, 9.0]), np.array([5.0, np.inf, 9.0])):
            with self.assertRaises(ChainError):
                chain._trim_stake(r, 1, [5, 6, 7], target, bad)
        chain._trim_stake(r, 1, [5, 6, 7], target, np.array([100.0, 100.00001, 200.0]))
        self.assertEqual(r.sold, [])                          # a difference this small is left alone
        chain._trim_stake(r, 1, [5, 6, 7], target, np.array([100.0, 130.0, 200.0]))
        self.assertEqual([uid for uid, _ in r.sold], [6])
        self.assertAlmostEqual(r.sold[0][1], 30.0)

    def test_an_empty_or_unreadable_pool_stops_the_run(self):
        for depth in (0.0, 0.5, float("nan"), float("inf"), -3.0):
            class Odd(FakeChain):
                START_POOL = depth
            fake = Odd()
            with self.assertRaisesRegex(ChainError, "pool"):
                run_on_chain(load_scenario(NEAR), fake, epochs=1)
            self.assertFalse(any(c.startswith("stake") for c in fake.calls), depth)

    def test_the_first_failure_is_the_one_reported(self):
        class BadClose(FakeChain):
            def close(self):
                raise ChainError("could not restore the admin window")
        with self.assertRaisesRegex(ChainError, "permit"):
            run_on_chain(load_scenario(NEAR), BadClose(permits=False), epochs=1)
        with self.assertRaisesRegex(ChainError, "could not restore"):
            run_on_chain(load_scenario(NEAR), BadClose(), epochs=1)      # a clean run still reports it

    def test_block_time_must_be_a_positive_number(self):
        for bad in (0.0, -1.0, float("nan"), float("inf")):
            with self.assertRaisesRegex(ChainError, "block time"):
                settings_for(load_scenario(WEAK), 6, bad, None)

    def test_stake_bounds(self):
        for stake in (0.0, -5.0, 801.0, float("nan"), float("inf")):
            fake = FakeChain()
            with self.assertRaisesRegex(ChainError, "stake must be"):
                run_on_chain(load_scenario(NEAR), fake, epochs=2, total_stake=stake)
            self.assertEqual(fake.calls, [])          # refused before the chain is touched

    def test_the_backend_is_closed_after_success_and_after_failure(self):
        _, fake = on_fake(NEAR, epochs=1)
        self.assertEqual(fake.calls[-1], "close")
        fake = FakeChain(permits=False)
        with self.assertRaises(ChainError):
            run_on_chain(load_scenario(NEAR), fake, epochs=1)
        self.assertEqual(fake.calls[-1], "close")

    def test_stake_drift_is_reported_at_its_worst(self):
        calm, _ = on_fake(WEAK, epochs=6, stake_gain=0.0)
        drifting, _ = on_fake(WEAK, epochs=6, stake_gain=400.0, rebalance=False)
        self.assertLessEqual(calm.stake_error, chain.STAKE_TOLERANCE)
        self.assertGreater(drifting.stake_error, 0.05)
        paid, _ = on_fake(WEAK, epochs=6, miner_gain=50.0)
        self.assertGreater(paid.outside_stake, 0.2)   # miners' pay is stake no scenario validator holds
        self.assertLess(calm.outside_stake, 1e-9)

    def test_the_gap_does_not_shrink_with_the_size_of_the_subnet(self):
        a, b = np.zeros(200), np.zeros(200)
        a[:100], b[100:] = 0.01, 0.01
        self.assertAlmostEqual(chain.distance(a, b), 1.0)       # disjoint payouts, each entry only 0.01 apart
        self.assertAlmostEqual(chain.distance(a, a), 0.0)

    def test_validator_benchmark_uses_the_stake_held_on_chain(self):
        r, fake = on_fake(WEAK, epochs=4, stake_gain=0.0)
        honest = next(v for v in r.chain if v.group == "honest-validators")
        self.assertAlmostEqual(honest.score, honest.benchmark, places=9)
        self.assertAlmostEqual(honest.score * fake.stake[15:19].sum(), honest.total, delta=1e-6 * honest.total)
        self.assertNotAlmostEqual(honest.score * 4000.0, honest.total, delta=0.5 * honest.total)   # not the scenario's figures

    def test_ranking(self):
        r, _ = on_fake(WEAK, epochs=4)
        self.assertTrue(chain.same_ranking(r.offline, r.chain))
        miners = [v for v in r.chain if v.role == "miner"]
        top, low = max(miners, key=lambda v: v.per_neuron), min(miners, key=lambda v: v.per_neuron)
        swapped = [replace(v, per_neuron=low.per_neuron) if v is top else replace(v, per_neuron=top.per_neuron) if v is low else v
                   for v in r.chain]
        self.assertFalse(chain.same_ranking(r.offline, swapped))
        next_low = sorted(miners, key=lambda v: v.per_neuron)[1]
        tied = [replace(v, per_neuron=next_low.per_neuron + 1e-9) if v is low else v for v in r.chain]
        self.assertTrue(chain.same_ranking(r.offline, tied))      # a tie is not a swap
        across = [replace(v, per_neuron=0.0) if v.role == "validator" else v for v in r.chain]
        self.assertTrue(chain.same_ranking(r.offline, across))    # miners are not ranked against validators

    def test_weights_split_over_two_epochs_stop_the_run(self):
        with self.assertRaisesRegex(ChainError, "an epoch ran while weights"):
            on_fake(NEAR, epochs=2, slow_weights=True)

    def test_a_missed_epoch_stops_the_run(self):
        with self.assertRaisesRegex(ChainError, "second epoch"):
            on_fake(NEAR, epochs=2, epochs_per_wait=2)

    def test_no_permit_stops_the_run(self):
        with self.assertRaisesRegex(ChainError, "permit"):
            on_fake(NEAR, epochs=2, permits=False)

    def test_bad_uids_stop_the_run(self):
        with self.assertRaisesRegex(ChainError, "distinct uids"):
            on_fake(NEAR, epochs=2, duplicate_uid=True)

    def test_epoch_bounds(self):
        for epochs in (0, 501):
            with self.assertRaisesRegex(ChainError, "epochs"):
                on_fake(NEAR, epochs=epochs)

    def test_copiers_see_the_chains_consensus(self):
        # With the chain on another kappa the weight copier replays what the chain revealed, so its
        # stored weights differ from a run on a faithful chain.
        a = FakeChain()
        b = FakeChain(kappa_shift=0.4)
        for fake in (a, b):
            run_on_chain(load_scenario(WEAK), fake, epochs=3)
        copier = 1 + 14 + 4      # owner, 14 miners, 4 honest validators
        self.assertFalse(np.allclose(a.weights[copier], b.weights[copier]))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.r, _ = on_fake(WEAK, epochs=4)

    def test_text(self):
        text = chain.format_chain(self.r)
        self.assertIn("offline verdict", text)
        self.assertIn("Verdicts: 5 of 5 the same offline and on chain", text)
        self.assertIn("(holds, tolerance 2%)", text)
        self.assertIn("They are not token amounts.", text)
        self.assertIn("neurons that are not the scenario's validators", text)
        self.assertNotIn("differs", text)

    def test_text_marks_a_difference(self):
        flipped = [replace(v, profits=not v.profits) if v.group == "copycat" else v for v in self.r.chain]
        text = chain.format_chain(replace(self.r, chain=flipped, disagreements=["copycat"], same_ranking=False))
        self.assertIn("<- differs", text)
        self.assertIn("4 of 5 the same", text)
        self.assertIn("(differ: copycat)", text)
        self.assertIn("Ranking by pay per neuron: different", text)

    def test_json(self):
        data = chain.chain_json(self.r)
        self.assertEqual(data["netuid"], 7)
        self.assertEqual(len(data["gaps"]), 4)
        self.assertTrue(data["agrees"] and data["model_holds"])
        self.assertEqual([v["group"] for v in data["chain"]], [v["group"] for v in data["offline"]])
        self.assertEqual(data["settings"]["kappa"], 0.5)


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_refuses_a_public_chain(self):
        code, out, err = self.run_cli("chain", str(NEAR), "--endpoint", "wss://entrypoint-finney.opentensor.ai:443")
        self.assertEqual(code, 2)
        self.assertIn("local development chain", err)
        self.assertEqual(out, "")

    def test_runs_and_fails_on_mismatch(self):
        original = chain.SubtensorBackend
        try:
            chain.SubtensorBackend = lambda endpoint: FakeChain()
            code, out, _ = self.run_cli("chain", str(NEAR), "--epochs", "3", "--fail-on-mismatch")
            self.assertEqual(code, 0)
            self.assertIn("epoch 3/3", out)
            self.assertIn("Verdicts: 1 of 1", out)
            chain.SubtensorBackend = lambda endpoint: FakeChain(kappa_shift=0.4)
            code, _, _ = self.run_cli("chain", str(WEAK), "--epochs", "6", "--fail-on-mismatch")
            self.assertEqual(code, 1)
            code, _, _ = self.run_cli("chain", str(WEAK), "--epochs", "6")
            self.assertEqual(code, 0)
        finally:
            chain.SubtensorBackend = original

    def test_options_reach_the_run(self):
        original, made = chain.SubtensorBackend, []

        def backend(endpoint):
            made.append((endpoint, FakeChain()))
            return made[-1][1]
        with tempfile.TemporaryDirectory() as folder:
            out_file = Path(folder) / "chain.json"
            try:
                chain.SubtensorBackend = backend
                code, _, _ = self.run_cli("chain", str(NEAR), "--epochs", "2", "--tempo", "40", "--stake", "300",
                                          "--endpoint", "ws://127.0.0.1:9945", "--json", str(out_file))
                self.assertEqual(code, 0)
                code, _, _ = self.run_cli("chain", str(WEAK), "--epochs", "3", "--no-rebalance")
                self.assertEqual(code, 0)
                self.assertEqual(made[-1][1].settings.tempo, settings_for(load_scenario(WEAK), 6, 0.25, None, rebalance=False).tempo)
                code, _, err = self.run_cli("chain", str(NEAR), "--stake", "5000")
                self.assertEqual(code, 2)
                self.assertIn("stake must be", err)
            finally:
                chain.SubtensorBackend = original
            endpoint, fake = made[0]
            self.assertEqual(endpoint, "ws://127.0.0.1:9945")
            self.assertEqual(fake.settings.tempo, 40)
            self.assertAlmostEqual(fake.stake[10:].sum(), 300.0, delta=40.0)
            data = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual((data["epochs"], data["settings"]["tempo"], data["agrees"]), (2, 40, True))


class StubSdk:
    """Just enough of the bittensor package to exercise SubtensorBackend.connect without a chain."""

    def __init__(self, sudo=chain.ALICE, kind="Local"):
        self.sudo, self.kind, self.writes, self.made = sudo, kind, [], 0
        stub = self

        class Substrate:
            def chain_type(self):
                return stub.kind

        class Subtensor:
            block = 5

            def __init__(self, endpoint):
                stub.made += 1
                self.endpoint = endpoint
                self._client = types.SimpleNamespace(_substrate=Substrate())

            def _call(self, value):
                return value

            def query(self, item):
                return stub.sudo

            def block_time(self):
                return 0.25

            def execute(self, *a, **k):
                stub.writes.append("execute")

            def submit_call(self, *a, **k):
                stub.writes.append("submit_call")

        self.modules = {
            "bittensor": types.SimpleNamespace(Subtensor=Subtensor),
            "bittensor.calls": types.SimpleNamespace(),
            "bittensor.storage": types.SimpleNamespace(Sudo=types.SimpleNamespace(Key="sudo-key")),
            "bittensor.keyfiles": types.SimpleNamespace(Keypair=types.SimpleNamespace(create_from_uri=lambda uri: uri)),
        }
        self.modules["bittensor"].calls = self.modules["bittensor.calls"]
        self.modules["bittensor"].storage = self.modules["bittensor.storage"]


class SpendingTest(unittest.TestCase):
    """The development account's money is bounded per run."""

    def backend(self, balance_tao):
        b = chain.SubtensorBackend("ws://127.0.0.1:9944")
        b.sent = []
        b.balance = balance_tao * b.RAO
        b.budget = b.balance // 2
        b.alice = types.SimpleNamespace(ss58_address="alice")
        b.keys = {uid: types.SimpleNamespace(ss58_address=f"hot{uid}") for uid in range(8)}
        b.calls = types.SimpleNamespace(SubtensorModule=types.SimpleNamespace(
            add_stake=lambda hotkey, netuid, rao: ("add", hotkey, rao), remove_stake=lambda hotkey, netuid, rao: ("remove", hotkey, rao)))
        b.sub = types.SimpleNamespace(
            read=lambda name, **kw: {"tao_in": 1000 * b.RAO, "alpha_in": 500 * b.RAO},
            submit_call=lambda call, signer: b.sent.append(call))
        b._ok = lambda what, result: None
        return b

    def test_a_buy_pays_the_pools_current_price(self):
        b = self.backend(10_000)
        b.buy_stake(3, 1, 50.0)
        self.assertEqual(b.sent, [("add", "hot1", 100 * b.RAO)])      # 2 TAO per unit of stake

    def test_buys_stop_at_half_the_starting_balance_in_total(self):
        b = self.backend(1_000)
        for uid in range(4):
            b.buy_stake(3, uid, 60.0)                                  # 120 TAO each
        with self.assertRaisesRegex(ChainError, "cannot afford"):
            b.buy_stake(3, 4, 60.0)                                    # would pass 500
        self.assertEqual(len(b.sent), 4)

    def test_a_sale_is_exact_and_dust_is_not_sent(self):
        b = self.backend(1_000)
        b.sell_stake(3, 2, 12.5)
        b.sell_stake(3, 2, 0.0000001)
        self.assertEqual(b.sent, [("remove", "hot2", int(12.5 * b.RAO))])


class ConnectTest(unittest.TestCase):
    def connect(self, stub, env=None):
        clean = {k: v for k, v in os.environ.items() if k.upper() not in chain.PROXY_VARIABLES}
        with mock.patch.dict(sys.modules, stub.modules), mock.patch.dict(os.environ, {**clean, **(env or {})}, clear=True):
            return chain.SubtensorBackend("ws://127.0.0.1:9944").connect()

    def test_a_local_development_chain_is_accepted(self):
        stub = StubSdk()
        self.assertEqual(self.connect(stub), {"endpoint": "ws://127.0.0.1:9944", "block_time": 0.25})
        self.assertEqual(stub.writes, [])
        self.assertEqual(self.connect(StubSdk(kind="Development"))["block_time"], 0.25)

    def test_another_sudo_key_is_refused_without_a_write(self):
        stub = StubSdk(sudo="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty")
        with self.assertRaisesRegex(ChainError, "not a local development chain"):
            self.connect(stub)
        self.assertEqual(stub.writes, [])

    def test_a_live_network_behind_a_local_node_is_refused(self):
        stub = StubSdk(kind="Live")
        with self.assertRaisesRegex(ChainError, "chain type Live"):
            self.connect(stub)
        self.assertEqual(stub.writes, [])

    def test_a_proxy_is_refused_before_connecting(self):
        for name in ("ALL_PROXY", "https_proxy", "WS_PROXY", "http_proxy"):
            stub = StubSdk()
            with self.assertRaisesRegex(ChainError, f"(?i)proxy; unset .*{name}"):   # names fold case on Windows
                self.connect(stub, {name: "http://proxy.example:3128"})
            self.assertEqual(stub.made, 0, name)

    def test_a_missing_sdk_says_how_to_install_it(self):
        with mock.patch.dict(sys.modules, {"bittensor": None}):
            with self.assertRaisesRegex(ChainError, r"crucible-subnet\[chain\]"):
                chain.SubtensorBackend("ws://127.0.0.1:9944").connect()

    def test_close_restores_every_setting_even_if_one_fails(self):
        backend = chain.SubtensorBackend("ws://127.0.0.1:9944")
        done = []

        def fails():
            raise RuntimeError("node went away")
        backend.restore = [("the admin window", lambda: done.append("window")), ("the stake threshold", fails)]
        with self.assertRaisesRegex(ChainError, "could not restore the stake threshold"):
            backend.close()
        self.assertEqual(done, ["window"])
        self.assertEqual(backend.restore, [])
        backend.close()      # nothing left to do


@unittest.skipUnless(os.environ.get("CRUCIBLE_CHAIN"), "set CRUCIBLE_CHAIN=ws://127.0.0.1:9944 to run against a local chain")
class LiveChainTest(unittest.TestCase):
    def test_near_copy_example_on_a_real_local_chain(self):
        r = run_on_chain(load_scenario(NEAR), chain.SubtensorBackend(os.environ["CRUCIBLE_CHAIN"]), epochs=3)
        self.assertTrue(r.model_holds, (r.incentive_gap, r.dividends_gap))
        self.assertEqual(r.disagreements, [])
        self.assertLessEqual(r.stake_error, chain.STAKE_TOLERANCE)
        self.assertLess(r.outside_stake, 0.01)


class ChainPageTest(unittest.TestCase):
    """crucible chain --html: the comparison as the same self-contained page as the offline report."""

    @classmethod
    def setUpClass(cls):
        from crucible.page import render_chain_html
        cls.render = staticmethod(render_chain_html)
        r, _ = on_fake(WEAK, epochs=4)
        cls.data = chain.chain_json(r)
        cls.page = render_chain_html(cls.data)

    def test_states_the_outcome_and_every_group(self):
        self.assertIn("The chain agrees with the model", self.page)
        for v in self.data["offline"]:
            self.assertIn(v["group"], self.page)
        self.assertEqual(self.page.count('<tr class="epoch">'), 4)

    def test_a_disagreement_is_named(self):
        data = json.loads(json.dumps(self.data))
        data.update(disagreements=["copycat"], agrees=False)
        data["chain"][4]["profits"] = not data["offline"][4]["profits"]
        page = self.render(data)
        self.assertIn("The chain and the model disagree", page)
        self.assertIn("differ: copycat", page)
        self.assertIn("4 of 5 verdicts the same", page)
        self.assertEqual(page.count("<td>differs</td>"), 1)

    def test_self_contained_with_a_pinned_csp(self):
        import base64
        import hashlib
        import re
        self.assertNotRegex(self.page, r"(?i)https?://|<(link|iframe|object|embed)\b|\bsrc=")
        csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', self.page).group(1)
        for kind, body in (("style-src", re.search(r"<style>(.*?)</style>", self.page, re.S).group(1)),
                           ("script-src", re.search(r"<script>(.*?)</script>", self.page, re.S).group(1))):
            digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            self.assertIn(f"{kind} 'sha256-{digest}'", csp)

    def test_escapes_every_value(self):
        data = json.loads(json.dumps(self.data))
        bad = "<img x=1>"
        for side in ("offline", "chain"):
            for field in ("group", "role", "kind"):
                data[side][1][field] = bad
        data.update(endpoint=bad, netuid=bad, epochs=bad, disagreements=[bad], agrees=False)
        data["settings"]["tempo"] = bad
        data["gaps"][0]["epoch"] = bad
        page = self.render(data)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;img x=1&gt;", page)

    def test_cli_writes_the_page(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(chain, "SubtensorBackend", lambda endpoint: FakeChain()):
            out = Path(d) / "chain.html"
            with redirect_stdout(io.StringIO()):
                code = main(["chain", str(WEAK), "--epochs", "3", "--html", str(out)])
            page = out.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("Crucible chain check", page)



class AuditFixesTest(unittest.TestCase):
    def quiet_run(self, scenario=None, **kw):
        return run_on_chain(scenario or load_scenario(WEAK), FakeChain(**kw), epochs=3, log=lambda line: None)

    def test_the_epoch_wait_grows_with_the_tempo(self):
        # 51 blocks of 12 s is 612 s: a fixed 600 s wait timed out before the first epoch
        for tempo, block_time in ((51, 12.0), (50_000, 12.0), (20, 0.25)):
            self.assertGreaterEqual(chain.epoch_timeout(tempo, block_time), 2 * tempo * block_time)
        self.assertGreaterEqual(chain.epoch_timeout(20, 0.25), 600)

    def test_much_stake_outside_the_scenario_is_flagged(self):
        r = self.quiet_run()
        self.assertNotIn("WARNING", chain.format_chain(replace(r, outside_stake=0.05)))
        text = chain.format_chain(replace(r, outside_stake=0.25))
        self.assertIn("WARNING: 25.00% of stake", text)

    def test_self_dealer_verdicts_name_their_offline_baseline(self):
        r = self.quiet_run(override(load_scenario(WEAK), "colluder.kind", "self_dealer"))
        self.assertIn("self-dealing is judged against the model's honest baseline", chain.format_chain(r))
        self.assertNotIn("self-dealing", chain.format_chain(self.quiet_run()))

    def test_an_unexpected_chain_failure_exits_2_not_1(self):
        # exit 1 means "the chain disagrees"; a crash mid-run must not look like that (or like a pass)
        class Broken(FakeChain):
            def snapshot(self, netuid):
                raise RuntimeError("node went away")
        err = io.StringIO()
        with mock.patch.object(chain, "SubtensorBackend", lambda endpoint: Broken()), \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = main(["chain", str(WEAK), "--epochs", "3", "--fail-on-mismatch"])
        self.assertEqual(code, 2)
        self.assertIn("RuntimeError: node went away", err.getvalue())


if __name__ == "__main__":
    unittest.main()
