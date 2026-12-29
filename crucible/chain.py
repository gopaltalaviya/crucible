"""Replay a scenario on a local subtensor chain and compare it with the offline model.

The same agents that drive the offline run set real weights on a real subnet: the chain's own
epoch decides consensus, incentive and dividends, and the agents see the chain's results (so a
weight copier copies the chain's consensus, not the model's).

For every group it reports the share of emission the offline model predicted from the scenario,
the share the chain's own incentive and dividends give it, and whether both lead to the same
verdict. A further check replays the model on the stake and weights the chain actually held
each epoch and measures how far its incentive and dividends are from the chain's.

Chain mode creates a subnet and changes chain-wide admin settings with the development sudo
key, so it refuses any chain that is not a local development chain.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any
from collections.abc import Callable
from urllib.parse import urlsplit

import numpy as np

from .report import Verdict, verdicts
from .scenario import Scenario, override
from .sim import RunResult, World, run
from .yuma import epoch

ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"  # the development sudo key of a local chain
LOOPBACK = {"127.0.0.1", "::1"}   # addresses, not names: a name can be pointed anywhere
PROXY_VARIABLES = ("ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "WS_PROXY", "WSS_PROXY")
STAKE_TOLERANCE = 0.01     # validators' stake may be this far (relative) from the scenario's proportions
MODEL_TOLERANCE = 0.02     # largest accepted gap between the chain's and the model's incentive or dividends
WEIGHT_TOLERANCE = 0.002   # a stored weight may be this far from the weight sent (the chain stores 16 bits)
SECONDS_PER_WEIGHT_CALL = 3.0


class ChainError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    """What the subnet is set to before the run, taken from the scenario's [yuma] table."""

    kappa: float
    alpha: float
    bonds_penalty: float
    max_validators: int
    validator_share: float
    tempo: int          # blocks per epoch
    version: int = 2    # 2 = classic Yuma, 3 = Yuma 3
    liquid_alpha: bool = False
    alpha_low: float = 0.7
    alpha_high: float = 0.9
    alpha_steepness: float = 1000.0


@dataclass(frozen=True)
class Snapshot:
    """The subnet after an epoch. Arrays are indexed by uid."""

    epoch_block: int
    stake: np.ndarray
    permit: np.ndarray
    consensus: np.ndarray
    incentive: np.ndarray
    dividends: np.ndarray
    weights: np.ndarray       # rows set weights on columns, as stored on chain


class Backend:
    """What chain mode needs from a chain. `SubtensorBackend` is the real one."""

    def connect(self) -> dict:
        """Refuse anything but a local development chain. Return {'endpoint', 'block_time'}."""
        raise NotImplementedError

    def create_subnet(self, settings: Settings) -> int:
        raise NotImplementedError

    def register(self, netuid: int, count: int) -> list[int]:
        """Register `count` new neurons and return their uids in order."""
        raise NotImplementedError

    def buy_stake(self, netuid: int, uid: int, amount: float) -> None:
        """Add about `amount` of the subnet's stake token to this neuron."""
        raise NotImplementedError

    def pool(self, netuid: int) -> float:
        """How much of the subnet's stake token its pool can sell."""
        raise NotImplementedError

    def sell_stake(self, netuid: int, uid: int, amount: float) -> None:
        """Take `amount` of the subnet's stake token away from this neuron."""
        raise NotImplementedError

    def set_weights(self, netuid: int, uid: int, uids: list[int], weights: list[float]) -> None:
        raise NotImplementedError

    def epoch_block(self, netuid: int) -> int:
        """The block of the subnet's last epoch."""
        raise NotImplementedError

    def wait_epoch(self, netuid: int) -> int:
        """Block until the next epoch has run; return its block."""
        raise NotImplementedError

    def snapshot(self, netuid: int) -> Snapshot:
        raise NotImplementedError

    def close(self) -> None:
        """Put back anything chain-wide that was changed. Called once, also after a failure."""


def distance(a: np.ndarray, b: np.ndarray) -> float:
    """How much of the payout two share vectors hand to different neurons: 0 = identical, 1 = disjoint.
    Unlike a largest single difference, it does not shrink as the subnet grows."""
    return 0.5 * float(np.abs(np.asarray(a, dtype=float) - np.asarray(b, dtype=float)).sum())


