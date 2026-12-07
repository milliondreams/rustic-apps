"""A fake chat model for the end-to-end test: an OpenAI-compatible server on
127.0.0.1 that answers every request without a model or network.

Profiles reach it through LiteLLM's ``hosted_vllm`` provider, which needs no
API key, with ``conf.base_url`` pointing here. Each reply names the model the
request asked for, so the test can tell which profile an agent was bound to:

    E2E-REPLY model=<model> text=<the last user text>
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply_text(model: str, text: str) -> str:
    return f"E2E-REPLY model={model} text={text}"


def _last_user_text(messages: list) -> str:
    for message in reversed(messages or []):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [part.get("text", "") for part in content if isinstance(part, dict)]
            return " ".join(part for part in parts if part).strip()
    return ""


class FakeLLMServer:
    """Serves /v1/chat/completions and records every request it answers."""

    def __init__(self, port: int = 0) -> None:
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:  # keep test output quiet
                pass

            def do_GET(self) -> None:  # LiteLLM may list models
                if self.path.rstrip("/").endswith("/models"):
                    self._json(200, {"object": "list", "data": []})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    self._json(400, {"error": "invalid json"})
                    return
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    self._json(404, {"error": f"unsupported path {self.path}"})
                    return
                model = str(body.get("model", ""))
                text = _last_user_text(body.get("messages", []))
                with outer._lock:
                    outer.requests.append({"model": model, "text": text, "body": body})
                content = reply_text(model, text)
                created = int(time.time())
                if body.get("stream"):
                    self._stream(model, content, created)
                    return
                self._json(
                    200,
                    {
                        "id": f"e2e-{created}-{len(outer.requests)}",
                        "object": "chat.completion",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": content},
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    },
                )

            def _stream(self, model: str, content: str, created: int) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"delta": {"role": "assistant", "content": content}, "finish_reason": None},
                    {"delta": {}, "finish_reason": "stop"},
                ]
                for chunk in chunks:
                    event = {
                        "id": f"e2e-{created}",
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, **chunk}],
                    }
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")

            def _json(self, status: int, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def models_asked(self) -> list[str]:
        with self._lock:
            return [request["model"] for request in self.requests]

    def start(self) -> "FakeLLMServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
