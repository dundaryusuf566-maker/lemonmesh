"""Experimental single-session loopback protocol for real greedy verification."""
import copy
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler

from .gateway import Server
from .paths import default_runtime_dir
from .native_worker import NativeWorker, WorkerError


class ProtocolError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def prefix_hash(tokens):
    return hashlib.sha256(struct.pack("<" + "i" * len(tokens), *tokens)).hexdigest()


def request_id(body):
    value = body.get("request_id")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        raise ProtocolError(400, "invalid_request_id", "Provide a 1..128 character request_id")
    return value


class SessionManager:
    def __init__(self, backend, ttl=300, clock=time.monotonic):
        if not 1 <= ttl <= 3600:
            raise ValueError("Session TTL must be 1..3600 seconds")
        self.backend, self.ttl, self.clock = backend, ttl, clock
        self.lock = threading.Lock()
        self.session = None
        self.metrics = dict(sessions_created=0, verifications=0, replay_hits=0, conflicts=0, native_failures=0)

    def conflict(self, code, message):
        self.metrics["conflicts"] += 1
        raise ProtocolError(409, code, message)

    def expire(self):
        if self.session and self.clock() - self.session["touched"] >= self.ttl:
            self.session = None
            self.backend.clear()
            return True
        return False

    def need_session(self, sid):
        if self.expire():
            raise ProtocolError(410, "session_expired", "Create a new session")
        if self.session is None or self.session["id"] != sid:
            raise ProtocolError(404, "unknown_session", "Session not found")
        return self.session

    def snapshot(self):
        s = self.session
        return {"session_id": s["id"], "version": s["version"], "position": len(s["tokens"]),
                "prefix_sha256": prefix_hash(s["tokens"]), "remaining_tokens": s["remaining"],
                "terminal": s["terminal"], "model_sha256": self.backend.model_sha256,
                "tokenizer_fingerprint": self.backend.tokenizer_fingerprint}

    def create(self, body):
        rid = request_id(body)
        if set(body) - {"request_id", "prompt", "max_output_tokens"}:
            raise ProtocolError(400, "unknown_field", "Unknown session field")
        prompt, budget = body.get("prompt"), body.get("max_output_tokens", 64)
        if not isinstance(prompt, str) or not 0 < len(prompt.encode("utf-8")) <= 2048:
            raise ProtocolError(400, "invalid_prompt", "Prompt must contain 1..2048 UTF-8 bytes")
        if type(budget) is not int or not 1 <= budget <= 128:
            raise ProtocolError(400, "invalid_budget", "max_output_tokens must be 1..128")
        fingerprint = digest(body)
        with self.lock:
            self.expire()
            if self.session:
                if rid == self.session["open_id"] and fingerprint == self.session["open_digest"]:
                    self.metrics["replay_hits"] += 1
                    self.session["touched"] = self.clock()
                    return copy.deepcopy(self.session["open_reply"])
                self.conflict("session_busy", "One active session is supported; close it first")
            tokens = self.backend.tokenize(prompt)
            if not tokens or len(tokens) + budget + 9 > 512:
                raise ProtocolError(400, "context_limit", "Prompt/output budget exceeds reserved context capacity")
            self.backend.reset(tokens)
            self.session = {"id": str(uuid.uuid4()), "version": 0, "tokens": list(tokens),
                            "remaining": budget, "terminal": False, "touched": self.clock(),
                            "open_id": rid, "open_digest": fingerprint, "receipts": {}}
            reply = {**self.snapshot(), "prompt_tokens": tokens, "max_draft_tokens": 8,
                     "session_ttl_seconds": self.ttl}
            self.session["open_reply"] = copy.deepcopy(reply)
            self.metrics["sessions_created"] += 1
            return reply

    def verify(self, sid, body):
        rid = request_id(body)
        required = {"request_id", "expected_version", "position", "prefix_sha256", "model_sha256",
                    "tokenizer_fingerprint", "draft_tokens"}
        if set(body) != required:
            raise ProtocolError(400, "invalid_fields", "All verification fields are required; extra fields are rejected")
        if type(body["expected_version"]) is not int or type(body["position"]) is not int:
            raise ProtocolError(400, "invalid_position", "Version and position must be integers")
        tokens = body["draft_tokens"]
        if (not isinstance(tokens, list) or not 1 <= len(tokens) <= 8 or
                any(type(t) is not int or not 0 <= t < self.backend.vocab_size for t in tokens)):
            raise ProtocolError(400, "invalid_draft", "Provide 1..8 valid target-vocabulary token IDs")
        fingerprint = digest(body)
        with self.lock:
            s = self.need_session(sid)
            if rid in s["receipts"]:
                previous_digest, reply = s["receipts"][rid]
                if fingerprint != previous_digest:
                    self.conflict("request_id_conflict", "request_id was already used with different content")
                s["touched"] = self.clock()
                self.metrics["replay_hits"] += 1
                return copy.deepcopy(reply)
            expected = self.snapshot()
            for field, actual in (("expected_version", s["version"]), ("position", len(s["tokens"])),
                                 ("prefix_sha256", expected["prefix_sha256"]),
                                 ("model_sha256", self.backend.model_sha256),
                                 ("tokenizer_fingerprint", self.backend.tokenizer_fingerprint)):
                if body[field] != actual:
                    self.conflict("state_conflict", f"Mismatched {field}; read the current session state")
            if s["terminal"] or s["remaining"] == 0:
                self.conflict("session_complete", "Output budget exhausted or EOS reached")
            result = self.backend.verify(tokens, s["remaining"])
            emitted, accepted = result.get("emitted"), result.get("accepted")
            if (not isinstance(emitted, list) or not 1 <= len(emitted) <= min(len(tokens) + 1, s["remaining"])
                    or any(type(t) is not int or not 0 <= t < self.backend.vocab_size for t in emitted)
                    or type(result.get("terminal")) is not bool
                    or type(accepted) is not int or not 0 <= accepted <= min(len(tokens), len(emitted))
                    or emitted[:accepted] != tokens[:accepted]
                    or result.get("position") != len(s["tokens"]) + len(emitted)
                    or result.get("kv_tail") != result["position"] - 1):
                self.session = None
                self.backend.close()
                raise WorkerError("Inconsistent native commit; verifier must be restarted")
            s["tokens"].extend(emitted)
            s["version"] += 1
            s["remaining"] -= len(emitted)
            s["terminal"] = bool(result["terminal"]) or s["remaining"] == 0
            s["touched"] = self.clock()
            reply = {**self.snapshot(), "request_id": rid, "accepted_draft_tokens": accepted,
                     "emitted_tokens": emitted}
            # <=128 receipts: every new request consumes at least one output token.
            s["receipts"][rid] = (fingerprint, copy.deepcopy(reply))
            self.metrics["verifications"] += 1
            return reply

    def get(self, sid):
        with self.lock:
            self.need_session(sid)
            return self.snapshot()

    def delete(self, sid):
        with self.lock:
            self.need_session(sid)
            self.session = None
            self.backend.clear()
            return {"closed": True}

    def failed(self):
        with self.lock:
            self.session = None
            self.metrics["native_failures"] += 1


