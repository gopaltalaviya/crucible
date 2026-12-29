"""The chain, through the bittensor 11 SDK. Imported only when a node runs, so the rest needs no SDK.

Miners and validators run on Linux (or WSL2); the SDK does not support mining or validating on Windows."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import sys
from typing import Any

from .protocol import parse_commit


def _bt() -> Any:
    try:
        import bittensor
    except ImportError:
        print("crucible: this command needs the bittensor SDK: pip install 'bittensor>=11.3,<12'", file=sys.stderr)
        raise SystemExit(2) from None   # not 1: from `check` that would mean the validator has a problem
    return bittensor


def _storage() -> Any:
    from bittensor._generated import storage   # the SDK's typed names for what the chain stores
    return storage.SubtensorModule


def address(axon: Any) -> str | None:
    """http://ip:port from what a miner stored on chain, or None when it is not an address."""
    try:
        ip, port = axon["ip"], axon["port"]
        kind = {4: ipaddress.IPv4Address, 6: ipaddress.IPv6Address}[axon["ip_type"]]
        if not (isinstance(ip, int) and ip > 0 and isinstance(port, int) and 0 < port < 65536):
            return None
        host = kind(ip)
    except (TypeError, KeyError, ValueError):
        return None
    return f"http://[{host}]:{port}" if host.version == 6 else f"http://{host}:{port}"


BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def is_hotkey(text: str) -> bool:
    """Whether this is an address the chain can know: 35 bytes in base58, the last two a checksum of the others."""
    if not 46 <= len(text) <= 48 or not set(text) <= set(BASE58):
        return False
    n = 0
    for c in text:
        n = n * 58 + BASE58.index(c)
    if n >> 280:
        return False
    raw = n.to_bytes(35, "big")
    return raw[0] == 42 and hashlib.blake2b(b"SS58PRE" + raw[:-2]).digest()[:2] == raw[-2:]


def _too_soon(e: Exception) -> bool:
    """Whether this is the subnet's limit on setting weights: refused by the chain, or by the SDK's own look before it sends.
    The SDK's "rate_limited" code alone is not enough: it also covers a node that throttles its callers."""
    if getattr(e, "name", None) in ("SettingWeightsTooFast", "CommittingWeightsTooFast", "RateLimitExceeded"):
        return True
    return getattr(e, "code", None) == "rate_limited" and re.match(r"Weights on netuid \d+ were last set ", str(e)) is not None