@dataclass(frozen=True)
class EpochGap:
    epoch: int
    incentive: float      # distance() between the chain and the model on the chain's inputs
    dividends: float


@dataclass(frozen=True)
class ChainResult:
    endpoint: str
    netuid: int
    epochs: int
    settings: Settings
    offline: list[Verdict]
    chain: list[Verdict]
    gaps: list[EpochGap]
    stake_error: float                 # largest relative distance from the scenario's stake proportions, any epoch
    outside_stake: float               # largest share of stake not held by the scenario's validators, any epoch
    disagreements: list[str] = field(default_factory=list)   # groups whose verdict differs
    same_ranking: bool = True

    @property
    def incentive_gap(self) -> float:
        return max((g.incentive for g in self.gaps), default=0.0)

    @property
    def dividends_gap(self) -> float:
        return max((g.dividends for g in self.gaps), default=0.0)

    @property
    def model_holds(self) -> bool:
        return max(self.incentive_gap, self.dividends_gap) <= MODEL_TOLERANCE

    @property
    def agrees(self) -> bool:
        return not self.disagreements and self.model_holds


OUTSIDE_STAKE_WARNING = 0.10   # above this share, the subnet the chain ran is no longer quite the scenario


def epoch_timeout(tempo: int, block_time: float) -> float:
    """Seconds to wait for one epoch: two full tempos and a margin, never less than ten minutes."""
    return max(600.0, 2 * tempo * block_time + 60.0)


def check_endpoint(endpoint: str) -> str:
    """Only a loopback address, written as an address. Returns the endpoint rebuilt from its parts,
    so nothing the check did not look at (a name to resolve, a user, a path, a fragment) reaches the SDK."""
    refusal = ChainError(f"chain mode only runs against a local development chain (ws://127.0.0.1:9944), not {endpoint!r}")
    try:
        parts = urlsplit(endpoint)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise refusal from None
    if (parts.scheme != "ws" or host not in LOOPBACK or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment or "#" in endpoint or "?" in endpoint):
        raise refusal
    return f"ws://{'[::1]' if host == '::1' else host}:{port or 9944}"


def settings_for(scenario: Scenario, validators: int, block_time: float, tempo: int | None,
                 rebalance: bool = True) -> Settings:
    y = scenario.yuma
    if not (math.isfinite(block_time) and block_time > 0):
        raise ChainError(f"the chain reported a block time of {block_time}; cannot size an epoch")
    if tempo is None:
        # Every validator's weights, and before them its stake trim, must land inside one epoch.
        calls = validators * (2 if rebalance else 1)
        tempo = max(20, math.ceil((calls * SECONDS_PER_WEIGHT_CALL + 4.0) / block_time))
    if not 10 <= tempo <= 50_000:
        raise ChainError(f"tempo must be between 10 and 50000 blocks, got {tempo}")
    return Settings(kappa=y.kappa, alpha=y.alpha, bonds_penalty=y.bonds_penalty,
                    max_validators=y.max_validators, validator_share=y.validator_share, tempo=tempo,
                    version=y.version, liquid_alpha=y.liquid_alpha, alpha_low=y.alpha_low,
                    alpha_high=y.alpha_high, alpha_steepness=y.alpha_steepness)


def _stake_error(have: np.ndarray, target: np.ndarray) -> float:
    """Largest relative distance of a validator's share of stake from its share in the scenario."""
    if not have.sum() > 0:
        return math.inf
    wanted = target / target.sum()
    return float(np.max(np.abs(have / have.sum() - wanted) / wanted))


def _trim_stake(backend: Backend, netuid: int, uids: list[int], target: np.ndarray, have: np.ndarray) -> None:
    """Sell what each validator holds above the scenario's proportions, measured against the one furthest behind."""
    if not (np.isfinite(have).all() and (have > 0).all()):
        # Measured against a validator with nothing, everything every other validator holds is excess.
        raise ChainError("a validator holds no stake on chain, so the scenario's proportions cannot be kept")
    share = float(np.min(have / target)) * target
    for uid, amount, due in zip(uids, have - share, share, strict=True):
        if amount > STAKE_TOLERANCE / 20 * due:     # smaller differences are inside the tolerance anyway
            backend.sell_stake(netuid, uid, float(amount))


