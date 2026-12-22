"""What goes on chain and over the wire. A miner commits only a hash; the spec itself is served by the miner."""

from __future__ import annotations

import re

PROTOCOL = 1
PREFIX = f"crucible:{PROTOCOL}:"
HASH_RE = re.compile(r"[0-9a-f]{64}")
DELAY = 10          # seeds come from the hash of block commit_block + DELAY, unknown when the miner commits
MAX_REPLY = 32_768  # bytes a validator reads from a miner, at most


class ProtocolError(ValueError):
    pass


def commit_text(digest: str) -> str:
    return PREFIX + digest


def parse_commit(text: str) -> str:
    if not isinstance(text, str) or not text.startswith(PREFIX) or not HASH_RE.fullmatch(text[len(PREFIX):]):
        raise ProtocolError("not a crucible commitment")
    return text[len(PREFIX):]
