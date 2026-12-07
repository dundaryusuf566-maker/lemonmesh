"""Bounded-concurrency HTTP gateway with explicit failure semantics."""
import hmac
from importlib import resources
import json
import os
import math
import select
import socket
import ssl
import threading
import time
import tomllib
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPException
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler, HTTPSHandler

from .hardware import snapshot, memory_snapshot
from . import __version__
from .stream_state import StreamState
from .upstream import Exchange, Timeouts
from .request_reader import DeadlineReader
from .lemonade import model_facts, ready_entries
from . import context, scheduler
from .errors import MAX_ERROR_BODY, CONTEXT_CODE, upstream_error_envelope, is_client_rejection, preflight_envelope

# Immutable after creation; share trust configuration, not connections or handlers.
# Building urllib's default HTTPSHandler for every HTTP request reloads Windows
# certificate stores even when the configured upstream is plain loopback HTTP.
_TLS_CONTEXT = ssl.create_default_context()


LOOPBACK = ("127.0.0.1", "localhost", "::1")
# Status page assets: static, data-free files, so they are served without the API key.
_STATIC = {"/mesh": ("index.html", "text/html; charset=utf-8"), "/mesh/": ("index.html", "text/html; charset=utf-8"),
           "/mesh/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/mesh/app.css": ("app.css", "text/css; charset=utf-8"),
           "/mesh/icon.svg": ("icon.svg", "image/svg+xml"), "/favicon.ico": ("icon.svg", "image/svg+xml")}
_STATIC_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_asset_cache = {}


def static_asset(name):
    if name not in _asset_cache:
        _asset_cache[name] = resources.files(__package__).joinpath("static", name).read_bytes()
    return _asset_cache[name]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_upstream(request, timeout):
    # Explicitly configured nodes bypass ambient proxy settings; never follow redirects.
    return build_opener(ProxyHandler({}), NoRedirect(),
                        HTTPSHandler(context=_TLS_CONTEXT)).open(request, timeout=timeout)


@dataclass
class Node:
    name: str
    base_url: str
    models: list[str]
    max_inflight: int = 1
    api_key_env: str | None = None
    # Standby nodes get work only when no active node can take it (down, unloaded, too small a window).
    # Use for a CPU node on the same PC as a GPU node: running both at once slows the GPU (measured).
    standby: bool = False
    healthy: bool = False
    inflight: int = 0
    dispatched: int = 0
    completed: int = 0
    failures: int = 0
    health_mode: str = "basic"
    ready_models: list[str] | None = None
    health_error: str | None = None
    rejected: int = 0  # Upstream refused the request itself (e.g. context overflow); node stays healthy.
    context_windows: dict = field(default_factory=dict)  # model -> n_ctx (Lemonade health or upstream errors)
    devices: dict = field(default_factory=dict)  # model -> device reported by Lemonade (cpu, gpu, npu...)
    present_models: list = field(default_factory=list)  # loaded per Lemonade, ready or not (e.g. busy)
    speed: scheduler.Speed = field(default_factory=scheduler.Speed)  # measured from our own traffic

    def busy_with(self, model):
        """Running our requests and the model is still there (or the probe timed out): transient."""
        return self.inflight > 0 and (model in self.present_models or self.health_error == "health_probe_failed")

    def model_ready(self, model):
        return self.healthy and model in (self.models if self.health_mode == "basic" else (self.ready_models or []))

    def headers(self):
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if not key:
                raise ValueError("Missing upstream API key environment variable")
            return {"Authorization": f"Bearer {key}"}
        return {}


def load_nodes(path):
    with open(path, "rb") as file:
        return nodes_from_rows(tomllib.load(file).get("nodes", []))


