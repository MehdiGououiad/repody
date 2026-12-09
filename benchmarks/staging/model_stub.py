# ruff: noqa: T201 - a test server: a request counter on stderr
"""A stand-in for the model server, for pipeline load tests on staging (docs/testing/end-to-end.md, section 8).

Answers OpenAI ``POST /v1/chat/completions`` after STUB_DELAY seconds (plus up to STUB_JITTER), with
a payslip whose net pay adds up, so runs pass their rules and nothing waits for a reviewer. Every other
template field is null. Markdown requests get one line of text. No GPU, no cost: the test then
measures Core, Hatchet, the workers, storage and Postgres without the model's time.

It logs no request line, header or body (the worker sends its model API key): only a count every 30 s.
Started and stopped by stub.sh.
"""

import json
import os
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DELAY = float(os.environ.get("STUB_DELAY", "2"))
JITTER = float(os.environ.get("STUB_JITTER", "1"))
PAYSLIP = {
    "employer": "Stub SARL",
    "employee_name": "Test Employee",
    "employee_id": "E-001",
    "period_start": "2026-11-01",
    "period_end": "2026-11-30",
    "gross_pay": 3000.0,
    "tax": 300.0,
    "other_deductions": 200.0,
    "net_pay": 2500.0,
    "ytd_gross": 33000.0,
    "ytd_net": 27500.0,
}
served = 0
lock = threading.Lock()


def answer(body: dict) -> str:
    kwargs = body.get("chat_template_kwargs") or {}
    if "template" not in kwargs:
        return "Bulletin de paie"
    template = json.loads(kwargs["template"])
    return json.dumps({key: PAYSLIP.get(key) for key in template})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        """Log nothing per request."""

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._send(200, {"object": "list", "data": [{"id": "stub", "object": "model"}]})

    def do_POST(self) -> None:
        global served
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        time.sleep(DELAY + random.uniform(0, JITTER))  # noqa: S311 - a test delay
        with lock:
            served += 1
        self._send(
            200,
            {
                "id": f"stub-{served}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model", "stub"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": answer(body)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            },
        )


def report() -> None:
    while True:
        time.sleep(30)
        print(f"{time.strftime('%H:%M:%S')} served {served}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    threading.Thread(target=report, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()  # noqa: S104 - inside the stack's network
