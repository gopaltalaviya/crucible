"""The state of a running subnet for the web page, read from the address in CRUCIBLE_LIVE_URL (`crucible subnet publish`).

The address comes from whoever hosts the page, never from a request. The answer is somebody else's data, so it is rebuilt from
checked values instead of being passed on, and one read serves every visitor for a while."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time

from .fetch import get

FRESH = 20.0                # seconds one answer, or one failure, is used for
WAIT = 6.0
JOIN = 2.0                  # a visitor with nothing to show yet waits this long for a read that somebody else started
MAX_STATUS = 2 << 20        # above what `crucible subnet publish` sends in practice
MAX_NEURONS, MAX_VALIDATORS, MAX_CLAIMS = 256, 16, 200
WORD = re.compile(r"[A-Za-z0-9_-]{0,64}")
STATES = ("finding", "known", "contained", "no answer")
_LOCK = threading.Lock()
_LAST: dict[str, tuple[float, dict | None]] = {}


def forget() -> None:
    _LAST.clear()


def _int(x) -> int:
    if type(x) is not int or not 0 <= x < 2**53:
        raise ValueError("not a whole number")
    return x


def _share(x) -> float:
    if type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 1.0001:
        raise ValueError("not a share")
    return float(x)


def _word(x) -> str:
    if not isinstance(x, str) or not WORD.fullmatch(x):
        raise ValueError("not a name")
    return x


def _list(x, most: int) -> list:
    if not isinstance(x, list) or len(x) > most:
        raise ValueError("not a short list")
    return x


def _weights(x) -> dict[str, float]:
    if len(x) > MAX_NEURONS:
        raise ValueError("too many weights")
    return {str(int(uid)): round(_share(w), 6) for uid, w in x.items()}


def _claim(c) -> dict:
    if c["state"] not in STATES:
        raise ValueError("unknown state")
    return {"hotkey": _word(c["hotkey"]), "block": _int(c["block"]), "state": c["state"]}


def validator(v) -> dict:
    """One validator's part. The publisher runs this too, so evidence the page would refuse hides only itself."""
    return {"name": _word(v["name"]), "block": _int(v["block"]), "weights": _weights(v["weights"]),
            "claims": [_claim(c) for c in _list(v["claims"], MAX_CLAIMS)]}


def _checked(s) -> dict:
    if s["v"] != 1 or type(s["v"]) is not int:
        raise ValueError("another version")
    return {
        "v": 1, "network": _word(s["network"]), "netuid": _int(s["netuid"]), "at": _int(s["at"]), "block": _int(s["block"]), "tempo": _int(s["tempo"]),
        "burn_uid": _int(s["burn_uid"]),
        "neurons": [{"uid": _int(n["uid"]), "hotkey": _word(n["hotkey"]), "label": _word(n["label"]), "stake": _share(n["stake"]),
                     "incentive": _share(n["incentive"]), "dividends": _share(n["dividends"]), "permit": n["permit"] is True,
                     "updated": _int(n["updated"]), "weights": _weights(n["weights"])} for n in _list(s["neurons"], MAX_NEURONS)],
        "validators": [validator(v) for v in _list(s["validators"], MAX_VALIDATORS)],
    }


def _read(url: str) -> dict | None:
    try:
        return {**_checked(json.loads(get(f"{url}/status.json", MAX_STATUS, WAIT))), "source": url}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        return None


def _state(url: str) -> dict | None:
    """The newest state. One visitor reads it; the others get the last one meanwhile, so a slow server cannot hold every connection."""
    def fresh() -> bool:
        return url in _LAST and time.monotonic() - _LAST[url][0] <= FRESH
    if not fresh() and _LOCK.acquire(timeout=0 if url in _LAST else JOIN):
        try:
            if not fresh():
                state = _read(url)
                _LAST[url] = (time.monotonic(), state)
        finally:
            _LOCK.release()
    return _LAST.get(url, (0.0, None))[1]


def live_payload() -> dict:
    from .server import BadRequest
    url = os.environ.get("CRUCIBLE_LIVE_URL", "").strip().rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+", url):
        raise BadRequest(404, "this page is not connected to a running subnet")
    state = _state(url)
    if state is None:
        raise BadRequest(502, "the subnet's server did not answer")
    return {**state, "age": max(0, int(time.time()) - state["at"])}      # by this clock: a visitor's may be wrong
