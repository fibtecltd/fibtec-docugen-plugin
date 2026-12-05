"""tests/stand_in_key_api.py -- a stand-in for DocuGen's key API, for the server's tests.

A stdlib `http.server` on 127.0.0.1, in a thread. It serves the four read routes the server
uses, under the stage prefix `/v1`, with the contract's JSON shapes and error bodies
(`openapi/docugen-api-v1.yaml` in fibtec-docugen): `GET /billing`, `GET /sessions`,
`GET /sessions/{id}` and `GET /sessions/{id}/delivery`. Every other path is the gateway's own
403 "Missing Authentication Token".

Where it is not the real thing: it is a few dozen lines, not the key API. The real one has not
been called by this repository's tests, and its refusals of a key (all one 401) and its throttle
are imitated from the contract's description, not observed.

It records every request (method, path, whether the bearer matched) so that a test can say what
the server did and did not ask for, and it can be told to answer anything in particular
(`forced`), which is how the hostile answers are made. The key is held only here and in the test.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

STAGE = "/v1"
S3 = "/stand-in-s3/"
SIGNATURE = "X-Amz-Signature=0123456789abcdef"

DELIVERED = "3f2b8c1e-5d4a-4f6b-9a7c-1e2d3c4b5a69"
RUNNING = "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
FAILED = "0b1c2d3e-4f50-4a61-b072-8394a5b6c7d8"
PARTIAL = "7a6b5c4d-3e2f-4a1b-8c0d-9e8f7a6b5c4d"
UNKNOWN = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def default_sessions() -> dict[str, dict[str, Any]]:
    return {
        DELIVERED: {
            "session_id": DELIVERED,
            "status": "delivered",
            "created_at": "2026-11-09T16:21:07.412903Z",
            "updated_at": "2026-11-09T17:02:44.500000Z",
            "pdf": "both",
            "documents": 14,
            "pdfs": 15,
            "bytes": 3482113,
            "complete": True,
            "result_expires_at": "2026-11-16T17:02:44.500000Z",
            "price_pence": 4000,
            "charge": "used",
        },
        RUNNING: {
            "session_id": RUNNING,
            "status": "running",
            "created_at": "2026-11-09T16:21:07.412903Z",
            "updated_at": "2026-11-09T16:30:12.000100Z",
            "pdf": "both",
        },
        FAILED: {
            "session_id": FAILED,
            "status": "failed",
            "created_at": "2026-11-09T16:21:07.412903Z",
            "updated_at": "2026-11-09T16:40:00.000000Z",
            "pdf": "none",
            "failure": "BoxFailed",
        },
        PARTIAL: {
            "session_id": PARTIAL,
            "status": "delivered_partial",
            "created_at": "2026-11-08T10:00:00.000000Z",
            "updated_at": "2026-11-08T10:50:00.000000Z",
            "pdf": "each",
            "documents": 6,
            "pdfs": 6,
            "bytes": 900,
            "complete": False,
            "result_expires_at": "2026-11-15T10:50:00.000000Z",
        },
    }


def default_billing() -> dict[str, Any]:
    return {
        "credit_balance_pence": 3650,
        "stripe_mode": "test",
        "payments": [
            {
                "id": "cs_test_a1B2c3",
                "credited_at": "2026-11-16T12:04:11.215309Z",
                "credited_pence": 5000,
                "paid_pence": 6000,
                "pack": "pack-50",
            },
            {
                "id": "cs_test_z9Y8x7",
                "credited_at": "2026-11-14T09:30:02.001201Z",
                "credited_pence": 10000,
                "paid_pence": 10000,
                "pack": "pack-100",
            },
        ],
        "packs": [
            {"id": "pack-50", "amount_pence": 5000},
            {"id": "pack-100", "amount_pence": 10000},
            {"id": "pack-200", "amount_pence": 20000},
            {"id": "pack-500", "amount_pence": 50000},
        ],
    }


@dataclass
class Seen:
    method: str
    path: str  # with the query
    bearer_ok: bool


@dataclass
class StandIn:
    key: str
    scopes: frozenset[str] = frozenset({"read"})  # all that the three tools need
    pricing: bool = True
    gate: bool = False  # 403 `pilot` on every route, after the key is accepted
    forced: tuple[int, Any] | None = None  # (status, body) for every route, after the key
    sessions: dict[str, dict[str, Any]] = field(default_factory=default_sessions)
    billing: dict[str, Any] = field(default_factory=default_billing)
    seen: list[Seen] = field(default_factory=list)
    url: str = ""
    _server: ThreadingHTTPServer | None = None

    # -- running ----------------------------------------------------------------------------

    def start(self) -> StandIn:
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 -- the name http.server looks for
                stand_in._handle(self)

            def log_message(self, *args: Any) -> None:  # silence the default stderr log
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}{STAGE}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    @property
    def requests(self) -> list[str]:
        return [f"{s.method} {s.path}" for s in self.seen]

    # -- answering --------------------------------------------------------------------------

    def _send(self, handler: BaseHTTPRequestHandler, status: int, body: Any) -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def _error(self, handler: BaseHTTPRequestHandler, status: int, code: str, words: str) -> None:
        self._send(handler, status, {"error": code, "message": words})

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(handler.path)
        bearer_ok = handler.headers.get("Authorization") == f"Bearer {self.key}"
        self.seen.append(Seen("GET", handler.path, bearer_ok))
        path = parts.path

        if path.startswith(S3):  # what a download link would reach; the server never goes here
            self._send(handler, 200, b"PK\x03\x04 not really a zip")
            return
        if not path.startswith(STAGE + "/"):
            self._send(handler, 403, {"message": "Missing Authentication Token"})
            return
        route = path[len(STAGE) :]
        needed = "delivery" if route.endswith("/delivery") else "read"
        if not bearer_ok or needed not in self.scopes:
            self._error(handler, 401, "unauthorized", "Unauthorized")  # one refusal for every cause
            return
        if self.gate:
            self._error(handler, 403, "pilot", "DocuGen is in pilot: access is by invitation.")
            return
        if self.forced is not None:
            self._send(handler, *self.forced)
            return

        if route == "/billing":
            if not self.pricing:
                self._error(handler, 404, "not_found", "Not found.")
            else:
                self._send(handler, 200, self.billing)
        elif route == "/sessions":
            limit = int(parse_qs(parts.query).get("limit", ["20"])[0])
            rows = list(self.sessions.values())
            page: dict[str, Any] = {"sessions": rows[:limit]}
            if len(rows) > limit:
                page["next"] = "b3BhcXVlLWN1cnNvcg"
            self._send(handler, 200, page)
        elif route.startswith("/sessions/"):
            self._session(handler, route[len("/sessions/") :])
        else:
            self._send(handler, 403, {"message": "Missing Authentication Token"})

    def _session(self, handler: BaseHTTPRequestHandler, rest: str) -> None:
        session_id, _, tail = rest.partition("/")
        session = self.sessions.get(session_id)
        if session is None:
            self._error(handler, 404, "not_found", "Not found.")
        elif tail == "":
            self._send(handler, 200, session)
        elif tail == "delivery":
            if session["status"] not in ("delivered", "delivered_partial"):
                self._error(handler, 409, "conflict", "The session has no result to download.")
                return
            download = {"url": self.link(session_id), "expires_in": 300}
            self._send(handler, 200, {**session, "download": download})
        else:
            self._send(handler, 403, {"message": "Missing Authentication Token"})

    # -- what a test can ask ----------------------------------------------------------------

    def link(self, session_id: str = DELIVERED) -> str:
        """The download link the stand-in puts in a delivery: a bearer credential."""
        return f"{self.url.rsplit(STAGE, 1)[0]}{S3}out/{session_id}/delivered.zip?{SIGNATURE}"
