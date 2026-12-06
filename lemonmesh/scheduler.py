"""Speed-aware dispatch: send each request where it is expected to finish first.

Measured motivation (artifacts/mesh-final-2026-12-06.json): with a CPU node (~1.5 s per request)
and a GPU node (~0.4 s, 2 slots), least-loaded routing handed a quarter of a burst to the CPU and
the burst took 4.3 s; the GPU alone took 2.4 s. "Which node is free?" is the wrong question;
"which node finishes this request first?" is the right one.

Rules, evaluated for the request at the head of the FIFO queue:
1. Until every candidate has been measured, fall back to least-loaded routing (exploration).
2. Expected completion = time until a slot frees + expected service time. If a free node is within
   15 % of the best, use it (ties keep the old balancing behaviour).
3. Otherwise the best node is busy. A slower free node takes the request only if it would finish it
   before the faster node could drain the whole queue (so slow nodes help with real backlogs).
4. Regret bound: once held for a faster node, a request waits at most the free node's own service
   time (counted from when it was held, not from arrival: FIFO time behind others is not regret).
"""
from dataclasses import dataclass, field
import math

import time

EWMA_WEIGHT = 0.3
CHARS_PER_TOKEN = 4      # fallback when the stream carries no usage chunk
STALE_SECONDS = 60       # re-measure a node whose estimate is older than this
DEFAULT_OUTPUT_TOKENS = 256
NEAR_TIE = 1.15


@dataclass
class Speed:
    ttft: float | None = None   # seconds to first output
    tpot: float | None = None   # seconds per output token
    samples: int = 0
    starts: list = field(default_factory=list)  # monotonic start times of running requests
    updated: float = 0.0

    def forget(self):
        self.ttft = self.tpot = None
        self.samples = 0

    def stale(self, now):
        return not self.samples or now - self.updated > STALE_SECONDS

    def observe(self, ttft, tpot):
        if tpot is None or not math.isfinite(tpot) or tpot <= 0:
            return
        blend = lambda old, new: new if old is None else (1 - EWMA_WEIGHT) * old + EWMA_WEIGHT * new
        self.tpot = blend(self.tpot, tpot)
        if ttft is not None and math.isfinite(ttft) and ttft >= 0:
            self.ttft = blend(self.ttft, ttft)
        self.samples += 1
        self.updated = time.monotonic()

    def service(self, tokens):
        if not self.samples:
            return None
        return (self.ttft or 0.0) + self.tpot * tokens

    def snapshot(self):
        return {"samples": self.samples, "ttft_ms": round(self.ttft * 1000, 1) if self.ttft is not None else None,
                "tokens_per_second": round(1 / self.tpot, 1) if self.tpot else None}


def least_loaded(nodes):
    return min(nodes, key=lambda n: (n.inflight / n.max_inflight, n.dispatched, n.name))


def free_in(node, service, now):
    if node.inflight < node.max_inflight:
        return 0.0
    if not node.speed.starts:
        return service
    return max(0.0, min(node.speed.starts) + service - now)


def choose(candidates, free, tokens, depth, waited, now, can_wait=True):
    """Return (node or None, decision). None means: keep the request queued for a faster node."""
    if not free:
        return None, "capacity"
    estimate = {n.name: n.speed.service(tokens) for n in candidates}
    unmeasured = [n for n in free if estimate[n.name] is None or n.speed.stale(now)]
    if unmeasured:  # measure (or re-measure) a node before trusting its estimate
        return least_loaded(unmeasured), "least_loaded"
    if len(candidates) < 2 or any(estimate[n.name] is None for n in candidates):
        return least_loaded(free), "least_loaded"
    finish = {n.name: free_in(n, estimate[n.name], now) + estimate[n.name] for n in candidates}
    best_finish = min(finish.values())
    near = [n for n in free if finish[n.name] <= best_finish * NEAR_TIE]
    if near:
        return least_loaded(near), "fastest"
    best = min(candidates, key=lambda n: finish[n.name])
    drain = free_in(best, estimate[best.name], now) + math.ceil(depth / best.max_inflight) * estimate[best.name]
    helpers = [n for n in free if estimate[n.name] <= drain]
    if helpers:
        return min(helpers, key=lambda n: estimate[n.name]), "slow_node_helps"
    quickest_free = min(free, key=lambda n: estimate[n.name])
    if not can_wait or waited >= estimate[quickest_free.name]:
        return quickest_free, "regret_bound"
    return None, "faster_node"