def make_verifier_server(manager, port=8090, api_key=None):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *args):
            pass

        def send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_api(self):
            if self.headers.get("Origin"):
                raise ProtocolError(403, "origin_rejected", "Browser origins are not supported")
            if api_key and not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                                   ("Bearer " + api_key).encode()):
                raise ProtocolError(401, "unauthorized", "Invalid or missing API key")
            if self.command == "GET" and self.path == "/health":
                return (200 if manager.backend.ready else 503), {"status": "ok" if manager.backend.ready else "unavailable",
                             "protocol": "lemonmesh-greedy-v1", "engine_ready": manager.backend.ready}
            parts = self.path.strip("/").split("/")
            if self.command == "GET" and len(parts) == 2 and parts[0] == "sessions":
                return 200, manager.get(parts[1])
            if self.command == "DELETE" and len(parts) == 2 and parts[0] == "sessions":
                return 200, manager.delete(parts[1])
            if self.command != "POST":
                raise ProtocolError(404, "not_found", "Unknown endpoint")
            if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
                raise ProtocolError(400, "invalid_body", "Use application/json with Content-Length")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 32768:
                raise ProtocolError(413, "body_limit", "Request body must be 1..32768 bytes")
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ProtocolError(400, "incomplete_body", "Incomplete request")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ProtocolError(400, "invalid_body", "Expected a JSON object")
            if self.path == "/sessions":
                return 201, manager.create(body)
            if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "verify":
                return 200, manager.verify(parts[1], body)
            raise ProtocolError(404, "not_found", "Unknown endpoint")

        def dispatch(self):
            try:
                try:
                    status, body = self.handle_api()
                except ProtocolError as exc:
                    status, body = exc.status, {"error": {"code": exc.code, "message": exc.message}}
                except (ValueError, UnicodeError):
                    status, body = 400, {"error": {"code": "invalid_request", "message": "Malformed request"}}
                except WorkerError:
                    manager.failed()
                    status, body = 503, {"error": {"code": "native_unavailable", "message": "Session invalidated; restart verifier"}}
                self.send(status, body)
            except OSError:
                # Commit receipts are retained even if the response cannot reach the client.
                pass

        do_GET = do_POST = do_DELETE = dispatch

    return Server(("127.0.0.1", port), Handler)


def add_arguments(parser):
    parser.add_argument("--runtime", default=default_runtime_dir(),
                        help="llama.cpp CPU runtime folder (see lemonmesh/paths.py)")
    parser.add_argument("--model", required=True)
    parser.add_argument("--worker", default="artifacts/native/verify-worker.exe")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--session-ttl", type=int, default=300)
    parser.add_argument("--log", default="artifacts/verifier-native.log")


def run(args):
    backend = NativeWorker(args.runtime, args.model, args.worker, args.log)
    server = None
    try:
        manager = SessionManager(backend, args.session_ttl)
        server = make_verifier_server(manager, args.port, os.environ.get("LEMONMESH_VERIFIER_KEY"))
        print(f"Experimental greedy verifier: http://127.0.0.1:{server.server_port} (single session)", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.server_close()
        backend.close()
