"""Smoke test: a real CLI process delivers a signed webhook to a real server.

Run from a clean checkout (no install needed):

    PYTHONPATH=src python3 scripts/smoke.py

It starts a loopback receiver, schedules a job through the CLI, fires it with
``run-now``, and asserts that the receiver saw exactly one POST carrying a
well-formed HMAC signature, an idempotency key and the expected payload.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SECRET = "smoke-secret"
PAYLOAD = {"event": "smoke"}
_received: list[dict[str, object]] = []


class _Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _received.append(
            {
                "signature": self.headers.get("X-Webhook-Signature-256"),
                "idempotency": self.headers.get("Idempotency-Key"),
                "body": json.loads(body),
            }
        )
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/hook"

    env = dict(os.environ, PYTHONPATH=str(repo / "src"), WEBHOOK_SCHEDULER_SECRET=SECRET)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "jobs.json")
            scheduled = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "webhooks_scheduler",
                    "--db",
                    db,
                    "schedule",
                    url,
                    "5m",
                    "--name",
                    "smoke",
                    "--payload",
                    json.dumps(PAYLOAD),
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            job_id = json.loads(scheduled.stdout)["id"]
            fired = subprocess.run(
                [sys.executable, "-m", "webhooks_scheduler", "--db", db, "run-now", job_id],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
    finally:
        server.shutdown()

    assert len(_received) == 1, f"expected 1 delivery, saw {len(_received)}"
    delivery = _received[0]
    assert str(delivery["signature"]).startswith("sha256="), delivery
    assert delivery["idempotency"], delivery
    assert delivery["body"] == PAYLOAD, delivery
    print("run-now:", fired.stdout.strip())
    print("delivery ok:", delivery)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
