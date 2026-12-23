"""The chain, through the bittensor 11 SDK. Imported only when a node runs, so the rest needs no SDK.

Miners and validators run on Linux (or WSL2); the SDK does not support mining or validating on Windows."""

from __future__ import annotations

from typing import Any

from .protocol import parse_commit


def _bt() -> Any:
    try:
        import bittensor
    except ImportError:
        raise SystemExit("this command needs the bittensor SDK: pip install 'bittensor>=11.3,<12'") from None
    return bittensor


class BittensorChain:
    """What the validator reads and writes, on one subnet."""

    def __init__(self, network: str, netuid: int, wallet: str, hotkey: str):
        bt = _bt()
        self.bt, self.netuid = bt, netuid
        self.sub = bt.Subtensor(network, retry_forever=True)
        self.wallet = bt.Wallet(name=wallet, hotkey=hotkey)
        self._mg = None

    def _metagraph(self):
        self._mg = self.sub.subnets.metagraph(self.netuid, commitments=False)
        return self._mg

    def current_block(self) -> int:
        return int(self.sub.finalized_block)     # never judge on a block that may still be replaced

    def block_hash(self, n: int) -> str:
        return self.sub.block_info(n).hash

    def commitments(self, block: int) -> list[tuple[int, str, int, str]]:
        uids = {n.hotkey: n.uid for n in self._metagraph().neurons}
        out = []
        for hotkey, c in self.sub.subnets.commitments(self.netuid, block=block).items():
            if hotkey in uids:      # .data, as in `commitment` below: the plain text, never a sealed one revealed later
                out.append((uids[hotkey], hotkey, int(c.block), c.data if isinstance(c.data, str) else ""))
        return out

    def commitment(self, hotkey: str, block: int) -> tuple[int, str] | None:
        """What the chain showed for the hotkey at that block, as (commit block, text). Blocks older than the node
        keeps need an archive node; a read that fails raises, and the validator sets no weights that round."""
        c = self.sub.at(block).identity.commitment(self.netuid, hotkey)
        return None if c is None else (int(c.block), c.data if isinstance(c.data, str) else "")

    def endpoint(self, uid: int) -> str | None:
        mg = self._mg or self._metagraph()
        axon = next((n.axon for n in mg.neurons if n.uid == uid), None)
        return f"http://{axon}" if axon else None

    def set_weights(self, w: dict[int, float]) -> None:
        self.sub.execute(self.bt.SetWeights(netuid=self.netuid, uids=list(w), weights=list(w.values())),
                         self.wallet).raise_for_failure()


def commit(network: str, netuid: int, wallet: str, hotkey: str, text: str) -> None:
    parse_commit(text)
    bt = _bt()
    sub = bt.Subtensor(network)
    info, _ = bt.intents.commitments.commitment_info(text)
    sub.submit_call(bt.calls.Commitments.set_commitment(netuid, info), bt.Wallet(name=wallet, hotkey=hotkey),
                    signer="hotkey").raise_for_failure()


def announce(network: str, netuid: int, wallet: str, hotkey: str, ip: str, port: int) -> None:
    bt = _bt()
    sub = bt.Subtensor(network)
    sub.execute(bt.intents.serving.ServeAxon(netuid=netuid, ip=ip, port=port), bt.Wallet(name=wallet, hotkey=hotkey)).raise_for_failure()