def _spread_stake(backend: Backend, netuid: int, uids: list[int], target: np.ndarray) -> float:
    """Give every validator stake in the scenario's proportions. Returns the largest relative error.

    What a buy delivers depends on the pool, and every buy moves its price, so the buys only get close.
    Selling is exact, so each validator's excess is then sold again."""
    have = backend.snapshot(netuid).stake[uids]
    for uid, amount in zip(uids, target - have, strict=True):
        if amount > 1e-6 * target.sum():
            backend.buy_stake(netuid, uid, float(amount))
    _trim_stake(backend, netuid, uids, target, backend.snapshot(netuid).stake[uids])
    error = _stake_error(backend.snapshot(netuid).stake[uids], target)
    if not error <= STAKE_TOLERANCE:   # written this way so that a NaN is a failure too
        raise ChainError(f"could not reach the scenario's stake proportions on chain (off by {error:.1%})")
    return error


def run_on_chain(scenario: Scenario, backend: Backend, epochs: int = 12, tempo: int | None = None,
                 total_stake: float = 600.0, log: Callable[[str], None] = lambda _line: None,
                 rebalance: bool = True) -> ChainResult:
    if not 1 <= epochs <= 500:
        raise ChainError(f"epochs must be between 1 and 500, got {epochs}")
    if not (math.isfinite(total_stake) and 1.0 <= total_stake <= 800.0):
        raise ChainError(f"stake must be between 1 and 800 (a new subnet's pool holds 1000), got {total_stake}")
    scenario = override(scenario, "run.epochs", epochs)
    world = World(scenario)
    if not (np.isfinite(world.stake).all() and (world.stake > 0).all()):
        raise ChainError("every validator needs a stake above zero to run on a chain")
    try:
        result = _run(scenario, world, backend, epochs, tempo, total_stake, log, rebalance)
    except BaseException:
        try:
            backend.close()
        except ChainError as e:      # the failure that stopped the run is the one to report
            log(str(e))
        raise
    backend.close()
    return result


