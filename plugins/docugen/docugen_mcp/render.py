"""docugen_mcp.render -- what DocuGen's answers become when they are shown to the model.

Reasoning:
- **Facts only, and only facts this module understands.** Every value is checked against the
  contract's own shape (`openapi/docugen-api-v1.yaml`: an enum, a whole number, a UUID, a
  timestamp) before it is written into a sentence, and a value that does not fit is left out and
  counted, never passed through. A field this module does not name is never read. So nothing a
  server (or, through a field such as a message, a repository) put in an answer reaches the
  model as text it could mistake for an instruction.
- **The download link is never read, and never asked for.** `render_delivery` takes a session
  body and does not look at `download` (the session answer has none; a hostile one might): the
  link is a bearer credential for its few minutes, and a model that held it could print it, put
  it in a file or fetch it. The files are fetched in the portal or with `docugen fetch`, which
  writes them to a directory the person names.
- The contract's delivery answer has counts and sizes, no file names, so none are shown.
- Everything here is a pure function of a dict: no network, no clock, no state.
"""

from __future__ import annotations

import re
from typing import Any

SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# ASCII digits only: `\d` alone would take the digits of any script.
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})", re.ASCII
)

STATUSES = frozenset(
    {
        "created",
        "fetching",
        "quoted",
        "queued",
        "running",
        "delivered",
        "delivered_partial",
        "failed",
        "stopped",
        "expired",
        "deleted",
    }
)
RESULT_STATUSES = frozenset({"delivered", "delivered_partial"})
PDF_MODES = frozenset({"none", "each", "combined", "both"})
FAILURES = frozenset(
    {
        "IngestFailed",
        "PrepareFailed",
        "BoxFailed",
        "DeliverFailed",
        "CleanupFailed",
        "DeliveryUnreadable",
        "Failed",
        "TimedOut",
        "Aborted",
        "FetchFailed",
    }
)
CHARGES = frozenset({"reserved", "used", "returned"})
STRIPE_MODES = {"test": "test (no real money is taken)", "live": "live"}

_LARGEST = 10**13  # no count, size or price in the contract comes near this


