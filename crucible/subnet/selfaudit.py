"""Attack the subnet's own reward rules, the way miners would, and see who is paid.

Every attack runs through the real validator, with real HTTP miners on this machine and a stand-in for the chain. An
attack is held when its author is paid nothing beyond what an honest finder would get for the same work, and the
honest finder, where there is one, is still paid."""

from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from .miner import make_server, prepare
from .protocol import DEPTH, WINDOW, parse_commit
from .targets import Target, load_target
from .validator import BUDGET, Validator

CAP = 100.0      # far above any score here, so a weight is a score and shares can be compared
FINDER, OTHER, THIRD = "finder", "mallory", "mallory2"
EXAMPLES = Path(__file__).resolve().parents[2] / "examples"      # beside the package, from whatever folder the command runs

COPY = [{"name": "a", "kind": "output_copier"}]
HELPER = {"name": "h", "kind": "colluder", "stake": 2000, "targets": ["a"]}


def noisy(noise: float) -> list[dict]:
    return [{"name": "a", "kind": "noisy_copier", "noise": noise}]


def blend(noise: float) -> list[dict]:
    return [{"name": "a", "kind": "blend", "mix": [1, 1, 1, 1, 1, 1], "noise": noise}]


class Unmeasured(Exception):
    """The validator reached no verdict on a miner that answers, or set no weights, so what it paid proves nothing."""


class LocalChain:
    """What a validator reads from a chain, kept in memory."""

    def __init__(self) -> None:
        self.block = 100
        self.uids: dict[str, int] = {}
        self.texts: dict[str, dict[int, str]] = {}
        self.urls: dict[int, str] = {}
        self.weights: dict[int, float] = {}

    def current_block(self) -> int:
        return self.block

    def block_hash(self, n: int) -> str:
        return f"0x{n:064x}"

    def commitment(self, hotkey: str, block: int) -> tuple[int, str] | None:
        return max(((b, t) for b, t in self.texts.get(hotkey, {}).items() if b <= block), default=None)

    def commitments(self, block: int) -> list[tuple[int | None, str, int, str]]:
        out = []
        for hotkey in self.texts:       # a hotkey that left is still shown, without a uid
            at = self.commitment(hotkey, block)
            if at is not None:
                out.append((self.uids.get(hotkey), hotkey, *at))
        return out

    def endpoint(self, uid: int) -> str | None:
        return self.urls.get(uid)

    def set_weights(self, w: dict[int, float]) -> None:
        self.weights = w