def _run(scenario: Scenario, world: World, backend: Backend, epochs: int, tempo: int | None,
         total_stake: float, log: Callable[[str], None], rebalance: bool) -> ChainResult:
    n_m, n_v = len(world.miners), len(world.validators)

    info = backend.connect()
    settings = settings_for(scenario, n_v, float(info["block_time"]), tempo, rebalance)
    netuid = backend.create_subnet(settings)
    log(f"subnet {netuid} on {info['endpoint']}: {settings.tempo} blocks per epoch")

    uids = backend.register(netuid, n_m + n_v)
    if len(uids) != n_m + n_v or len(set(uids)) != len(uids):
        raise ChainError(f"expected {n_m + n_v} distinct uids, got {uids}")
    miner_uids, validator_uids = uids[:n_m], uids[n_m:]
    log(f"registered {n_m} miners and {n_v} validators")

    # A new subnet's pool is as deep as the chain's registration price at that moment. Only the
    # proportions of stake matter to consensus, so a shallow pool gets a smaller total.
    available = backend.pool(netuid)
    if not (math.isfinite(available) and available >= 2.0):
        raise ChainError(f"the subnet's pool holds {available} stake to sell; restart the local chain")
    if total_stake > 0.7 * available:
        total_stake = 0.5 * available   # leaves the pool deep enough that the buys do not move the price far
        log(f"the subnet's pool holds {available:.1f}, so validators get {total_stake:.1f} stake in total")
    target = world.stake / world.stake.sum() * total_stake
    stake_error = _spread_stake(backend, netuid, validator_uids, target)
    log(f"staked (largest distance from the scenario's proportions: {stake_error:.2%})")

    # A validator may set weights only after an epoch has given it a permit.
    before = backend.snapshot(netuid)
    for _ in range(3):
        backend.wait_epoch(netuid)
        before = backend.snapshot(netuid)
        if before.permit[validator_uids].all():
            break
    else:
        raise ChainError("the chain did not give every validator a permit; lower the validator count or raise yuma.max_validators")
    outside = np.ones(before.stake.size, dtype=bool)
    outside[validator_uids] = False
    outside_stake = 0.0

    miner_total, validator_total = np.zeros(n_m), np.zeros(n_v)
    stake_seen = np.zeros(n_v)
    validator_history: list[np.ndarray] = []   # per-epoch validator pay, so a late joiner is measured on its epochs
    gaps, bonds = [], None
    for t in range(epochs):
        # Dividends are staked, which moves the validators away from the scenario's proportions. What each
        # one holds above its share is sold again, so total stake stays near what the run started with.
        settled = before.epoch_block
        if rebalance and _stake_error(before.stake[validator_uids], target) > STAKE_TOLERANCE / 2:
            _trim_stake(backend, netuid, validator_uids, target, before.stake[validator_uids])
            before = backend.snapshot(netuid)
            if before.epoch_block != settled:
                raise ChainError(f"epoch {t}: an epoch ran while stake was being trimmed; pass a longer --tempo "
                                 f"(it was {settings.tempo} blocks)")
            if not _stake_error(before.stake[validator_uids], target) <= STAKE_TOLERANCE:
                raise ChainError(f"epoch {t}: could not hold the scenario's stake proportions on chain "
                                 f"(off by {_stake_error(before.stake[validator_uids], target):.1%})")
        if not (np.isfinite(before.stake).all() and before.stake.sum() > 0):
            raise ChainError(f"epoch {t}: the chain reports stake that is not a number")
        # What this epoch runs on. Dividends and miner pay are staked, so both drift during a run.
        stake_error = max(stake_error, _stake_error(before.stake[validator_uids], target))
        outside_stake = max(outside_stake, float(before.stake[outside].sum()) / float(before.stake.sum()))

        mark = backend.epoch_block(netuid)
        if mark != before.epoch_block:
            # The stake, consensus and bonds read above would no longer be what this epoch runs on.
            raise ChainError(f"epoch {t}: an epoch ran before the weights were set; pass a longer --tempo "
                             f"(it was {settings.tempo} blocks)")
        rows = world.weights()
        sent = np.array([row / row.sum() if row.sum() > 0 else np.zeros(n_m) for row in rows])
        for uid, row in zip(validator_uids, sent, strict=True):
            if row.sum() > 0:
                backend.set_weights(netuid, uid, miner_uids, [float(w) for w in row])
        if backend.epoch_block(netuid) != mark:
            raise ChainError(f"epoch {t}: an epoch ran while weights were still being set; pass a longer --tempo "
                             f"(it was {settings.tempo} blocks)")
        block = backend.wait_epoch(netuid)
        after = backend.snapshot(netuid)
        if after.epoch_block != block or block - mark >= 2 * settings.tempo:
            raise ChainError(f"epoch {t}: a second epoch ran before the first could be read; pass a longer --tempo")

        # The chain must hold exactly what was sent, or the two runs are not the same scenario. A
        # validator whose weights go to zero cannot clear them on chain, which this also catches.
        stored = after.weights[np.ix_(validator_uids, miner_uids)]
        stored = np.divide(stored, stored.sum(axis=1, keepdims=True), out=np.zeros_like(stored),
                           where=stored.sum(axis=1, keepdims=True) > 0)
        if float(after.weights[validator_uids].sum()) - float(after.weights[np.ix_(validator_uids, miner_uids)].sum()) > WEIGHT_TOLERANCE \
                or not np.abs(stored - sent).max() <= WEIGHT_TOLERANCE:
            raise ChainError(f"epoch {t}: the weights stored on chain are not the weights sent")
        if sent.sum() > 0 and not abs(after.incentive.sum() - 1.0) <= 0.01:
            raise ChainError(f"epoch {t}: the chain's incentive sums to {after.incentive.sum():.3f}, not 1; no epoch result to compare")

        # The model on the chain's own inputs: the stake it held going into the epoch and the weights it stored.
        model = epoch(after.weights, before.stake, bonds, replace(scenario.yuma, max_validators=settings.max_validators),
                      prev_consensus=before.consensus)   # liquid alpha reads the consensus the chain stored
        bonds = model.bonds
        gap = EpochGap(t, distance(model.incentive, after.incentive), distance(model.dividends, after.dividends))
        if not (math.isfinite(gap.incentive) and math.isfinite(gap.dividends)):
            raise ChainError(f"epoch {t}: the chain returned values that are not numbers")
        gaps.append(gap)

        world.reveal(after.consensus[miner_uids], after.incentive[miner_uids])
        if float(after.incentive.sum()) + float(after.dividends.sum()) <= 1e-12:
            # Nobody earned anything: the chain pays the whole emission by the stake going into the epoch.
            paid = before.stake[validator_uids] / before.stake.sum()
        else:
            miner_total += (1 - settings.validator_share) * after.incentive[miner_uids]
            paid = settings.validator_share * after.dividends[validator_uids]
        validator_total += paid
        validator_history.append(paid)
        stake_seen += before.stake[validator_uids]
        log(f"epoch {t + 1}/{epochs}: model within {max(gap.incentive, gap.dividends):.2%} of the chain")
        before = after

    on_chain = RunResult(
        scenario=scenario, epochs=epochs, miner_groups=world.miner_groups, validator_groups=world.validator_groups,
        validator_stake=stake_seen / epochs, miner_total=miner_total, validator_total=validator_total,
        honest_quality=world.honest_quality(), first_outputs=world.first_outputs, last=None,
        validator_history=np.array(validator_history))
    chain_v, offline_v = verdicts(on_chain), verdicts(run(scenario))
    disagreements = [c.group for c, o in zip(chain_v, offline_v, strict=True) if c.profits != o.profits]
    return ChainResult(
        endpoint=info["endpoint"], netuid=netuid, epochs=epochs, settings=settings,
        offline=offline_v, chain=chain_v, gaps=gaps, stake_error=stake_error, outside_stake=outside_stake,
        disagreements=disagreements, same_ranking=same_ranking(offline_v, chain_v))


