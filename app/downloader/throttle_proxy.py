"""Download bandwidth limit.

icloudpd has no speed-limit option, and Windows' policy-based QoS only throttles
uploads. When the user sets a limit, PhotoVault runs this small HTTPS tunnel
(HTTP CONNECT) proxy for the duration of the backup and points icloudpd at it
through the HTTPS_PROXY environment variable (honoured by the `requests`
library icloudpd uses). Traffic stays end-to-end encrypted: the proxy only
relays bytes and paces them.

Safety:
- listens on 127.0.0.1 only, on a random port, and only while a limited backup runs;
- tunnels only to Apple hosts on port 443; anything else is refused;
- does not exist at all when no limit is set.
"""

from __future__ import annotations

import logging
import select
import socket
import threading
import time

log = logging.getLogger(__name__)

ALLOWED_SUFFIXES = (".icloud.com", ".apple.com", ".icloud-content.com", ".cdn-apple.com",
                    ".apple-cloudkit.com", ".icloud.com.cn", ".apple.com.cn")


def host_allowed(host: str, port: int, extra: tuple[str, ...] = ()) -> bool:
    host = host.lower().rstrip(".")
    if host in extra:
        return True
    return port == 443 and any(host == s[1:] or host.endswith(s) for s in ALLOWED_SUFFIXES)


class TokenBucket:
    def __init__(self, rate_bytes_per_s: float) -> None:
        self.rate = float(rate_bytes_per_s)
        self.tokens = self.rate
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def take(self, n: int) -> None:
        """Block until n bytes may pass (shared by all connections)."""
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.rate, self.tokens + (now - self.last) * self.rate)
                self.last = now
                if self.tokens >= n or self.tokens >= self.rate:
                    self.tokens -= n
                    return
                wait = (n - self.tokens) / self.rate
            time.sleep(min(wait, 0.25))


class ThrottleProxy:
    CHUNK = 16 * 1024

    def __init__(self, kilobytes_per_s: int, *, extra_hosts: tuple[str, ...] = ()) -> None:
        self.bucket = TokenBucket(kilobytes_per_s * 1024)
        self.extra_hosts = extra_hosts
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(16)
        self.port = self.server.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, name="throttle-proxy", daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def env(self) -> dict[str, str]:
        return {"HTTPS_PROXY": self.url, "https_proxy": self.url, "NO_PROXY": "", "no_proxy": ""}

    def start(self) -> "ThrottleProxy":
        self._thread.start()
        log.info("Bandwidth limit active (local proxy on 127.0.0.1:%d)", self.port)
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self.server.close()
        except OSError:
            pass

    def __enter__(self) -> "ThrottleProxy":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, addr = self.server.accept()
            except OSError:
                return
            if addr[0] != "127.0.0.1":
                client.close()
                continue
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 8192:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            host, _, port_s = parts[1].rpartition(":")
            port = int(port_s) if port_s.isdigit() else 0
            if not host_allowed(host, port, self.extra_hosts):
                log.warning("Bandwidth proxy refused a tunnel to %s:%s", host, port)
                client.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            upstream = socket.create_connection((host, port), timeout=30)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            rest = head.split(b"\r\n\r\n", 1)[1]
            if rest:
                upstream.sendall(rest)
            client.settimeout(None)
            upstream.settimeout(None)
            self._relay(client, upstream)
        except OSError:
            pass
        finally:
            for s in (client, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _relay(self, client: socket.socket, upstream: socket.socket) -> None:
        socks = [client, upstream]
        while not self._stop.is_set():
            readable, _, _ = select.select(socks, [], [], 1.0)
            for s in readable:
                data = s.recv(self.CHUNK)
                if not data:
                    return
                if s is upstream:
                    self.bucket.take(len(data))   # throttle downloads (Apple -> PC)
                    client.sendall(data)
                else:
                    upstream.sendall(data)
