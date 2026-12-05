"""docugen_mcp.tools -- the three tools, each a read of the key API through `docugen-client`.

Reasoning:
- **Read only, by construction.** Each tool calls one read method of `docugen_client.Client`
  (`billing`, `get_session`, `list_sessions`, `get_delivery`). Nothing here calls a method that
  uploads, starts, stops or deletes, and the key the person sets may not even have the scopes for
  them. The first listing is these three tools only (design spec 4a, M2 B and M3 A).
- **Every outcome is a short sentence of fixed words, never a server's message.** A refused key,
  a missing session, a throttle, a failure on DocuGen's side and a network failure each have one
  sentence below, chosen by the exception's type. What `str(exc)` says is never read: the words
  of a server (or of a library's error) can repeat a header, an address or text an attacker
  chose, and the model would take them as its own context.
- **A delivery is read from the session, never from the delivery route.** The contract's session
  answer already carries the facts of a finished delivery (documents, PDFs, bytes, complete,
  expiry) under the `read` scope. `get_delivery` would add only a bearer download link, which
  this plugin never shows, and would need a key with the `delivery` scope, which can download the
  result. So no tool calls it: the key the person makes needs `read` only and cannot fetch a
  document (the owner's choice, S1 B, 2026-12-05; tests/test_listing.py pins the calls).
- **The gate is an expected answer, not a failure.** DocuGen is in pilot: an organisation that is
  not enabled is answered 403 `pilot` or `not_provisioned` (`DocuGenGateError`). That comes back
  as ordinary text with the request-access link, not as an error result, because it is the
  normal state of most people who install the plugin during the pilot and there is nothing for
  the model to retry or repair. So is "pricing is not on yet" for the credit tool.
- Nothing here prints or logs. The key is read from `Settings` into the client and nowhere else.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from docugen_client import (
    Client,
    DocuGenAuthError,
    DocuGenConflictError,
    DocuGenError,
    DocuGenGateError,
    DocuGenNotFoundError,
    DocuGenRateLimitError,
    DocuGenValidationError,
)

from docugen_mcp import render
from docugen_mcp.config import CONTACT, Settings

# docugen-client retries a read up to three times; this bounds each try.
REQUEST_TIMEOUT_SECONDS = 20.0
SESSIONS_SHOWN = 10

GATE = f"DocuGen is in pilot: access is by request. Ask here: {CONTACT}"
NO_PRICING = (
    "Pricing is not on for this organisation yet, so there is no credit balance to show. "
    "That is normal during the pilot."
)
NO_SESSION = (
    "DocuGen has no such session for this key's organisation. The id may be wrong, the session "
    "may belong to someone else, or its result may have expired. docugen_status lists the "
    "sessions there are."
)
NO_RESULT = (
    "That session has no result to report on: only a session that ended `delivered` or "
    "`delivered_partial` has one, and a result is kept for seven days. docugen_status shows "
    "where the session is."
)
REFUSED = (
    "DocuGen refused the API key. It may be unknown, revoked or expired, lack the scope this "
    "tool needs (read), or be over its allowance; DocuGen does not say which. Check the key "
    "in the DocuGen plugin's settings and on the portal's API keys page."
)
RATE_LIMITED = "DocuGen is limiting this key's calls (or is busy). Wait a minute and try again."
REJECTED = "DocuGen did not accept that request. Check the arguments and try again."
SERVER_SIDE = "DocuGen had a problem on its side. Try again in a minute."
NOT_UNDERSTOOD = (
    "DocuGen's answer was not what this server expects, so nothing is shown. Try again in a "
    "minute; if it persists the plugin may need updating."
)
TIMED_OUT = "DocuGen did not answer in time. Try again in a minute."
UNREACHABLE = "DocuGen could not be reached. Check the network connection and try again."
REFUSED_BY_CLIENT = "The DocuGen client library refused the plugin's settings. Check them."
UNEXPECTED = "This tool failed in a way it does not know. Nothing more can be said."


@dataclass(frozen=True)
class Reply:
    """What a tool says: text, and whether it is an error the model should treat as one."""

    text: str
    is_error: bool = False


def _run(
    settings: Settings,
    read: Callable[[Client], str | Reply],
    *,
    not_found: Reply,
) -> Reply:
    """Run one read with a client made for it, and turn any outcome into a Reply."""
    problem = settings.problem()
    if problem is not None or settings.api_key is None or settings.base_url is None:
        return Reply(problem or UNEXPECTED, is_error=True)
    try:
        with Client(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=REQUEST_TIMEOUT_SECONDS,
        ) as client:
            answer = read(client)
            return answer if isinstance(answer, Reply) else Reply(answer)
    except DocuGenGateError:
        return Reply(GATE)
    except DocuGenAuthError:
        return Reply(REFUSED, is_error=True)
    except DocuGenNotFoundError:
        return not_found
    except (DocuGenConflictError, DocuGenValidationError):
        return Reply(REJECTED, is_error=True)
    except DocuGenRateLimitError:
        return Reply(RATE_LIMITED, is_error=True)
    except DocuGenError as exc:
        server_side = isinstance(exc.response_status, int) and exc.response_status >= 500
        return Reply(SERVER_SIDE if server_side else NOT_UNDERSTOOD, is_error=True)
    except httpx.TimeoutException:
        return Reply(TIMED_OUT, is_error=True)
    except httpx.HTTPError:
        return Reply(UNREACHABLE, is_error=True)
    except ValueError:
        return Reply(REFUSED_BY_CLIENT, is_error=True)
    except Exception:  # a tool must answer whatever happened, and say nothing of it (UNEXPECTED)
        return Reply(UNEXPECTED, is_error=True)


def billing(settings: Settings) -> Reply:
    """The organisation's credit balance, and whether pricing is on (`read` scope)."""

    def read(client: Client) -> str:
        return render.render_billing(client.billing())

    return _run(settings, read, not_found=Reply(NO_PRICING))


def status(settings: Settings, session_id: str | None) -> Reply:
    """One session's status and delivery facts, or the ten newest sessions (`read` scope)."""

    def read(client: Client) -> str:
        if session_id is not None:
            return render.render_session(client.get_session(session_id))
        return render.render_session_list(client.list_sessions(limit=SESSIONS_SHOWN))

    return _run(settings, read, not_found=Reply(NO_SESSION, is_error=True))


def delivery(settings: Settings, session_id: str) -> Reply:
    """The facts of a finished session's delivery (`read` scope), read from the session itself.

    Never the delivery route and never a download link: see the module's reasoning.
    """

    def read(client: Client) -> str | Reply:
        body: dict[str, Any] = client.get_session(session_id)
        status = body.get("status")
        if isinstance(status, str) and status in render.RESULT_STATUSES:
            return render.render_delivery(body, session_id)
        if isinstance(status, str) and status in render.STATUSES:
            return Reply(NO_RESULT, is_error=True)
        return Reply(NOT_UNDERSTOOD, is_error=True)

    return _run(settings, read, not_found=Reply(NO_SESSION, is_error=True))
