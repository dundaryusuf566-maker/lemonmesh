"""Single-resident-model fallback for correctness experiments on low-RAM hosts."""
import hashlib

from .native_worker import NativeWorker


class SerialModelPool:
    """Calls are synchronous; never share this pool across concurrent experiments."""
    def __init__(self, runtime, executable, worker_factory=NativeWorker):
        self.runtime, self.executable = runtime, executable
        self.factory = worker_factory
        self.active = self.worker = None
        self.loads = 0

    def slot(self, model, log):
        return ModelSlot(self, model, log)

    def acquire(self, slot):
        if self.active is slot:
            return self.worker
        self.close()
        worker = self.factory(self.runtime, slot.model, self.executable, slot.log)
        try:
            if slot.tokens:
                worker.reset(slot.tokens)
        except BaseException:
            worker.close()
            raise
        self.active, self.worker = slot, worker
        self.loads += 1
        return worker

    def close(self):
        if self.worker:
            self.worker.close()
        self.active = self.worker = None


class ModelSlot:
    def __init__(self, pool, model, log):
        self.pool, self.model, self.log = pool, model, log
        self.tokens = []
        self.terminal = False
        with open(model, "rb") as stream:
            self.model_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        self.tokenizer_fingerprint = hashlib.sha256(
            (self.model_sha256 + ":tokenize:add_special=1:parse_special=1:v1").encode()).hexdigest()

    @property
    def vocab_size(self):
        return self.pool.acquire(self).vocab_size

    @property
    def engine_version(self):
        return self.pool.acquire(self).engine_version

    @property
    def ready(self):
        return self.pool.worker is None or self.pool.worker.ready

    def tokenize(self, prompt):
        return self.pool.acquire(self).tokenize(prompt)

    def reset(self, tokens):
        # Avoid restoring an obsolete prefix immediately before replacing it.
        self.tokens = []
        result = self.pool.acquire(self).reset(tokens)
        self.tokens = list(tokens)
        self.terminal = False
        return result

    def generate(self, count):
        if self.terminal:
            return []
        worker = self.pool.acquire(self)
        result = worker.generate(count)
        self.tokens.extend(result)
        self.terminal = worker.state()["terminal"]
        return result

    def synchronize(self, tokens):
        # Evicted workers have no KV to reuse. Restore the desired prefix directly,
        # rather than first restoring the obsolete speculative suffix.
        if self.pool.active is not self:
            return self.reset(tokens)
        result = self.pool.worker.synchronize(tokens)
        self.tokens = list(tokens)
        self.terminal = result["terminal"]
        return result

    def verify(self, tokens, budget):
        if self.terminal:
            raise ValueError("Terminal serial model slot needs reset")
        result = self.pool.acquire(self).verify(tokens, budget)
        self.tokens.extend(result["emitted"])
        self.terminal = result["terminal"]
        return result

    def clear(self):
        self.tokens = []
        self.terminal = False
        if self.pool.active is self:
            return self.pool.worker.clear()

    def close(self):
        if self.pool.active is self:
            self.pool.close()
        self.tokens = []
