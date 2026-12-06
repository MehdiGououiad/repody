"""Deterministic OpenAI-compatible inference for the isolated Compose smoke test."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = "nuextract3-q8_0"


class InferenceFixture(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        """Leave the smoke test's fixture requests out of the container log."""

    def respond(self, body: dict[str, Any]) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_error(404)
            return
        self.respond(
            {
                "object": "list",
                "data": [{"id": MODEL, "object": "model", "created": 1, "owned_by": "fixture"}],
            }
        )

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        template = request.get("chat_template_kwargs", {}).get("template")
        content = "Invoice. Total Amount: 123.45 EUR"
        if template:
            content = json.dumps(dict.fromkeys(json.loads(template), 123.45))
        self.respond(
            {
                "id": "fixture",
                "object": "chat.completion",
                "created": 1,
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
            }
        )


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8081), InferenceFixture) as server:  # noqa: S104
        server.serve_forever()
