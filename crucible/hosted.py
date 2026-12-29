"""The web app on a public host: `python -m crucible.hosted`, behind a proxy that ends https.

`crucible serve` stays on loopback. This serves the same pages with the same limits, and answers only to the host names in
CRUCIBLE_HOSTS. PORT is the port to listen on."""

from __future__ import annotations

import os
import re
import signal
import sys
from collections.abc import Mapping
from http.server import ThreadingHTTPServer

from .server import Handler, _Server

NAME = re.compile(r"(?=.{1,253}\Z)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def settings(env: Mapping[str, str]) -> tuple[list[str], int]:
    names = [n.strip().lower() for n in env.get("CRUCIBLE_HOSTS", "").split(",")]
    if not all(NAME.fullmatch(n) for n in names):
        raise ValueError("CRUCIBLE_HOSTS must be the page's public host names, separated by commas, without https:// or a port")
    port = env.get("PORT", "8080")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
        raise ValueError("PORT must be a port number")
    return names, int(port)


def make_hosted(names: list[str], port: int, bind: str = "0.0.0.0") -> ThreadingHTTPServer:  # noqa: S104 (public on purpose)
    class Hosted(Handler):
        def _host_allowed(self) -> bool:
            return self.headers.get("Host", "").lower() in names

        def _origin_allowed(self, origin: str) -> bool:
            return origin == f"https://{self.headers.get('Host', '').lower()}"

        def _send(self, *args, **kwargs):
            self.close_connection = True    # the proxy would reuse a connection that this server is about to time out
            super()._send(*args, **kwargs)

        do_HEAD = Handler.do_GET    # link previews and uptime checks ask this way

    return _Server((bind, port), Hosted)


def main() -> int:
    try:
        httpd = make_hosted(*settings(os.environ))
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, signal.default_int_handler)     # how a platform stops a container: same as Ctrl+C
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
