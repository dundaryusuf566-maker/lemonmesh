"""Private pipe client for the pinned native verifier; no shell commands."""
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading

from .hardware import memory_snapshot


class WorkerError(RuntimeError):
    pass


class NativeWorker:
    def __init__(self, runtime, model, executable, log_path, timeout=60):
        self.timeout = timeout
        self.process = None
        self.log = None
        self.lock = threading.Lock()
        self.lines = queue.Queue(maxsize=4)
        runtime, model, executable = map(lambda p: Path(p).resolve(), (runtime, model, executable))
        if not model.is_file() or not executable.is_file():
            raise ValueError("Build verify-worker.exe and supply an existing GGUF model")
        memory = memory_snapshot()
        if memory is None or memory["available_bytes"] < 1024 ** 3:
            raise ValueError("Native verifier startup requires at least 1 GiB available RAM")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        version = subprocess.run([str(runtime / "llama-server.exe"), "--version"],
                                 capture_output=True, text=True, timeout=10, creationflags=flags, check=True)
        self.engine_version = (version.stdout + version.stderr).strip()
        if "59b716523" not in self.engine_version:
            raise ValueError("Native verifier requires llama.cpp commit 59b716523")
        with model.open("rb") as file:
            self.model_sha256 = hashlib.file_digest(file, "sha256").hexdigest()
        self.tokenizer_fingerprint = hashlib.sha256(
            (self.model_sha256 + ":tokenize:add_special=1:parse_special=1:v1").encode()).hexdigest()
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["PATH"] = str(runtime) + os.pathsep + env.get("PATH", "")
        try:
            self.log = open(log_path, "ab")
            self.process = subprocess.Popen([str(executable), str(runtime), str(model)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                text=True, encoding="utf-8", bufsize=1, env=env, creationflags=flags)
            threading.Thread(target=self._read, daemon=True).start()
            hello = self._receive()
            if not hello.get("ready") or hello.get("engine_commit") != "59b716523":
                raise WorkerError("Unexpected worker handshake")
            self.vocab_size = hello["vocab_size"]
        except BaseException:
            self.close()
            raise

    @property
    def ready(self):
        return self.process is not None and self.process.poll() is None

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(65537)
                self.lines.put(line)
                if not line:
                    return
        except (OSError, ValueError):
            self.lines.put("")

    def _receive(self):
        try:
            line = self.lines.get(timeout=self.timeout)
            if not line or len(line) > 65536:
                raise WorkerError("Native worker exited or returned an invalid frame")
            result = json.loads(line)
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise WorkerError("Native worker rejected request; session invalidated")
            return result
        except (queue.Empty, ValueError) as exc:
            raise WorkerError("Native worker timeout or malformed response") from exc

    def call(self, command):
        with self.lock:
            if not self.ready:
                raise WorkerError("Native worker is unavailable")
            try:
                self.process.stdin.write(command + "\n")
                self.process.stdin.flush()
                return self._receive()
            except (OSError, WorkerError):
                # Never replay a command whose commit status is uncertain.
                self.close()
                raise WorkerError("Native worker failed; restart verifier and create a new session") from None

    def tokenize(self, prompt):
        encoded = prompt.encode("utf-8")
        if not 0 < len(encoded) <= 2048:
            raise ValueError("Prompt must contain 1..2048 UTF-8 bytes")
        return self.call("TOKENIZE " + encoded.hex())["tokens"]

    def reset(self, tokens):
        return self.call("RESET " + str(len(tokens)) + " " + " ".join(map(str, tokens)))

    def verify(self, tokens, budget):
        return self.call(f"VERIFY {budget} {len(tokens)} " + " ".join(map(str, tokens)))

    def synchronize(self, tokens):
        return self.call("SYNC " + str(len(tokens)) + " " + " ".join(map(str, tokens)))

    def generate(self, count):
        """Local greedy generation for reference or independent draft; not an HTTP endpoint."""
        return self.call(f"GENERATE {count}")["tokens"]

    def state(self):
        return self.call("STATE")

    def clear(self):
        return self.call("CLEAR")

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            if self.process.stdin:
                self.process.stdin.close()
            if self.process.stdout:
                self.process.stdout.close()
        if self.log:
            self.log.close()
