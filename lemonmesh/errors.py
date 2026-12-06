"""Translate upstream rejections into stable, OpenAI-compatible error envelopes.

Lemonade (and llama-server behind it) already explain *why* a request failed,
for example ``context_length_exceeded`` with the loaded context window and the
prompt size. A gateway that replaces that with a generic message makes the
failure impossible to handle in client code. This module keeps the useful,
bounded facts and drops everything else (raw backend payloads are never echoed).
"""
import json
import re

MAX_ERROR_BODY = 64 * 1024
MAX_MESSAGE = 1000
CONTEXT_CODE = "context_length_exceeded"
_CONTEXT_TYPES = {"exceed_context_size_error", CONTEXT_CODE}
_CONTEXT_TEXT = re.compile(r"exceeds? (the )?(available |maximum )?context|context (length|size|window) (exceeded|is exceeded)", re.I)
# 4xx caused by the request itself: the node stayed healthy and must not be penalised.
CLIENT_REJECTIONS = {400, 404, 413, 422}


def _walk(value, depth=0):
    """Yield nested dicts breadth-first with a hard depth bound."""
    if depth > 6 or not isinstance(value, dict):
        return
    yield value
    for child in value.values():
        if isinstance(child, dict):
            yield from _walk(child, depth + 1)


def _first(error, key, kind):
    for entry in _walk(error):
        value = entry.get(key)
        if isinstance(value, kind) and not isinstance(value, bool):
            return value
    return None


def _clean(text):
    text = " ".join(str(text).split())
    return text[:MAX_MESSAGE]


def parse_upstream_error(status, raw):
    """Return a normalised description of an upstream error body (bytes or None)."""
    error = {}
    if raw:
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            data = None
        if isinstance(data, dict):
            nested = data.get("error")
            if isinstance(nested, dict):
                error = nested
            elif isinstance(nested, str):
                error = {"message": nested}
            elif isinstance(data.get("message"), str):
                error = data
    message = _first(error, "message", str)
    codes = {v for v in (_first(error, "code", str), _first(error, "type", str)) if v}
    for entry in _walk(error):
        for key in ("code", "type"):
            if isinstance(entry.get(key), str):
                codes.add(entry[key])
    context = bool(codes & _CONTEXT_TYPES) or bool(message and _CONTEXT_TEXT.search(message))
    return {
        "status": status,
        "message": _clean(message) if message else None,
        "code": CONTEXT_CODE if context else (error.get("code") if isinstance(error.get("code"), str) else None),
        "type": error.get("type") if isinstance(error.get("type"), str) else None,
        "context_window": _first(error, "n_ctx", int),
        "prompt_tokens": _first(error, "n_prompt_tokens", int),
    }


def upstream_error_envelope(status, raw, node_name):
    """Map an upstream failure to (http_status, body_dict, error_code)."""
    info = parse_upstream_error(status, raw)
    http_status = status if 400 <= status <= 599 else 502
    meta = {"upstream_status": status, "node": node_name}
    if info["code"] == CONTEXT_CODE:
        window, prompt = info["context_window"], info["prompt_tokens"]
        if window is not None:
            meta["context_window"] = window
        if prompt is not None:
            meta["prompt_tokens"] = prompt
        if window is not None and prompt is not None:
            meta["overflow_tokens"] = max(0, prompt - window)
            message = (f"Prompt is {prompt} tokens but the model on node '{node_name}' "
                       f"is loaded with a {window}-token context window.")
        else:
            message = info["message"] or "Request exceeds the model context window."
        meta["hint"] = ("Shorten or split the conversation, lower max_tokens, or load the model "
                        "with a larger ctx_size in Lemonade.")
        body = {"message": message, "type": "invalid_request_error",
                "code": CONTEXT_CODE, "param": "messages", "lemonmesh": meta}
        return 400, {"error": body}, CONTEXT_CODE
    code = info["code"] or "upstream_error"
    kind = info["type"] or ("invalid_request_error" if 400 <= status < 500 else "upstream_error")
    body = {"message": info["message"] or "Upstream rejected request",
            "type": kind, "code": code, "param": None, "lemonmesh": meta}
    return http_status, {"error": body}, code


def is_client_rejection(status, code):
    return code == CONTEXT_CODE or status in CLIENT_REJECTIONS


def preflight_envelope(model, budget, nodes):
    """Same shape as an upstream overflow, but produced before any node was touched."""
    prompt = budget["prompt_tokens_min"]
    windows = [(n.name, n.context_windows.get(model)) for n in nodes]
    known = [w for _, w in windows if w]
    largest = max(known) if known else None
    message = (f"Prompt is at least {prompt} tokens; the largest context window for {model} "
               f"across {len(nodes)} node(s) is {largest} tokens.")
    meta = {"preflight": True, "prompt_tokens": prompt, "context_window": largest,
            "overflow_tokens": max(0, prompt - largest) if largest else None,
            "nodes": [{"node": name, "context_window": window} for name, window in windows],
            "hint": "Shorten or split the input, or load the model with a larger ctx_size on one node."}
    return {"error": {"message": message, "type": "invalid_request_error", "code": CONTEXT_CODE,
                      "param": "messages", "lemonmesh": meta}}
