"""What goes on chain and over the wire. A miner commits only a hash; the spec itself is served by the miner.

The chain shows one commitment per hotkey, so a new one hides the last. What it hid is still there in the state of
the block before it, and that is where validators read a hotkey's earlier commitments."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

PROTOCOL = 1
PREFIX = f"crucible:{PROTOCOL}:"
HASH_RE = re.compile(r"[0-9a-f]{64}")
DELAY = 10          # seeds come from the hash of block commit_block + DELAY, unknown when the miner commits
RULES = 3           # raise when judging or pay changes: findings and evidence from other rules do not count
DEPTH = 32          # a hotkey's latest commitments that count, the one the chain shows now included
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
    """The hotkey's latest commitments as (block, hash), newest first, at most DEPTH, each read only when asked for. `before(b)` is what the chain
    showed just before block b. Commitments of another kind take a place too, but are left out. Age does not matter: a finding
    that is no longer paid still has to show that a copy of it came later."""
    at: tuple[int, str] | None = (block, text)
    for left in range(DEPTH, 0, -1):
        if at is None:
            break
        try:
            yield at[0], parse_commit(at[1])
        except ProtocolError:
            pass
        at = before(at[0]) if left > 1 else None