class BittensorChain:
    """What the validator reads and writes, on one subnet."""

    def __init__(self, network: str, netuid: int, wallet: str | None = None, hotkey: str | None = None):
        bt = _bt()
        self.bt, self.netuid = bt, netuid
        self.sub = bt.Subtensor(network, retry_forever=True)
        self.wallet: Any = bt.Wallet(name=wallet, hotkey=hotkey) if wallet else None    # reading needs none
        self.store = _storage()
        self.urls: dict[int, str | None] = {}

    def current_block(self) -> int:
        return int(self.sub.finalized_block)     # never judge on a block that may still be replaced

    def block_hash(self, n: int) -> str:
        return self.sub.block_info(n).hash

    def commitments(self, block: int) -> list[tuple[int | None, str, int, str]]:
        """(uid, hotkey, commit block, text) for every commitment shown at that block; no uid when the hotkey has left.

        Keys and addresses are read on their own. The SDK's metagraph turns every address into text at once, so one miner
        with an address that is none would make the whole read fail, for every validator."""
        view = self.sub.at(block)
        uids = {str(hotkey): int(uid) for uid, hotkey in view.query_map(self.store.Keys, [self.netuid])}
        self.urls = {uids[str(h)]: address(a) for h, a in view.query_map(self.store.Axons, [self.netuid]) if str(h) in uids}
        shown = self.sub.subnets.commitments(self.netuid, block=block)
        if shown and not uids.keys() & shown.keys() and any(
                view.query(self.store.Uids, [self.netuid, h]) is not None for h in shown):
            raise RuntimeError("the chain's hotkeys could not be matched to its commitments; is this SDK version supported?")
        return [(uids.get(hotkey), hotkey, int(c.block), c.data if isinstance(c.data, str) else "")
                # .data, as in `commitment` below: the plain text, never a sealed one revealed later
                for hotkey, c in shown.items()]

    def commitment(self, hotkey: str, block: int) -> tuple[int, str] | None:
        """What the chain showed for the hotkey at that block, as (commit block, text). Blocks older than the node
        keeps need an archive node; a read that fails raises, and the validator sets no weights that round."""
        if not is_hotkey(hotkey):
            return None     # invented, in somebody's evidence file: the SDK's error for it would look like a node that has no answer
        c = self.sub.at(block).identity.commitment(self.netuid, hotkey)
        return None if c is None else (int(c.block), c.data if isinstance(c.data, str) else "")

    def endpoint(self, uid: int) -> str | None:
        """The miner's address at the block `commitments` last read."""
        return self.urls.get(uid)

    def weights_of(self, uid: int) -> dict[int, float]:
        """The weights a validator has on chain now, as shares of 1."""
        return self.sub.weights.weights(self.netuid).get(uid, {})

    def weights_lag(self) -> int:
        """How many blocks a validator's weights may stay hidden (commit-reveal), one epoch to spare; 0 when they show at once."""
        if not self.sub.subnets.commit_reveal_enabled(self.netuid):
            return 0
        period, tempo = (int(self.sub.query(item, [self.netuid])) for item in (self.store.RevealPeriodEpochs, self.store.Tempo))
        return (period + 2) * (tempo + 1)

    def state(self) -> dict:
        """Every neuron as the chain has it at the last final block: shares of stake, incentive and dividends, and the weights shown."""
        now = self.current_block()
        view = self.sub.at(now)

        def column(item) -> dict[int, Any]:
            return dict(enumerate(view.query(item, [self.netuid]) or []))
        stake, incentive, dividends = (column(i) for i in (self.store.StakeWeight, self.store.Incentive, self.store.Dividends))
        permit, updated, shown = column(self.store.ValidatorPermit), column(self.store.LastUpdate), view.weights.weights(self.netuid)
        neurons = [{"uid": uid, "hotkey": hotkey, "stake": int(stake.get(uid, 0)) / 65535, "incentive": int(incentive.get(uid, 0)) / 65535,
                    "dividends": int(dividends.get(uid, 0)) / 65535, "permit": bool(permit.get(uid, False)), "updated": int(updated.get(uid, 0)),
                    "weights": {str(int(u)): float(w) for u, w in shown.get(uid, {}).items()}}
                   for uid, hotkey in sorted((int(u), str(h)) for u, h in view.query_map(self.store.Keys, [self.netuid]))]
        return {"block": now, "tempo": int(view.query(self.store.Tempo, [self.netuid])), "neurons": neurons}

    def set_weights(self, w: dict[int, float]) -> bool:
        """False when it is too soon: a subnet lets a validator set weights once in so many blocks (100 on most)."""
        try:
            self.sub.execute(self.bt.SetWeights(netuid=self.netuid, uids=list(w), weights=list(w.values())),
                             self.wallet).raise_for_failure()
        except Exception as e:
            if _too_soon(e):
                return False
            raise
        return True


def commit(network: str, netuid: int, wallet: str, hotkey: str, text: str) -> None:
    bt = _bt()
    send_commit(bt.Subtensor(network), netuid, bt.Wallet(name=wallet, hotkey=hotkey), text)


def send_commit(sub: Any, netuid: int, wallet: Any, text: str) -> None:
    parse_commit(text)
    bt = _bt()
    info, _ = bt.intents.commitments.commitment_info(text)
    sub.submit_call(bt.calls.Commitments.set_commitment(netuid, info), wallet,
                    signer="hotkey").raise_for_failure()


def announce(network: str, netuid: int, wallet: str, hotkey: str, ip: str, port: int) -> None:
    bt = _bt()
    send_address(bt.Subtensor(network), netuid, bt.Wallet(name=wallet, hotkey=hotkey), ip, port)


def send_address(sub: Any, netuid: int, wallet: Any, ip: str, port: int) -> None:
    sub.execute(_bt().intents.serving.ServeAxon(netuid=netuid, ip=ip, port=port), wallet).raise_for_failure()
