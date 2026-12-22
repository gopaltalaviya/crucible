"""The chain, through the bittensor 11 SDK. Imported only when a node runs, so the rest needs no SDK.

Miners and validators run on Linux (or WSL2); the SDK does not support mining or validating on Windows."""

from __future__ import annotations

from typing import Any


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
        return int(self.sub.block)

    def block_hash(self, n: int) -> str:
        return self.sub.block_info(n).hash

    def commitments(self) -> list[tuple[int, str, int, str]]:
        uids = {n.hotkey: n.uid for n in self._metagraph().neurons}
        out = []
        for hotkey, c in self.sub.subnets.commitments(self.netuid).items():
            text = c.value
            if hotkey in uids and isinstance(text, str):
                out.append((uids[hotkey], hotkey, int(c.block), text))
        return out

    def endpoint(self, uid: int) -> str | None:
        mg = self._mg or self._metagraph()
        axon = next((n.axon for n in mg.neurons if n.uid == uid), None)
        return f"http://{axon}" if axon else None

    def set_weights(self, w: dict[int, float]) -> None:
        self.sub.execute(self.bt.SetWeights(netuid=self.netuid, uids=list(w), weights=list(w.values())), self.wallet)


def commit(network: str, netuid: int, wallet: str, hotkey: str, text: str) -> None:
    bt = _bt()
    sub = bt.Subtensor(network)
    info, _ = bt.intents.commitments.commitment_info(text)
    sub.submit_call(bt.calls.Commitments.set_commitment(netuid, info), bt.Wallet(name=wallet, hotkey=hotkey),
                    signer="hotkey")


def announce(network: str, netuid: int, wallet: str, hotkey: str, ip: str, port: int) -> None:
    bt = _bt()
    sub = bt.Subtensor(network)
    sub.execute(bt.intents.serving.ServeAxon(netuid=netuid, ip=ip, port=port), bt.Wallet(name=wallet, hotkey=hotkey))
