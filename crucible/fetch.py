"""One GET with one deadline for the connection, headers and body (looking up the name is not counted), a size cap, and no redirects."""

from __future__ import annotations

import http.client
import socket
import threading
import time
from urllib.parse import urlsplit


def get(url: str, limit: int, seconds: float) -> bytes:
    """The body of a 200 answer. Anything else raises OSError or ValueError, whatever the other side sends."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not an http(s) address")
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    late = threading.Event()
    conn = None
    end = time.monotonic() + seconds
    try:
        conn = kind(parts.hostname, parts.port, timeout=seconds)
        conn.connect()
        sock = conn.sock

        def stop() -> None:
            late.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)     # a read that waits on it ends
            except OSError:
                pass
        timer = threading.Timer(max(0.0, end - time.monotonic()), stop)
        timer.daemon = True
        timer.start()
        try:
            conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), headers={"Connection": "close"})
            answer = conn.getresponse()
            if answer.status != 200:
                raise OSError(f"the server answered {answer.status}")
            raw = answer.read(limit + 1)
        finally:
            timer.cancel()
    except http.client.HTTPException as e:
        raise OSError(f"not a proper HTTP answer ({type(e).__name__})") from None
    finally:
        if conn is not None:
            conn.close()
    if late.is_set():
        raise TimeoutError(f"not complete after {seconds:g} seconds")
    if len(raw) > limit:
        raise ValueError(f"larger than {limit} bytes")
    return raw
