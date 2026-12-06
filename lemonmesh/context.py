"""Pre-flight context budgeting: route long prompts to a node whose window fits them.

Cost model: a token is at least one byte, so the UTF-8 size of the message text (plus a margin
for the chat template) is an upper bound on prompt tokens. Only when that bound exceeds the
smallest known window do we ask Lemonade's tokenizer (POST /v1/tokenize) for the real count.

Exclusion is conservative: a node is skipped only when the message text *alone* is longer than
its window. The template, tools and images only add tokens, so this never rejects a prompt that
would have fit. Nodes with an unknown window are never excluded.
"""
import json
from urllib.request import Request

TEMPLATE_TOKENS_PER_MESSAGE = 8
TEMPLATE_TOKENS_FIXED = 16


def message_text(messages):
    parts = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):  # OpenAI content parts; only text is counted (a lower bound)
            parts.extend(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return "\n".join(parts)


def upper_bound(messages, text):
    return len(text.encode("utf-8")) + TEMPLATE_TOKENS_PER_MESSAGE * len(messages) + TEMPLATE_TOKENS_FIXED


def tokenize(open_upstream, node, text, timeout=3):
    request = Request(node.base_url + "/tokenize", data=json.dumps({"content": text}).encode(),
                      headers={**node.headers(), "Content-Type": "application/json"})
    with open_upstream(request, timeout) as response:
        body = response.read(8 * 1024 * 1024 + 1)
    tokens = json.loads(body).get("tokens") if len(body) <= 8 * 1024 * 1024 else None
    if not isinstance(tokens, list):
        raise ValueError("Unexpected tokenize response")
    return len(tokens)


def plan(pool, open_upstream, model, payload):
    """Return a budget dict, or None when no node reports a window for this model."""
    nodes = [n for n in pool.nodes if model in n.models]
    windows = [n.context_windows[model] for n in nodes if n.context_windows.get(model)]
    if not windows:
        return None
    messages = payload["messages"]
    text = message_text(messages)
    max_tokens = payload.get("max_completion_tokens", payload.get("max_tokens"))
    max_tokens = max_tokens if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0 else 0
    bound = upper_bound(messages, text)
    budget = {"method": "byte_bound", "prompt_tokens_min": None, "prompt_tokens_max": bound,
              "max_tokens": max_tokens, "windows": sorted(set(windows))}
    if bound <= min(windows):
        return budget  # fits everywhere: no tokenizer round trip
    candidates = sorted((n for n in nodes if n.model_ready(model)), key=lambda n: n.inflight)
    for node in candidates:
        try:
            count = tokenize(open_upstream, node, text)
        except (OSError, ValueError):
            continue
        budget.update(method="tokenizer", prompt_tokens_min=count,
                      prompt_tokens_max=count + TEMPLATE_TOKENS_PER_MESSAGE * len(messages) + TEMPLATE_TOKENS_FIXED,
                      tokenized_on=node.name)
        return budget
    budget["method"] = "unavailable"  # tokenizer unreachable: let the backend decide
    return budget


def excluded(node, model, budget):
    """True only when the node certainly cannot hold the prompt."""
    window = node.context_windows.get(model)
    return bool(budget and window and budget["prompt_tokens_min"] and budget["prompt_tokens_min"] > window)


def roomy(node, model, budget):
    """True when the prompt (upper bound) plus the requested output fits the node's window."""
    window = node.context_windows.get(model)
    if not budget or not window:
        return True
    return budget["prompt_tokens_max"] + budget["max_tokens"] <= window
