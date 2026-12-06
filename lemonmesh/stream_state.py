"""Bounded SSE completion validation without changing forwarded bytes."""
import json


class StreamState:
    def __init__(self):
        self.buffer = b""
        self.data = []
        self.event_size = 0
        self.done = False
        self.has_output = False
        self.error_event = None  # Parsed upstream {"error": ...} event, if one arrived.
        self.output_events = 0  # SSE events carrying output (one event may hold several tokens)
        self.output_chars = 0   # chunking-independent size of the generated text
        self.usage_tokens = None  # completion_tokens from a usage chunk, when the client asked for one

    def feed(self, chunk):
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            line = line.rstrip(b"\r")
            self.event_size += len(line)
            if self.event_size > 1024 * 1024:
                raise ValueError("SSE event too large")
            if not line:
                if self.data:
                    data = b"\n".join(self.data)
                    if data == b"[DONE]":
                        self.done = True
                        return
                    parsed = json.loads(data)
                    if isinstance(parsed, dict) and "error" in parsed:
                        self.error_event = parsed["error"] or True
                        raise ValueError("Upstream SSE error event")
                    if not isinstance(parsed, dict):
                        raise ValueError("Invalid upstream SSE event")
                    usage = parsed.get("usage")
                    if isinstance(usage, dict) and isinstance(usage.get("completion_tokens"), int):
                        self.usage_tokens = usage["completion_tokens"]
                    choices = parsed.get("choices", [])
                    if not isinstance(choices, list):
                        raise ValueError("Invalid SSE choices")
                    for choice in choices:
                        if not isinstance(choice, dict):
                            raise ValueError("Invalid SSE choice")
                        delta = choice.get("delta") or {}
                        if not isinstance(delta, dict):
                            raise ValueError("Invalid SSE delta")
                        if any(delta.get(key) for key in ("content", "reasoning_content", "reasoning", "tool_calls", "function_call")):
                            self.has_output = True
                            self.output_events += 1
                            self.output_chars += sum(len(delta[k]) for k in ("content", "reasoning_content", "reasoning")
                                                     if isinstance(delta.get(k), str))
                self.data = []
                self.event_size = 0
            elif line.startswith(b"data:"):
                self.data.append(line[5:].removeprefix(b" "))
        if self.event_size + len(self.buffer) > 1024 * 1024:
            raise ValueError("SSE event too large")
