"""What goes on chain and over the wire. A miner commits only a hash; the spec itself is served by the miner.

The chain shows one commitment per hotkey, so a new one hides the last. What it hid is still there in the state of
the block before it, and that is where validators read a hotkey's earlier commitments."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator

PROTOCOL = 1
PREFIX = f"crucible:{PROTOCOL}:"
HASH_RE = re.compile(r"[0-9a-f]{64}")
DELAY = 10          # seeds come from the hash of block commit_block + DELAY, unknown when the miner commits
RULES = 5           # raise when judging or pay changes: findings and evidence from other rules do not count
WINDOW = 7200 * 5   # blocks a finding is paid for, from its commitment (about five days)
DEPTH = 32          # commitments of one hotkey that count within WINDOW blocks, at most; the later ones earn nothing
MAX_REPLY = 32_768  # bytes a validator reads from a miner, at most


class ProtocolError(ValueError):
    pass


def commit_text(digest: str) -> str:
    return PREFIX + digest


def parse_commit(text: str) -> str:
    if not isinstance(text, str) or not text.startswith(PREFIX) or not HASH_RE.fullmatch(text[len(PREFIX):]):
        raise ProtocolError("not a crucible commitment")
    return text[len(PREFIX):]


def history(block: int, text: str, before: Callable[[int], tuple[int, str] | None]) -> Iterator[tuple[int, str]]:
    """Every commitment of the hotkey as (block, hash), newest first, each read only when asked for. `before(b)` is what the chain
    showed just before block b. Commitments of another kind are left out. There is no limit: a finding that could be pushed out
    of sight could be sold again, by its finder or by a copier. Each step back costs whoever committed a transaction."""
    at: tuple[int, str] | None = (block, text)
    while at is not None:
        try:
            yield at[0], parse_commit(at[1])
        except ProtocolError:
            pass
        older = before(at[0])
        if older is not None and older[0] >= at[0]:
            raise RuntimeError(f"the chain gave block {older[0]} for a commitment before block {at[0]}")
        at = older


def counted(commitments: Iterable[tuple[int, str]]) -> list[tuple[int, str]]:
    """Those of one hotkey's commitments that are judged and can earn: at most DEPTH in any WINDOW blocks, the earliest first. A later
    commitment never changes whether an earlier one counts, so nobody can undo a finding, their own included."""
    recent: deque[int] = deque()
    out = []
    for block, digest in sorted(commitments):
        while recent and recent[0] <= block - WINDOW:
            recent.popleft()
        if len(recent) < DEPTH:
            recent.append(block)
            out.append((block, digest))
    return out
