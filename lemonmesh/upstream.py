"""One owned HTTP connection per inference, interrupted by a bounded watchdog."""
from dataclasses import dataclass
import http.client
import math
import socket
import threading
import time
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Timeouts:
    connect: float = 10
    first_token: float = 60
    idle: float = 30
    total: float = 300

    def __post_init__(self):
        if any(not math.isfinite(v) or not 0 < v <= 3600 for v in
               (self.connect, self.first_token, self.idle, self.total)):
            raise ValueError("Upstream timeouts must be finite, positive and at most 3600 seconds")


class Exchange:
    """No redirects, proxies, retries, or shared mutable connections.

    OS DNS resolution cannot be interrupted by Python socket shutdown. Numeric
    addresses avoid that limitation. Capacity stays owned until the handler exits.
    """
    def __init__(self, timeouts, cancelled, client, tls_context):
        self.timeouts, self.cancelled, self.client = timeouts, cancelled, client
        self.tls_context = tls_context
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.sock = self.connection = self.response = None
        self.reason = None
        self.began = self.phase_since = self.last_byte = time.monotonic()
        self.connected = self.first_output = self.response_started = False
        self.monitor = threading.Thread(target=self._watch, daemon=True, name="lemonmesh-request-watchdog")

    def __enter__(self):
        self.monitor.start()
        return self

    def deadline_reason(self, now):
        if now - self.began >= self.timeouts.total:
            return "total_timeout"
        if not self.connected and now - self.began >= self.timeouts.connect:
            return "connect_timeout"
        if self.connected and not self.first_output and now - self.phase_since >= self.timeouts.first_token:
            return "first_token_timeout"
        if self.first_output and now - self.last_byte >= self.timeouts.idle:
            return "idle_timeout"
        return None

    def abort(self, reason):
        with self.lock:
            if self.reason is not None:
                return
            self.reason = reason
            upstream, downstream = self.sock, self.client if self.response_started else None
        for sock in (upstream, downstream):
            if sock:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if upstream:
            upstream.close()  # Also interrupts connect/TLS before a readable socket exists.

    def check(self):
        if self.reason:
            raise ConnectionAbortedError(self.reason)

    def _watch(self):
        while not self.stop.wait(.05):
            if self.cancelled():
                self.abort("client_disconnected")
                return
            with self.lock:
                reason = self.deadline_reason(time.monotonic())
            if reason:
                self.abort(reason)
                return

    def _register(self, sock):
        with self.lock:
            if self.reason:
                sock.close()
                self.check()
            self.sock = sock

    def open(self, url, body, headers):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Invalid upstream URL")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        self.check()
        last_error = None
        for family, kind, proto, _, address in addresses:
            sock = socket.socket(family, kind, proto)
            self._register(sock)
            try:
                remaining = min(self.timeouts.connect, self.timeouts.total) - (time.monotonic() - self.began)
                if remaining <= 0:
                    self.abort(self.deadline_reason(time.monotonic()) or "connect_timeout")
                    self.check()
                sock.settimeout(remaining)
                sock.connect(address)
                if parsed.scheme == "https":
                    sock = self.tls_context.wrap_socket(sock, server_hostname=parsed.hostname,
                                                        do_handshake_on_connect=False)
                    self._register(sock)
                    sock.do_handshake()
                self.check()
                sock.settimeout(None)  # Watchdog shutdown interrupts reads and writes.
                break
            except TimeoutError:
                sock.close()
                self.abort(self.deadline_reason(time.monotonic()) or "connect_timeout")
                self.check()
            except OSError as exc:
                sock.close()
                self.check()
                last_error = exc
        else:
            raise last_error or OSError("No upstream addresses")
        with self.lock:
            self.connected = True
            self.phase_since = self.last_byte = time.monotonic()
        self.connection = http.client.HTTPConnection(parsed.hostname, port)
        self.connection.sock = sock
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        self.connection.request("POST", path, body=body, headers={**headers, "Connection": "close"})
        self.response = self.connection.getresponse()
        self.check()
        return self.response

    def started(self):
        with self.lock:
            self.response_started = True
        self.check()

    def progress(self, output=False):
        with self.lock:
            self.last_byte = time.monotonic()
            self.first_output |= output
        self.check()

    def __exit__(self, *args):
        self.stop.set()
        self.monitor.join(timeout=1)
        if self.response:
            self.response.close()
        if self.connection:
            self.connection.close()
        if self.sock:
            self.sock.close()