def _whole(value: object) -> int | None:
    """`value` if it is a whole, non-negative number (a bool is not one), else None."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _LARGEST:
        return None
    return value


def _choice(value: object, allowed: frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _timestamp(value: object) -> str | None:
    return value if isinstance(value, str) and _TIMESTAMP.fullmatch(value) else None


def _session_id(value: object) -> str | None:
    return value if isinstance(value, str) and SESSION_ID.fullmatch(value) else None


def money(pence: int) -> str:
    """Whole pence as pounds: 3650 -> '£36.50'."""
    return f"£{pence // 100:,}.{pence % 100:02d}"


def size(count: int) -> str:
    """A byte count in words and in bytes: 3482113 -> '3.3 MiB (3482113 bytes)'."""
    if count < 1024:
        return f"{count} bytes"
    value = float(count)
    for unit in ("KiB", "MiB", "GiB"):
        value /= 1024
        if value < 1024 or unit == "GiB":
            return f"{value:.1f} {unit} ({count} bytes)"
    raise AssertionError("unreachable")  # pragma: no cover


def render_billing(body: dict[str, Any]) -> str:
    """The organisation's credit: balance, Stripe's mode, the packs on sale, how many payments."""
    balance = _whole(body.get("credit_balance_pence"))
    mode = body.get("stripe_mode")
    packs = body.get("packs")
    payments = body.get("payments")

    lines = ["DocuGen credit: pricing is on for this organisation."]
    lines.append(
        f"- balance: {money(balance)} ({balance} pence)"
        if balance is not None
        else "- balance: not understood (DocuGen's answer did not have a usable number)"
    )
    if isinstance(mode, str) and mode in STRIPE_MODES:
        lines.append(f"- Stripe mode: {STRIPE_MODES[mode]}")
    if isinstance(payments, list):
        lines.append(f"- payments recorded: {len(payments)} (the newest fifty at most)")
    if isinstance(packs, list):
        amounts = [
            money(amount)
            for amount in (_whole(p.get("amount_pence")) for p in packs if isinstance(p, dict))
            if amount
        ]
        if amounts:
            lines.append(f"- packs on sale in the portal: {', '.join(amounts)}")
    lines.append("Credit is added only by buying a pack in the portal; an API key cannot buy it.")
    return "\n".join(lines)


def _session_facts(body: dict[str, Any]) -> list[str]:
    """The facts of one session, one per line, for those fields that are present and valid."""
    facts: list[str] = []
    created = _timestamp(body.get("created_at"))
    updated = _timestamp(body.get("updated_at"))
    if created and updated:
        facts.append(f"- created {created}, last changed {updated}")
    elif created or updated:
        facts.append(f"- {'created' if created else 'last changed'} {created or updated}")
    pdf = _choice(body.get("pdf"), PDF_MODES)
    if pdf:
        facts.append(f"- PDFs asked for: {pdf}")
    failure = _choice(body.get("failure"), FAILURES)
    if failure:
        facts.append(f"- ended without a result: {failure}")

    documents = _whole(body.get("documents"))
    pdfs = _whole(body.get("pdfs"))
    total = _whole(body.get("bytes"))
    delivered = []
    if documents is not None:
        delivered.append(f"{documents} documents")
    if pdfs is not None:
        delivered.append(f"{pdfs} PDFs")
    if delivered or total is not None:
        what = " and ".join(delivered) if delivered else "a result"
        zipped = f", a zip of {size(total)}" if total is not None else ""
        facts.append(f"- delivered: {what}{zipped}")
    complete = body.get("complete")
    if isinstance(complete, bool):
        facts.append(
            "- complete: yes" if complete else "- complete: no, the work stopped at a limit"
        )
    expires = _timestamp(body.get("result_expires_at"))
    if expires:
        facts.append(f"- the result is kept until {expires}")

    price = _whole(body.get("price_pence"))
    charge = _choice(body.get("charge"), CHARGES)
    if price is not None:
        facts.append(f"- charged {money(price)}" + (f" ({charge})" if charge else ""))
    return facts


def _heading(body: dict[str, Any]) -> str:
    sid = _session_id(body.get("session_id")) or "(id not understood)"
    status = _choice(body.get("status"), STATUSES) or "status not understood"
    return f"Session {sid}: {status}"


def render_session(body: dict[str, Any]) -> str:
    return "\n".join([_heading(body), *_session_facts(body)])


def render_session_list(body: dict[str, Any]) -> str:
    """The newest sessions, one line each (the id, the status, when, a failure word)."""
    rows = body.get("sessions")
    lines: list[str] = []
    skipped = 0
    for row in rows if isinstance(rows, list) else []:
        sid = _session_id(row.get("session_id")) if isinstance(row, dict) else None
        status = _choice(row.get("status"), STATUSES) if isinstance(row, dict) else None
        if not sid or not status:
            skipped += 1
            continue
        parts = [f"{sid}  {status}"]
        created = _timestamp(row.get("created_at"))
        if created:
            parts.append(f"created {created}")
        failure = _choice(row.get("failure"), FAILURES)
        if failure:
            parts.append(failure)
        if row.get("complete") is False:
            parts.append("partial")
        lines.append("- " + ", ".join(parts))

    if not lines and not skipped:
        return "No sessions yet."
    head = (
        "The newest session:"
        if len(lines) == 1
        else f"The {len(lines)} newest sessions, newest first:"
    )
    out = [head, *lines]
    if skipped:
        out.append(f"({skipped} entries were not understood and are left out.)")
    if isinstance(body.get("next"), str) and body["next"]:
        out.append("Older sessions exist; the portal lists them all.")
    return "\n".join(out)


def render_delivery(body: dict[str, Any], session_id: str) -> str:
    """The facts of a finished session's delivery, and where the files are fetched.

    `body["download"]` is deliberately not read: see the module's reasoning.
    """
    facts = [_heading(body), *_session_facts(body)]
    facts.append(
        "The files are not returned by this tool. Fetch them in the DocuGen portal, or with "
        f"`docugen fetch --session {session_id} --out-dir <directory>` from the docugen-client "
        "package (that needs a key with the delivery scope). DocuGen's answer gives counts and "
        "sizes, not file names."
    )
    return "\n".join(facts)