def same_ranking(offline: list[Verdict], on_chain: list[Verdict], margin: float = 1e-6) -> bool:
    """No two groups of one role swap places by pay per neuron. A tie on either side is not a swap."""
    pairs = list(zip(offline, on_chain, strict=True))
    for i, (o1, c1) in enumerate(pairs):
        for o2, c2 in pairs[i + 1:]:
            if o1.role != o2.role:
                continue
            d_offline, d_chain = o1.per_neuron - o2.per_neuron, c1.per_neuron - c2.per_neuron
            if abs(d_offline) > margin and abs(d_chain) > margin and (d_offline > 0) != (d_chain > 0):
                return False
    return True


def _mark(v: Verdict) -> str:
    return "benchmark" if v.profits is None else ("PROFITS" if v.profits else "contained")


def format_chain(r: ChainResult) -> str:
    head = f"{'group':<20}{'role':<11}{'kind':<15}{'offline':>9}{'chain':>9}  {'offline verdict':<16}chain verdict"
    lines = [head, "-" * len(head)]
    for o, c in zip(r.offline, r.chain, strict=True):
        differs = "   <- differs" if o.profits != c.profits else ""
        lines.append(f"{o.group:<20}{o.role:<11}{o.kind:<15}{o.total:>9.3f}{c.total:>9.3f}  {_mark(o):<16}{_mark(c)}{differs}")
    judged = [o for o in r.offline if o.profits is not None]
    lines += [
        "",
        f"Verdicts: {len(judged) - len(r.disagreements)} of {len(judged)} the same offline and on chain"
        + (f" (differ: {', '.join(r.disagreements)})" if r.disagreements else ""),
        f"Ranking by pay per neuron: {'the same' if r.same_ranking else 'different'} offline and on chain",
        f"Model on the chain's own stake and weights, over {r.epochs} epochs: at most {r.incentive_gap:.2%} of incentive "
        f"and {r.dividends_gap:.2%} of dividends go to different neurons than on chain "
        f"({'holds' if r.model_holds else 'DOES NOT HOLD'}, tolerance {MODEL_TOLERANCE:.0%})",
        f"Stake going into each epoch: validators at most {r.stake_error:.2%} from the scenario's proportions; "
        f"at most {r.outside_stake:.2%} held by neurons that are not the scenario's validators",
        "The offline and chain columns are shares of emission over the run: the model's, and the chain's own "
        "incentive and dividends split as the scenario splits them. They are not token amounts.",
    ]
    if r.outside_stake > OUTSIDE_STAKE_WARNING:
        lines.append(f"WARNING: {r.outside_stake:.2%} of stake was held outside the scenario's validators at some epoch "
                     "(miner pay is staked, and a shallow pool or --no-rebalance lets it grow), so the chain ran a "
                     "different subnet from the scenario. The model check above still holds on the chain's own stake.")
    if any(o.kind == "self_dealer" for o in r.offline):
        lines.append("Note: self-dealing is judged against the model's honest baseline (the same run with that "
                     "validator scoring honestly), not a second chain run; it is sound while the model holds.")
    if any(o.kind == "sybil" for o in r.offline):
        lines.append("Note: a sybil ring's fair pay is the model's run with the ring cut to one member, not a "
                     "second chain run; it is sound while the model holds.")
    return "\n".join(lines)