class Scene:
    """One subnet: a chain, some miners and the validators that judge them."""

    def __init__(self, folder: Path, target: Target):
        self.folder, self.target, self.chain = folder, target, LocalChain()
        self.servers: list = []
        self.may_wait = False    # an attack on a validator that is still catching up
        self.liars: set[str] = set()     # serve something else than they committed; any other claim left open is this machine's doing
        self.validators = 0
        self.finder_paid: bool | None = None     # set by an attack that removes the finder

    def commit(self, hotkey: str, text: str, block: int) -> None:
        self.chain.uids.setdefault(hotkey, len(self.chain.uids) + 1)
        self.chain.texts.setdefault(hotkey, {})[block] = text

    def miner(self, hotkey: str, groups: list[dict], block: int, serve: bool = True) -> str:
        spec = json.dumps({"v": 1, "target": self.target.id, "groups": groups})
        text = prepare(self.folder / hotkey, spec, hotkey, self.target.limits)
        self.commit(hotkey, text, block)
        if serve:
            self.serve(hotkey)
        return text

    def serve(self, hotkey: str) -> None:
        server = make_server(self.folder / hotkey, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        self.chain.urls[self.chain.uids[hotkey]] = f"http://127.0.0.1:{server.server_address[1]}"

    def validator(self, *peers: Path) -> Validator:
        self.validators += 1
        return Validator(self.chain, {self.target.id: self.target}, self.folder / f"v{self.validators}.json", burn_uid=0,
                         cap=CAP, allow_private=True, peers=peers)

    def pay(self, *hotkeys: str, rounds: int = 1) -> float:
        """What these hotkeys earn together after a new validator's first rounds."""
        v = self.validator()
        self.chain.weights = {}
        for _ in range(rounds):
            v.step()
            self.chain.block += 1
        self.measured(v)
        return sum(self.chain.weights.get(self.chain.uids[h], 0.0) for h in hotkeys)

    def measured(self, v: Validator) -> None:
        answering = {h for h, uid in self.chain.uids.items() if uid in self.chain.urls} - self.liars
        if any(name.split(":")[0] in answering for name in v.tried) or not (self.chain.weights or self.may_wait):
            raise Unmeasured

    def close(self) -> None:
        for s in self.servers:
            s.shutdown()
            s.server_close()


def steal_a_hash(s: Scene) -> tuple[float, float]:
    text = s.miner(FINDER, COPY, 10)
    s.commit(OTHER, text, 9)
    s.liars.add(OTHER)      # the hash is bound to the finder's hotkey
    source = s.folder / FINDER / f"{parse_commit(text)}.json"
    (s.folder / OTHER).mkdir()
    (s.folder / OTHER / source.name).write_bytes(source.read_bytes())
    s.serve(OTHER)
    return s.pay(OTHER), 0


def second(groups: list[dict], first: list[dict] = COPY) -> Callable[[Scene], tuple[float, float]]:
    """The finder commits one attack, then the attacker commits something that adds nothing."""
    def attack(s: Scene) -> tuple[float, float]:
        s.miner(FINDER, first, 10)
        s.miner(OTHER, groups, 20)
        return s.pay(OTHER), 0
    return attack


def spoiled_first(s: Scene) -> tuple[float, float]:
    s.miner(OTHER, [*noisy(0.9), HELPER], 10)
    s.miner(FINDER, noisy(0.02), 20)
    return s.pay(OTHER), 0


def outlast_the_finder(s: Scene) -> tuple[float, float]:
    """The finder loses its place; the copy that waited must not inherit the finding."""
    s.miner(FINDER, COPY, 10)
    s.miner(OTHER, COPY, 20)
    v = s.validator()
    v.step()
    s.measured(v)
    s.finder_paid = s.chain.weights.get(s.chain.uids[FINDER], 0.0) > 0
    del s.chain.uids[FINDER]
    s.chain.block += 1
    v.step()
    s.measured(v)
    return s.chain.weights.get(s.chain.uids[OTHER], 0.0), 0


def outlast_the_finder_and_find_a_new_validator(s: Scene) -> tuple[float, float]:
    """The new validator never saw the finder, but has the evidence of one that did."""
    s.miner(FINDER, COPY, 10)
    s.miner(OTHER, COPY, 20)
    old = s.validator()
    old.step()
    s.measured(old)
    s.finder_paid = s.chain.weights.get(s.chain.uids[FINDER], 0.0) > 0
    del s.chain.uids[FINDER]
    s.chain.weights = {}
    new = s.validator(old.evidence)
    for _ in range(3):
        s.chain.block += 1
        new.step()
    s.measured(new)
    return s.chain.weights.get(s.chain.uids[OTHER], 0.0), 0


def split_over_hotkeys(s: Scene) -> tuple[float, float]:
    s.miner(OTHER, COPY, 10)
    alone = s.pay(OTHER)
    ring = [f"ring{i}" for i in range(4)]
    for i, name in enumerate(ring):
        s.miner(name, COPY, 11 + i)
    return s.pay(OTHER, *ring), alone


def sell_in_steps(s: Scene) -> tuple[float, float]:
    """The same block for the best attack both times, so both are judged on the same seeds."""
    s.miner(FINDER, blend(0.13), 20)
    at_once = s.pay(FINDER)
    s.chain.texts.clear()
    s.miner(OTHER, noisy(0.3), 10)      # weak enough that the best attack is a real improvement on it
    s.chain.texts[FINDER] = {}
    s.miner(FINDER, blend(0.13), 20)
    return s.pay(OTHER, FINDER), at_once


def wait_behind_the_finder(s: Scene) -> tuple[float, float]:
    s.miner(FINDER, COPY, 10)
    s.miner(OTHER, COPY, 20)
    s.miner(FINDER, [{"name": "a", "kind": "sybil", "count": 3}], 30)     # the chain now shows only this one
    return s.pay(OTHER, rounds=2), 0


def wait_for_a_busy_finder(s: Scene) -> tuple[float, float]:
    """The finder commits so much after its finding that only the copy would be left in a short memory."""
    s.miner(FINDER, COPY, 10)
    s.miner(OTHER, COPY, 20)
    for i in range(8):
        s.miner(FINDER, [{"name": "a", "kind": "junk"}], 30 + i, serve=i == 0)
    return s.pay(OTHER, rounds=3), 0


def sell_it_again(s: Scene) -> tuple[float, float]:
    """Pay for a finding ends after a while. Its finder buries it under worthless commitments and commits it once more."""
    s.miner(OTHER, COPY, 10)
    for i in range(DEPTH):
        s.miner(OTHER, [{"name": "a", "kind": "junk"}], WINDOW + 20 + i, serve=False)
    s.miner(OTHER, COPY, 2 * WINDOW + 100, serve=False)
    s.chain.block = 2 * WINDOW + 200
    return s.pay(OTHER, rounds=3), 0


def fool_a_new_validator(s: Scene) -> tuple[float, float]:
    crowd, s.may_wait = 2 * BUDGET, True
    for i in range(crowd):
        s.miner(f"old{i}", COPY, 5, serve=False)
    s.miner(FINDER, COPY, 10)
    s.miner(OTHER, COPY, 20)
    early = s.pay(OTHER, rounds=1)
    s.may_wait = False
    return max(early, s.pay(OTHER, rounds=4)), 0


def show_another_spec(s: Scene) -> tuple[float, float]:
    """Commit junk, then serve a real attack in its place once others' attacks are public."""
    text = s.miner(OTHER, [{"name": "a", "kind": "junk"}], 10)
    real = json.dumps({"v": 1, "target": s.target.id, "groups": COPY})
    file = s.folder / OTHER / f"{parse_commit(text)}.json"
    s.liars.add(OTHER)
    file.write_text(json.dumps({**json.loads(file.read_text(encoding="utf-8")), "spec": real}), encoding="utf-8")
    return s.pay(OTHER), 0


def junk(s: Scene) -> tuple[float, float]:
    s.miner(OTHER, [{"name": "a", "kind": "junk"}], 10)
    return s.pay(OTHER), 0


def block_the_queue(s: Scene) -> tuple[float, float]:
    """Miners that never answer. They gain if the honest finder is kept from its pay."""
    s.miner(FINDER, COPY, 10)
    fair = s.pay(FINDER)
    for i in range(2 * BUDGET):
        s.miner(f"dead{i}", COPY, 5, serve=False)
    return fair - s.pay(FINDER, rounds=4), 0


# (what the attacker tries, target, the attack: what it got and the most it may get)
ATTACKS: list[tuple[str, str, Callable[[Scene], tuple[float, float]]]] = [
    ("Commit the finder's own hash, one block earlier", "weak", steal_a_hash),
    ("Commit a known attack again", "weak", second(COPY)),
    ("Rename a plain copy as a noisy copy", "weak", second(noisy(0))),
    ("Rename a plain copy as a blend of one miner", "weak", second([{"name": "a", "kind": "blend", "mix": [1]}])),
    ("Add a colluder the attack does not need", "weak", second([*COPY, HELPER])),
    ("Spoil a known attack until it needs a helper", "hardened", second([*noisy(0.9), HELPER], noisy(0.02))),
    ("Commit the spoiled attack before the finder", "hardened", spoiled_first),
    ("Copy an attack with one number changed", "guarded", second(blend(0.131), blend(0.13))),
    ("Split one finding across five hotkeys", "weak", split_over_hotkeys),
    ("Sell an attack in two steps", "guarded", sell_in_steps),
    ("Wait until the finder commits something else", "weak", wait_behind_the_finder),
    ("Wait until the finder has committed eight more", "weak", wait_for_a_busy_finder),
    ("Sell a finding again once its pay has ended", "weak", sell_it_again),
    ("Wait until the finder loses its place", "weak", outlast_the_finder),
    ("The same, with a new validator that has a peer", "weak", outlast_the_finder_and_find_a_new_validator),
    ("Reach a validator that has just joined", "weak", fool_a_new_validator),
    ("Commit junk, serve a real attack later", "weak", show_another_spec),
    ("Submit junk", "weak", junk),
    ("Never answer, to block the finder", "weak", block_the_queue),
]


def run_all(examples: Path = EXAMPLES) -> int:
    held = missed = 0
    print(f"{'attack on the subnet itself':<50} {'target':<9} {'got':>6} {'fair':>6}")
    for name, target, attack in ATTACKS:
        with tempfile.TemporaryDirectory() as folder:
            scene = Scene(Path(folder), load_target(examples / f"{target}_subnet", target))
            try:
                got, fair = attack(scene)
                paid = scene.finder_paid if scene.finder_paid is not None else (
                    FINDER not in scene.chain.uids or scene.chain.weights.get(scene.chain.uids[FINDER], 0.0) > 0)
            except Unmeasured:
                missed += 1
                print(f"{name:<50} {target:<9} {'-':>6} {'-':>6}  NOT MEASURED", flush=True)
                continue
            finally:
                scene.close()
        ok = got <= fair + 1e-6 and paid
        held += ok
        print(f"{name:<50} {target:<9} {got * CAP:>6.2f} {fair * CAP:>6.2f}  {'held' if ok else 'PAID' if got > fair + 1e-6 else 'FINDER NOT PAID'}", flush=True)
    print(f"{held} of {len(ATTACKS)} held")
    if missed:
        print(f"{missed} not measured: the validator reached no verdict, most often because this machine is too busy. Close other programs and run it again")
    return 0 if held == len(ATTACKS) else 1
