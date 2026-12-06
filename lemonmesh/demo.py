"""Synthetic OpenAI-shaped fixture; never represented as model inference."""
import json
import time
from http.server import BaseHTTPRequestHandler
from .gateway import Server

DEMO_CONTEXT = 1024  # tokens, matching the documented Lemonade CPU setup


def demo_tokens(text):
    return max(1, len(text) // 4)  # crude chars/4 stand-in for a tokenizer


def make_demo(port, name, context=DEMO_CONTEXT, lemonade_health=False, seconds=0.15):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            health = {"status": "ok", "synthetic": True}
            if lemonade_health:  # Lemonade-shaped readiness, so the gateway learns the window up front
                health["all_models_loaded"] = [{"model_name": "demo-model", "loaded": True, "backend_alive": True,
                                                "backend_health": "ready", "device": "synthetic",
                                                "recipe_options": {"ctx_size": context}}]
            body = json.dumps(health).encode()
            self.send_response(200 if self.path == "/v1/health" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/tokenize":
                body = json.dumps({"tokens": list(range(demo_tokens(payload.get("content", ""))))}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            # Synthetic context window so the gateway's overflow handling is visible without a model.
            # Token count is a crude chars/4 estimate; the error body mirrors Lemonade 2026.50.5.
            prompt_tokens = 8 + demo_tokens("\n".join(str(m.get("content", "")) for m in payload["messages"]))
            if prompt_tokens > context:
                message = (f"request ({prompt_tokens} tokens) exceeds the available context size "
                           f"({context} tokens), try increasing it")
                body = json.dumps({"error": {"code": "context_length_exceeded", "message": message,
                                             "type": "invalid_request_error", "status_code": 400,
                                             "details": {"backend": "synthetic-demo", "response": {"error": {
                                                 "code": 400, "message": message, "n_ctx": context,
                                                 "n_prompt_tokens": prompt_tokens,
                                                 "type": "exceed_context_size_error"}}}}}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            time.sleep(seconds)  # synthetic service time; lets tests model a slow and a fast node
            text = (f"[SYNTHETIC DEMO / {name}, {context}-token window] Routed here for a "
                    f"{prompt_tokens}-token prompt. No model inference was performed.")
            base = {"id": "demo-completion", "created": int(time.time()), "model": "demo-model"}
            self.send_response(200)
            if payload.get("stream"):
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for part in [text[:len(text)//2], text[len(text)//2:]]:
                    chunk = {**base, "object": "chat.completion.chunk", "choices": [
                        {"index": 0, "delta": {"content": part}, "finish_reason": None}]}
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                    self.wfile.flush()
                    time.sleep(0.03)
                chunk = {**base, "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode())
            else:
                body = json.dumps({**base, "object": "chat.completion", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}], "usage": {"prompt_tokens": prompt_tokens,
                                                          "completion_tokens": len(text.split())}}).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
    return Server(("127.0.0.1", port), Handler)