def nodes_from_rows(rows):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Configure nodes as [[nodes]] tables")
    nodes = []
    for row in rows:
        unknown = set(row) - {"name", "base_url", "models", "max_inflight", "api_key_env", "health_mode", "standby"}
        if unknown:
            raise ValueError("Unknown node setting(s): " + ", ".join(sorted(unknown)))
        node = Node(**row)
        if node.health_mode not in ("basic", "lemonade"):
            raise ValueError("health_mode must be basic or lemonade")
        url = urlsplit(node.base_url)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username
                or url.password or url.query or url.fragment):
            raise ValueError("Each node needs an HTTP(S) base URL without credentials, query or fragment")
        if not isinstance(node.standby, bool):
            raise ValueError("standby must be true or false")
        if (not isinstance(node.max_inflight, int) or node.max_inflight < 1
                or not isinstance(node.models, list) or not node.models
                or not all(isinstance(m, str) and m for m in node.models)):
            raise ValueError("Each node needs model IDs and positive max_inflight")
        node.base_url = node.base_url.rstrip("/")
        nodes.append(node)
    if not nodes or len({n.name for n in nodes}) != len(nodes):
        raise ValueError("Configure at least one node with unique names")
    return nodes


class Pool:
    def __init__(self, nodes, queue_capacity=8, min_free_memory_bytes=0, memory_reader=memory_snapshot):
        if not isinstance(queue_capacity, int) or not 0 <= queue_capacity <= 1024:
            raise ValueError("queue_capacity must be 0..1024")
        if not isinstance(min_free_memory_bytes, int) or min_free_memory_bytes < 0:
            raise ValueError("min_free_memory_bytes must be a nonnegative integer")
        self.nodes = nodes
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        self.probe_lock = threading.Lock()
        self.checked_at = 0.0
        self.health_ttl = 2.0
        self.refreshing = False
        self.queue_capacity = queue_capacity
        self.min_free_memory_bytes = min_free_memory_bytes
        self.memory_reader = memory_reader
        self.pending = []
        self.metrics = dict(queued_total=0, admitted_from_queue=0, queue_full=0,
                            timed_out=0, cancelled=0, memory_deferred=0,
                            timed_out_memory=0, timed_out_capacity=0, timed_out_fifo=0,
                            no_healthy_node=0, wait_seconds_total=0.0, wait_seconds_max=0.0,
                            timed_out_faster_node=0, held_for_faster_node=0, route_least_loaded=0,
                            route_fastest=0, route_slow_node_helps=0, route_regret_bound=0)
        self.metrics["timed_out_health"] = 0
        self.metrics["timed_out_busy"] = 0
        self.metrics["busy_not_ready_waits"] = 0

    def memory_allowed(self, node, memory):
        # This host's RAM says nothing about a remote node's available memory.
        local = urlsplit(node.base_url).hostname in ("127.0.0.1", "localhost", "::1")
        return (not local or self.min_free_memory_bytes == 0 or
                (memory is not None and memory["available_bytes"] >= self.min_free_memory_bytes))

    def refresh(self):
        with self.probe_lock:
            if time.monotonic() - self.checked_at < self.health_ttl:
                return
            for node in self.nodes:
                ready_models = []
                present = []
                facts = {}
                error = None
                healthy = False
                try:
                    request = Request(node.base_url + "/health", headers=node.headers())
                    with open_upstream(request, 2) as response:
                        healthy = response.status == 200
                        if healthy and node.health_mode == "lemonade":
                            body = response.read(65537)
                            if len(body) > 65536:
                                raise ValueError("Oversized health response")
                            health = json.loads(body)
                            facts = {name: model_facts(entry) for name, entry in ready_entries(health)
                                     if name in node.models}
                            ready_models = sorted(facts)
                            present = sorted({e["model_name"] for e in health["all_models_loaded"]
                                              if isinstance(e, dict) and e.get("loaded") is True
                                              and e.get("model_name") in node.models})
                            if not ready_models:
                                error = "no_ready_model"
                        elif healthy:
                            ready_models = list(node.models)
                except (OSError, URLError, ValueError, HTTPException):
                    healthy = False
                    error = "health_probe_failed"
                with self.lock:
                    node.healthy = healthy
                    node.ready_models = ready_models
                    node.health_error = error
                    if healthy and ready_models and not set(ready_models) <= set(node.ready_models or []):
                        node.speed.forget()  # (re)loaded model: old speed may not apply any more
                    node.present_models = present
                    for model, fact in facts.items():
                        if fact["window"]:
                            node.context_windows[model] = fact["window"]  # per request (per slot)
                        if fact["device"]:
                            node.devices[model] = fact["device"]
            self.checked_at = time.monotonic()

    def refresh_queued(self):
        """Called under the pool lock. At most one queued refresh worker per pool."""
        if self.refreshing:
            return
        self.refreshing = True

        def work():
            try:
                self.refresh()
            finally:
                with self.changed:
                    self.refreshing = False
                    self.changed.notify_all()
        try:
            threading.Thread(target=work, daemon=True, name="lemonmesh-health-refresh").start()
        except BaseException:
            self.refreshing = False
            raise

    def acquire(self, model, wait_timeout=0, cancelled=lambda: False, budget=None, tokens=None):
        if not math.isfinite(wait_timeout) or wait_timeout < 0:
            raise ValueError("wait_timeout must be finite and nonnegative")
        self.refresh()
        with self.changed:
            matching = [n for n in self.nodes if model in n.models]
            if not matching:
                return None, 404
            if budget:
                matching = [n for n in matching if not context.excluded(n, model, budget)]
                if not matching:
                    return None, 400  # the prompt is longer than every known window for this model
            ticket = None
            began = time.monotonic()
            memory_counted = False
            held = False
            held_since = None  # regret is measured from when we chose to wait, not from arrival
            tokens = tokens or scheduler.DEFAULT_OUTPUT_TOKENS
            try:
                while True:
                    if cancelled():
                        self.metrics["cancelled"] += 1
                        return None, 499
                    if ticket is not None and time.monotonic() - began >= wait_timeout:
                        self.metrics["timed_out"] += 1
                        self.metrics["timed_out_" + ticket["reason"]] += 1
                        return None, 504
                    health_pending = self.refreshing or time.monotonic() - self.checked_at >= self.health_ttl
                    if health_pending:
                        self.refresh_queued()
                    healthy = [n for n in matching if n.model_ready(model)]
                    # A node still running our own requests that reports "not ready" (or answers its
                    # health probe slowly) is busy, not gone: wait for it instead of failing fast.
                    # If it really died, those requests fail, release their slots, and we 503 next loop.
                    busy = not healthy and wait_timeout > 0 and any(n.busy_with(model) for n in matching)
                    if not healthy and not health_pending and not busy:
                        self.metrics["no_healthy_node"] += 1
                        return None, 503
                    memory = self.memory_reader() if self.min_free_memory_bytes else None
                    eligible = [n for n in healthy if self.memory_allowed(n, memory)]
                    # Prefer nodes that hold the whole request (prompt + max_tokens), waiting for them
                    # if needed, so long inputs are not silently cut short on a small-window node.
                    roomy = [n for n in eligible if context.roomy(n, model, budget)] if budget else eligible
                    targets = roomy or eligible
                    active = [n for n in targets if not n.standby]
                    if active:  # standby nodes only step in when no active node can serve this request
                        targets = active
                    available = [n for n in targets if n.inflight < n.max_inflight]
                    first = not self.pending or self.pending[0] is ticket
                    if first and available and not health_pending:
                        now = time.monotonic()
                        can_wait = ticket is not None or (wait_timeout > 0 and len(self.pending) < self.queue_capacity)
                        depth = len(self.pending) + (0 if ticket is not None else 1)
                        held_for = now - held_since if held_since is not None else 0.0
                        node, decision = scheduler.choose(targets, available, tokens, depth, held_for, now, can_wait)
                        if node is not None:
                            node.inflight += 1
                            node.dispatched += 1
                            node.speed.starts.append(now)
                            self.metrics["route_" + decision] += 1
                            if ticket is not None:
                                self.metrics["admitted_from_queue"] += 1
                            return node, 200
                        if not held:
                            self.metrics["held_for_faster_node"] += 1
                            held_since = now
                        held = True
                    else:
                        held = False
                        held_since = None
                    if not eligible and not memory_counted and not health_pending and not busy:
                        self.metrics["memory_deferred"] += 1
                        memory_counted = True
                    if ticket is None:
                        if wait_timeout == 0 or len(self.pending) >= self.queue_capacity:
                            self.metrics["queue_full"] += 1
                            return None, 429
                        ticket = {"since": began, "reason": "capacity"}
                        self.pending.append(ticket)
                        self.metrics["queued_total"] += 1
                    if busy and ticket.get("reason") != "busy":
                        self.metrics["busy_not_ready_waits"] += 1
                    ticket["reason"] = ("health" if health_pending else "busy" if busy else
                                        "memory" if not eligible else "fifo" if not first else
                                        "faster_node" if held else "capacity")
                    self.changed.wait(min(0.1, max(0, wait_timeout - (time.monotonic() - began))))
            finally:
                if ticket is not None:
                    self.pending.pop(next(i for i, entry in enumerate(self.pending) if entry is ticket))
                    waited = time.monotonic() - began
                    self.metrics["wait_seconds_total"] += waited
                    self.metrics["wait_seconds_max"] = max(self.metrics["wait_seconds_max"], waited)
                    self.changed.notify_all()

    def observe(self, node, ttft, tpot):
        with self.lock:
            node.speed.observe(ttft, tpot)

    def release(self, node, success, rejected=False):
        with self.changed:
            node.inflight -= 1
            if node.speed.starts:
                node.speed.starts.pop(0)
            if set(node.ready_models or []) != set(node.present_models or node.ready_models or []):
                # The node finished work while reporting a loaded model as not ready: re-probe
                # before anyone queued is rejected on that stale answer.
                self.checked_at = 0.0
            node.completed += int(success)
            node.rejected += int(rejected and not success)
            node.failures += int(not success and not rejected)
            self.changed.notify_all()

    def queue_status(self):
        memory = self.memory_reader()
        with self.lock:
            return {**self.metrics, "depth": len(self.pending), "capacity": self.queue_capacity,
                    "oldest_wait_seconds": time.monotonic() - self.pending[0]["since"] if self.pending else 0.0,
                    "min_free_memory_bytes": self.min_free_memory_bytes,
                    "available_memory_bytes": memory["available_bytes"] if memory else None,
                    "memory_telemetry_available": memory is not None,
                    "waiting_reasons": {reason: sum(t["reason"] == reason for t in self.pending)
                                        for reason in ("capacity", "memory", "fifo", "health", "busy", "faster_node")}}

    def status(self):
        self.refresh()
        with self.lock:
            return [{k: getattr(n, k) for k in ("name", "models", "healthy", "max_inflight",
                     "inflight", "dispatched", "completed", "failures", "rejected", "health_mode", "standby",
                     "ready_models", "health_error")} | {"context_windows": dict(n.context_windows),
                                                         "devices": dict(n.devices),
                                                         "speed": n.speed.snapshot()}
                    for n in self.nodes]


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, *, max_connections=64):
        if type(max_connections) is not int or not 1 <= max_connections <= 1024:
            raise ValueError("max_connections must be 1..1024")
        self.max_connections = max_connections
        self.connection_slots = threading.BoundedSemaphore(max_connections)
        self.connection_lock = threading.Lock()
        self.active_connections = self.rejected_connections = 0
        # socketserver's default listen backlog is 5: a burst of 6+ simultaneous connects made the
        # extra clients wait for a TCP retransmit (~1 s, measured) or be refused. Match the handler cap.
        self.request_queue_size = max(max_connections, 16)
        super().__init__(address, handler)

    def connection_status(self):
        with self.connection_lock:
            return dict(active=self.active_connections, limit=self.max_connections, rejected=self.rejected_connections)

    def process_request(self, request, client_address):
        if not self.connection_slots.acquire(blocking=False):
            with self.connection_lock:
                self.rejected_connections += 1
            # No extra handler/thread, and never block the accept loop on a slow reader.
            try:
                request.setblocking(False)
                request.send(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\nRetry-After: 1\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        with self.connection_lock:
            self.active_connections += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release_connection()
            raise

    def _release_connection(self):
        with self.connection_lock:
            self.active_connections -= 1
        self.connection_slots.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_connection()


def make_server(nodes, host="127.0.0.1", port=8080, *, queue_capacity=8,
                queue_timeout=15, min_free_memory_bytes=512 * 1024 * 1024, timeouts=None, max_connections=64,
                header_timeout=10, body_timeout=30):
    if any(not math.isfinite(value) or not 0 < value <= 3600 for value in (header_timeout, body_timeout)):
        raise ValueError("Client upload timeouts must be finite and in (0, 3600]")
    if not math.isfinite(queue_timeout) or not 0 <= queue_timeout <= 300:
        raise ValueError("queue_timeout must be 0..300 seconds")
    pool = Pool(nodes, queue_capacity, min_free_memory_bytes)
    timeouts = timeouts or Timeouts()
    lifecycle = {key: 0 for key in ("connect_timeout", "first_token_timeout", "idle_timeout", "total_timeout", "client_disconnected")}
    uploads = {"header_timeout": 0, "body_timeout": 0}
    rejections = {CONTEXT_CODE: 0, "context_length_exceeded_preflight": 0, "other_client_error": 0,
                  "upstream_error": 0, "stream_error_event": 0}
    context_routing = {"byte_bound": 0, "tokenizer": 0, "unavailable": 0}
    api_key = os.environ.get("LEMONMESH_API_KEY")
    loopback_only = host in LOOPBACK
    if not loopback_only and not api_key:
        raise ValueError("Set LEMONMESH_API_KEY before listening outside localhost")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)
            def expired(phase):
                with pool.lock:
                    uploads[phase + "_timeout"] += 1
            self.rfile = DeadlineReader(self.rfile, self.connection, expired)
            self.rfile.set_phase("header", header_timeout)

        def parse_request(self):
            parsed = super().parse_request()
            if parsed:
                self.rfile.set_phase("body", body_timeout) if self.command == "POST" else self.rfile.set_phase(None)
            return parsed

        def log_message(self, fmt, *args):
            pass  # Avoid recording prompts, credentials or request paths.

        def send_json(self, status, data, headers=None):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def record_speed(self, node, tracker, body_copy, sent_at, first_output_at):
            done = time.monotonic()
            try:
                if tracker:
                    # Count tokens, not SSE events: a fast backend can pack many tokens into one event
                    # (measured: the GPU node looked 35x slower when events were counted).
                    tokens = tracker.usage_tokens or round(tracker.output_chars / scheduler.CHARS_PER_TOKEN)
                    if first_output_at is None or tokens < 2:
                        return
                    ttft = first_output_at - sent_at
                    tpot = (done - first_output_at) / (tokens - 1)
                else:
                    usage = json.loads(bytes(body_copy)).get("usage") or {}
                    tokens = usage.get("completion_tokens")
                    if not isinstance(tokens, int) or tokens < 1:
                        return
                    ttft, tpot = None, (done - sent_at) / tokens
                pool.observe(node, ttft, tpot)
            except (ValueError, AttributeError, TypeError):
                pass  # measurement only; never affects the response

        def send_static(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", _STATIC_CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def error(self, status, message, code=None):
            self.send_json(status, {"error": {"message": message, "type": "lemonmesh_error",
                                              "code": code or f"http_{status}", "param": None}})

        def same_origin(self):
            """Browser-safety checks; ordinary API clients send neither a foreign Host nor an Origin.

            A loopback gateway without a key would otherwise accept cross-site "simple" POSTs
            (text/plain) from any web page the user visits, and DNS rebinding could read responses.
            """
            host = self.headers.get("Host")
            if loopback_only and host is not None:
                try:
                    name = urlsplit("//" + host).hostname
                except ValueError:
                    name = None
                if name not in LOOPBACK:
                    self.error(403, "Host header must name the loopback address this gateway listens on",
                               "host_not_allowed")
                    return False
            origin = self.headers.get("Origin")
            if origin is not None and (host is None or origin not in ("http://" + host, "https://" + host)):
                self.error(403, "Cross-origin browser requests are not allowed", "cross_origin_forbidden")
                return False
            return True

        def authorized(self):
            if api_key and not hmac.compare_digest(
                    self.headers.get("Authorization", "").encode(), ("Bearer " + api_key).encode()):
                self.error(401, "Invalid or missing API key")
                return False
            return True

        def disconnected(self):
            try:
                readable, _, _ = select.select([self.connection], [], [], 0)
                return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
            except OSError:
                return True

        def do_GET(self):
            if not self.same_origin():
                return
            static_path = self.path.split("?", 1)[0]  # /mesh?refresh=0.5 is the same page
            if static_path in _STATIC:
                name, kind = _STATIC[static_path]
                return self.send_static(static_asset(name), kind)
            if not self.authorized():
                return
            if self.path == "/health":
                self.send_json(200, {"status": "ok", "service": "lemonmesh", "version": __version__})
            elif self.path == "/ready":
                nodes = pool.status()
                ready = any(n["healthy"] and n["ready_models"] for n in nodes)
                self.send_json(200 if ready else 503, {"ready": ready, "nodes": nodes})
            elif self.path == "/mesh/status":
                with pool.lock:
                    lifecycle_snapshot = dict(lifecycle)
                    upload_snapshot = dict(uploads)
                    rejection_snapshot = dict(rejections)
                    routing_snapshot = dict(context_routing)
                self.send_json(200, {"nodes": pool.status(), "hardware": snapshot(),
                                     "connections": self.server.connection_status(),
                                     "uploads": upload_snapshot,
                                     "upload_timeouts": {"header": header_timeout, "body": body_timeout},
                                     "lifecycle": lifecycle_snapshot, "upstream_timeouts": vars(timeouts),
                                     "rejections": rejection_snapshot, "context_routing": routing_snapshot,
                                     "queue": {**pool.queue_status(), "timeout_seconds": queue_timeout}})
            elif self.path == "/v1/models":
                self.send_json(200, {"object": "list", "data": [
                    {"id": m, "object": "model", "owned_by": "lemonmesh"}
                    for m in sorted({m for n in pool.nodes for m in n.models})]})
            else:
                self.error(404, "Unknown endpoint")

        def do_POST(self):
            if not self.same_origin() or not self.authorized():
                return
            if self.path != "/v1/chat/completions":
                return self.error(404, "Unknown endpoint")
            try:
                if self.headers.get("Transfer-Encoding"):
                    return self.error(400, "Use Content-Length; chunked request bodies are unsupported")
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1:
                    return self.error(400, "Exactly one Content-Length is required")
                length = int(lengths[0])
                if not 0 < length <= 1024 * 1024:
                    return self.error(413, "Body must be between 1 byte and 1 MiB")
                body = self.rfile.read(length)
                self.rfile.set_phase(None)
                if len(body) != length:
                    return self.error(400, "Incomplete request body")
                payload = json.loads(body)
                if (not isinstance(payload, dict) or not isinstance(payload.get("model"), str)
                        or not isinstance(payload.get("messages"), list) or not payload["messages"]
                        or not isinstance(payload.get("stream", False), bool)):
                    return self.error(400, "Expected model, nonempty messages array and optional boolean stream")
            except TimeoutError:
                self.close_connection = True
                return self.error(408, "Request body upload deadline exceeded")
            except (ValueError, OSError):
                return self.error(400, "Invalid or incomplete JSON body")
            admission_start = time.perf_counter()
            budget = None
            try:
                pool.refresh()  # cached; gives the context windows the budget is checked against
                budget = context.plan(pool, open_upstream, payload["model"], payload)
            except (OSError, ValueError, KeyError, TypeError):
                budget = None  # pre-flight is an optimisation; the backend still enforces its limit
            if budget:
                with pool.lock:
                    context_routing[budget["method"]] += 1
            wanted = payload.get("max_completion_tokens", payload.get("max_tokens"))
            wanted = wanted if isinstance(wanted, int) and not isinstance(wanted, bool) and wanted > 0 else None
            node, status = pool.acquire(payload["model"], queue_timeout, self.disconnected, budget,
                                        min(wanted or scheduler.DEFAULT_OUTPUT_TOKENS, 4096))
            admission_ms = (time.perf_counter() - admission_start) * 1000
            if node is None:
                if status == 499:
                    self.close_connection = True
                    return
                if status == 400:
                    with pool.lock:
                        rejections["context_length_exceeded_preflight"] += 1
                    envelope = preflight_envelope(payload["model"], budget,
                                                  [n for n in pool.nodes if payload["model"] in n.models])
                    return self.send_json(400, envelope, {"X-LemonMesh-Error-Code": CONTEXT_CODE})
                return self.error(status, {404: "Model not configured", 503: "No ready node for requested model",
                                           429: "Admission queue full or waiting disabled",
                                           504: "Admission timeout: capacity or memory unavailable"}[status])
            success = False
            rejected = False
            started = False
            exchange = Exchange(timeouts, self.disconnected, self.connection, _TLS_CONTEXT)
            sent_at = time.monotonic()
            first_output_at = None
            body_copy = bytearray()
            try:
                with exchange:
                    upstream = exchange.open(node.base_url + "/chat/completions", body,
                                             {**node.headers(), "Content-Type": "application/json"})
                    if not 200 <= upstream.status < 300:
                        # Keep the upstream's reason (e.g. context_length_exceeded) instead of a generic 4xx.
                        raw = upstream.read(MAX_ERROR_BODY + 1)
                        status, envelope, code = upstream_error_envelope(
                            upstream.status, raw if len(raw) <= MAX_ERROR_BODY else None, node.name)
                        rejected = is_client_rejection(upstream.status, code)
                        with pool.lock:
                            if code == CONTEXT_CODE:
                                rejections[CONTEXT_CODE] += 1
                                window = envelope["error"]["lemonmesh"].get("context_window")
                                if window:
                                    node.context_windows[payload["model"]] = window
                            else:
                                rejections["other_client_error" if rejected else "upstream_error"] += 1
                        return self.send_json(status, envelope, {"X-LemonMesh-Node": node.name,
                                                                 "X-LemonMesh-Error-Code": code})
                    streaming = payload.get("stream", False)
                    if streaming and "text/event-stream" not in upstream.headers.get("Content-Type", ""):
                        raise ValueError("Expected upstream SSE response")
                    tracker = StreamState() if streaming else None
                    expected_length = upstream.headers.get("Content-Length")
                    expected_length = int(expected_length) if expected_length is not None else None
                    received = 0
                    delivered = False
                    self.send_response(upstream.status)
                    self.send_header("Content-Type", upstream.headers.get("Content-Type", "application/json"))
                    self.send_header("X-LemonMesh-Node", node.name)
                    self.send_header("X-LemonMesh-Admission-Ms", f"{admission_ms:.3f}")
                    if budget:
                        self.send_header("X-LemonMesh-Context-Check", budget["method"] + (
                            f"; prompt_tokens={budget['prompt_tokens_min']}" if budget["prompt_tokens_min"] else ""))
                    self.send_header("Connection", "close")
                    started = True
                    exchange.started()
                    self.end_headers()
                    self.close_connection = True
                    while chunk := upstream.read1(16384):
                        exchange.check()
                        if self.disconnected():
                            exchange.abort("client_disconnected")
                            exchange.check()
                        received += len(chunk)
                        if tracker:
                            try:
                                tracker.feed(chunk)
                            except ValueError:
                                if tracker.error_event:
                                    # Forward the upstream error event so OpenAI clients can raise it,
                                    # then close: an errored stream is never reported as success.
                                    with pool.lock:
                                        rejections["stream_error_event"] += 1
                                    self.wfile.write(chunk)
                                    self.wfile.flush()
                                raise
                        exchange.progress(output=tracker.has_output if tracker else True)
                        if first_output_at is None and (tracker.has_output if tracker else True):
                            first_output_at = time.monotonic()
                        if not tracker and expected_length is not None and expected_length <= 1024 * 1024:
                            body_copy += chunk  # small JSON body: read usage for the speed estimate
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        # Stop as soon as the full response is delivered. Waiting for upstream EOF let a
                        # client that closes right after reading (normal behaviour) be misread as a
                        # disconnect, turning a delivered answer into a node failure.
                        if (tracker.done if tracker else received == expected_length):
                            delivered = True
                            break
                    if not delivered:
                        exchange.check()
                        if tracker:
                            raise ValueError("Upstream stream ended before DONE")
                        if expected_length is not None and received != expected_length:
                            raise ValueError("Incomplete upstream body")
                    success = True
                    self.record_speed(node, tracker, body_copy, sent_at, first_output_at)
            except (OSError, URLError, ValueError, HTTPException):
                if not started and exchange.reason != "client_disconnected":
                    self.error(504 if exchange.reason else 502,
                               "Upstream " + exchange.reason if exchange.reason else "Upstream connection failed")
                # Never replay POSTs: upstream may already have generated tokens.
            finally:
                if exchange.reason and not success:
                    with pool.lock:
                        lifecycle[exchange.reason] += 1
                pool.release(node, success, rejected)

    server = Server((host, port), Handler, max_connections=max_connections)
    server.pool = pool
    return server