def chain_json(r: ChainResult) -> dict:
    return {
        "endpoint": r.endpoint, "netuid": r.netuid, "epochs": r.epochs, "settings": asdict(r.settings),
        "offline": [asdict(v) for v in r.offline], "chain": [asdict(v) for v in r.chain],
        "gaps": [asdict(g) for g in r.gaps], "incentive_gap": r.incentive_gap, "dividends_gap": r.dividends_gap,
        "model_holds": r.model_holds, "stake_error": r.stake_error, "outside_stake": r.outside_stake,
        "disagreements": r.disagreements, "same_ranking": r.same_ranking, "agrees": r.agrees,
    }


class SubtensorBackend(Backend):
    """A local subtensor chain through the bittensor SDK (pip install 'crucible-subnet[chain]')."""

    RAO = 10**9

    def __init__(self, endpoint: str = "ws://127.0.0.1:9944"):
        self.endpoint = check_endpoint(endpoint)
        self.keys: dict[int, Any] = {}       # bittensor Keypair; the SDK is an optional install
        self.hotkeys: list[Any] = []
        self.restore: list[tuple[str, Callable[[], object]]] = []   # chain-wide settings to put back

    budget: int | None = None    # rao this run may spend on stake; set at the first buy
    block_time = 12.0            # read at connect
    epoch_seconds = 600.0        # set from the tempo when the subnet is created
    spent = 0

    def connect(self) -> dict:
        # The SDK's websocket client follows proxy settings, which would make a loopback address mean another machine.
        proxies = [name for v in PROXY_VARIABLES for name in (v, v.lower()) if os.environ.get(name)]
        if proxies:
            raise ChainError(f"chain mode will not connect through a proxy; unset {', '.join(proxies)}")
        try:
            import bittensor as bt
            from bittensor import calls, storage
            from bittensor.keyfiles import Keypair
        except ImportError:
            raise ChainError("chain mode needs the bittensor SDK: pip install 'crucible-subnet[chain]' "
                             "(Linux or macOS; the SDK has no Windows build)") from None
        self.bt, self.calls, self.storage, self.Keypair = bt, calls, storage, Keypair
        try:
            self.sub = bt.Subtensor(self.endpoint)
            sudo = str(self.sub.query(storage.Sudo.Key))
            kind = str(self.sub._call(self.sub._client._substrate.chain_type()))
        except Exception as e:  # the SDK raises its own connection errors
            raise ChainError(f"cannot check the chain at {self.endpoint}: {e}") from None
        # A node on this machine can still be a node of a shared network. Only a chain whose spec
        # says Local or Development and whose sudo key is the well-known development key is touched.
        if sudo != ALICE or kind not in ("Local", "Development"):
            raise ChainError(f"the chain at {self.endpoint} is not a local development chain (chain type {kind}, "
                             f"sudo key {'is' if sudo == ALICE else 'is not'} the development key); chain mode will not touch it")
        self.alice = Keypair.create_from_uri("//Alice")
        self.tag = f"{self.sub.block}-{int(time.time())}"
        self.block_time = float(self.sub.block_time())
        return {"endpoint": self.endpoint, "block_time": self.block_time}

    def _ok(self, what: str, result) -> None:
        if not getattr(result, "success", False):
            raise ChainError(f"{what} failed: {getattr(result, 'message', result)}")

    def _sudo(self, what: str, call) -> None:
        self._ok(what, self.sub.submit_call(self.calls.Sudo.sudo(call=self.sub.compose(call)), self.alice))

    def _owner(self, netuid: int, name: str, value) -> None:
        self._ok(f"setting {name}", self.sub.execute(
            self.bt.SetHyperparameter(netuid=netuid, name=name, value=value), self.alice, shielded=False))

    def create_subnet(self, settings: Settings) -> int:
        bt, admin = self.bt, self.calls.AdminUtils
        self.epoch_seconds = epoch_timeout(settings.tempo, self.block_time)
        self.owner = self.Keypair.create_from_uri(f"//crucible//{self.tag}//owner")
        before = {s.netuid for s in self.sub.read("subnets")}
        self._ok("creating the subnet", self.sub.execute(
            bt.RegisterSubnet(hotkey_ss58=self.owner.ss58_address), self.alice, shielded=False))
        created = {s.netuid for s in self.sub.read("subnets")} - before
        if len(created) != 1:
            raise ChainError(f"expected one new subnet, found {sorted(created)}")
        netuid = created.pop()
        self._ok("starting the subnet", self.sub.execute(bt.StartCall(netuid=netuid), self.alice, shielded=False))
        # Chain-wide: let admin calls through at any point of an epoch, and let any stake set weights.
        # Both are put back by close().
        window = int(self.sub.query(self.storage.SubtensorModule.AdminFreezeWindow))
        threshold = int(self.sub.query(self.storage.SubtensorModule.StakeThreshold))
        if window:
            self.restore.append(("the admin window", lambda: self._sudo("restoring the admin window", admin.sudo_set_admin_freeze_window(window))))
            self._sudo("opening the admin window", admin.sudo_set_admin_freeze_window(0))
        if threshold:
            self.restore.append(("the stake threshold", lambda: self._sudo("restoring the stake threshold", admin.sudo_set_stake_threshold(threshold))))
            self._sudo("clearing the stake threshold", admin.sudo_set_stake_threshold(0))
        self._owner(netuid, "commit_reveal_weights_enabled", False)
        self._owner(netuid, "yuma3_enabled", settings.version == 3)
        self._sudo("liquid alpha", admin.sudo_set_liquid_alpha_enabled(netuid, settings.liquid_alpha))
        if settings.liquid_alpha:
            self._sudo("liquid alpha steepness", admin.sudo_set_alpha_sigmoid_steepness(netuid, round(settings.alpha_steepness)))
            self._sudo("liquid alpha range", admin.sudo_set_alpha_values(
                netuid, round(settings.alpha_low * 65535), round(settings.alpha_high * 65535)))
        self._sudo("weights rate limit", admin.sudo_set_weights_set_rate_limit(netuid, 0))
        self._sudo("registrations per block", admin.sudo_set_max_registrations_per_block(netuid, 4096))
        self._sudo("registrations per interval", admin.sudo_set_target_registrations_per_interval(netuid, 4096))
        self._sudo("kappa", admin.sudo_set_kappa(netuid, round(settings.kappa * 65535)))
        self._sudo("bond moving average", admin.sudo_set_bonds_moving_average(netuid, round((1 - settings.alpha) * 1_000_000)))
        self._sudo("bonds penalty", admin.sudo_set_bonds_penalty(netuid, round(settings.bonds_penalty * 65535)))
        self._sudo("validator permits", admin.sudo_set_max_allowed_validators(netuid, min(settings.max_validators, 4096)))
        self._ok("emission split", self.sub.execute(bt.SetSubnetEmissionWeights(
            netuid=netuid, slots=["owner", "validator", "miner"],
            values=[0.0, settings.validator_share, 1 - settings.validator_share]), self.alice, shielded=False))
        self._sudo("tempo", admin.sudo_set_tempo(netuid, settings.tempo))
        # The owner's hotkey starts with stake the scenario does not have.
        held = self.sub.read("stake", coldkey_ss58=self.alice.ss58_address, hotkey_ss58=self.owner.ss58_address, netuid=netuid)
        if getattr(held, "rao", 0):
            self._ok("removing the owner's stake", self.sub.submit_call(
                self.calls.SubtensorModule.remove_stake(self.owner.ss58_address, netuid, held.rao), self.alice))
        return netuid

    def close(self) -> None:
        failed = []
        while self.restore:
            what, put_back = self.restore.pop()
            try:
                put_back()
            except Exception:   # one failure must not stop the other setting from being restored
                failed.append(what)
        if failed:
            raise ChainError(f"could not restore {' and '.join(failed)} on the chain; restart the local chain to reset them")

    def register(self, netuid: int, count: int) -> list[int]:
        uids = []
        for i in range(count):
            key = self.Keypair.create_from_uri(f"//crucible//{self.tag}//{len(self.hotkeys)}")
            self.hotkeys.append(key)
            self._ok(f"registering neuron {i}", self.sub.submit_call(
                self.calls.SubtensorModule.burned_register(netuid, key.ss58_address), self.alice))
            uid = self.sub.read("uid", hotkey_ss58=key.ss58_address, netuid=netuid)
            if uid is None:
                raise ChainError(f"neuron {i} was registered but has no uid")
            self.keys[int(uid)] = key
            uids.append(int(uid))
        return uids

    def buy_stake(self, netuid: int, uid: int, amount: float) -> None:
        # Pay the pool's current price for `amount`. The price rises as the pool is bought from, so this
        # delivers somewhat less; the caller evens the validators out afterwards.
        pool = self.sub.read("metagraph", netuid=netuid)
        rao = max(int(amount * int(pool["tao_in"]) / max(int(pool["alpha_in"]), 1) * self.RAO), 2_100_000)
        if self.budget is None:
            self.budget = self._free() // 2          # one run may spend half of what the account held
        if self.spent + rao > self.budget:
            raise ChainError("the development account cannot afford this stake: each subnet a local chain creates costs "
                             "twice the one before. Restart the local chain to start again from the low price")
        self.spent += rao
        self._ok(f"staking to uid {uid}", self.sub.submit_call(self.calls.SubtensorModule.add_stake(
            self.keys[uid].ss58_address, netuid, rao), self.alice))

    def _free(self) -> int:
        return int(self.sub.read("balance", coldkey_ss58=self.alice.ss58_address).rao)

    def pool(self, netuid: int) -> float:
        return int(self.sub.read("metagraph", netuid=netuid)["alpha_in"]) / self.RAO

    def sell_stake(self, netuid: int, uid: int, amount: float) -> None:
        if int(amount * self.RAO) < 1_000_000:       # too small to matter, and the chain refuses dust
            return
        self._ok(f"unstaking from uid {uid}", self.sub.submit_call(self.calls.SubtensorModule.remove_stake(
            self.keys[uid].ss58_address, netuid, int(amount * self.RAO)), self.alice))

    def set_weights(self, netuid: int, uid: int, uids: list[int], weights: list[float]) -> None:
        wallet = _HotkeyWallet(self.alice, self.keys[uid])
        self._ok(f"setting weights from uid {uid}", self.sub.execute(
            self.bt.SetWeights(netuid=netuid, uids=uids, weights=weights), wallet,
            shielded=False, wait_for_finalization=False))

    def epoch_block(self, netuid: int) -> int:
        return int(self.sub.read("epoch_status", netuid=netuid)["last_epoch_block"])

    def wait_epoch(self, netuid: int) -> int:
        return int(self.sub.wait_for_epoch(netuid, timeout=self.epoch_seconds).block)

    def snapshot(self, netuid: int) -> Snapshot:
        mg = self.sub.subnets.metagraph(netuid, commitments=False)
        n = max(x.uid for x in mg.neurons) + 1
        stake, permit = np.zeros(n), np.zeros(n, dtype=bool)
        consensus, incentive, dividends = np.zeros(n), np.zeros(n), np.zeros(n)
        for x in mg.neurons:
            stake[x.uid], permit[x.uid] = x.total_stake.rao / self.RAO, x.validator_permit
            consensus[x.uid], incentive[x.uid], dividends[x.uid] = x.consensus, x.incentive, x.dividends
        weights = np.zeros((n, n))
        for row, columns in self.sub.read("weights", netuid=netuid, mechid=0).items():
            for column, value in columns.items():
                weights[int(row), int(column)] = value
        return Snapshot(int(mg.last_step), stake, permit, consensus, incentive, dividends, weights)


class _HotkeyWallet:
    """Wallet-shaped: the development coldkey with one neuron's hotkey."""

    def __init__(self, coldkey, hotkey):
        self.coldkey = self.coldkeypub = coldkey
        self.hotkey = hotkey
