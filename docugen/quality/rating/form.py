"""The rating form of the blind rating protocol (section 7 step 5: a form returning a text block).

    python -m docugen.quality.rating.form --packets DIR [--rerate] [--order-seed N] --out FILE.html

WHY: the rater has about 160 statements and 60 sessions to rate, with the least effort and nothing
the scorer thinks in view. This reads a packets directory made by ``sampler.py`` (``index.json``,
``packets/``, ``sessions/``, and optionally ``order.json`` and ``report.json``) and writes ONE
self-contained HTML file: no network, no external script or style, one item at a time with progress
and back/next, readable in light and dark at 16px or more, usable with the keyboard (1 to 4 choose a
statement's label, n next, p back). It ends with a text block of the contract's CSV (header
``item_id,kind,batch,rated_on,rating,label,note``) and a Copy button, with Select all as the
fallback. Nothing is sent anywhere.

It reads packets only. Anything else in the directory (a scores file, say) is refused, every packet
is checked against a closed list of fields, and the module imports nothing of the scorer or the
sampler (``tests/quality/test_rating_form.py`` runs it with every ``docugen.quality`` module
blocked).

SECURITY: every packet comes from an arbitrary public repository. Packet content is embedded as JSON
data (every ``<``, ``>`` and ``&`` written as a backslash-u escape, so it can never close the data
block or open a tag) and is set into the page only with ``textContent``: the page has no
``innerHTML``, no ``eval``, no inline event handler and builds no markup from data. A
Content-Security-Policy in the page allows only its own script and style, by hash, and nothing else
(no connection, no image, no frame), so even a missed escape could neither run nor send anything.

WHERE THE PROTOCOL IS SILENT (the simplest reading was taken; change these first)
  1. Order: the statements first, shuffled by ``--order-seed`` (a seed made of the batch's name when
     not given), then the sessions, shuffled the same way. They are not mixed: a session grade is
     15 to 20 minutes in the source tree, a statement 3, and switching all day costs effort. A
     re-rating batch's ``order.json`` (made by the sampler) is used when no ``--order-seed`` is
     given. The order is not written into the CSV block.
  2. Only answered items become rows. The last screen says how many are not, and jumps to the first.
     A session counts as answered when all four items have a score. The note is optional (at most
     2,000 characters).
  3. ``rated_on`` is the browser's local date when the block is made. With ``--rerate`` the kinds
     are ``statement_rerate`` and ``session_rerate``. Rows are sorted by item id (statements,
     then sessions), not by the order shown.
  4. The label of an uncited statement is the same four; whether the statement had a citation is the
     sampler's index (``cited``), so no label says which rule was used.
  5. A draft (the answers and the item you were on) is kept in ``localStorage`` (inside try/catch)
     under the batch and a fingerprint of the set of items, so a form made again with another
     order seed finds it. The page works the same without it.

Exit status: 0 on success, 2 on a usage error or a packets directory that cannot be used. The
messages are fixed words, never a value read from a packet.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import random
import re
import sys
from collections.abc import Sequence
from typing import Any

VERSION = 1
MAX_PACKET_BYTES = 48 << 20  # all packets together
MAX_FILE_BYTES = 8 << 20  # one packet

_BATCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_ITEM_ID = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]{0,31}):([0-9]{1,6})$")
DOC_TYPES = ("readme", "architecture", "api-reference", "onboarding", "other")

ALLOWED_TOP_LEVEL = frozenset({"index.json", "order.json", "report.json", "packets", "sessions"})


class FormError(Exception):
    """A packets directory or output that cannot be used. The message is fixed words only."""


# -- the closed list of packet fields ----------------------------------------------------------
class Opt:
    """A key that may be missing."""

    def __init__(self, schema: Any) -> None:
        self.schema = schema


_STRING = str
_INT = int
_BOOL = bool
_NOTE = (str, type(None))

_LINE = {"n": _INT, "t": _STRING, "c": _BOOL}
_CITATION = {"path": _STRING, "start": _INT, "end": _INT, "lines": [_LINE], "note": _NOTE}
STATEMENT_SCHEMA = {
    "version": _INT,
    "kind": _STRING,
    "item_id": _STRING,
    "session": _STRING,
    "batch": _STRING,
    "doc": _STRING,
    "line": _INT,
    "col": _INT,
    "section": _STRING,
    "text": _STRING,
    "text_clipped": _BOOL,
    "citations": [_CITATION],
    "citations_total": _INT,
    "note": _NOTE,
    "source_files": Opt([_STRING]),
    "source_files_total": Opt(_INT),
}
_HEADING = {"level": _INT, "line": _INT, "text": _STRING}
_DOCUMENT = {
    "path": _STRING,
    "doc_type": _STRING,
    "over_limit": _BOOL,
    "headings": [_HEADING],
    "headings_total": _INT,
}
_TOP = {"name": _STRING, "kind": _STRING, "files": _INT}
SESSION_SCHEMA = {
    "version": _INT,
    "kind": _STRING,
    "item_id": _STRING,
    "session": _STRING,
    "batch": _STRING,
    "repo": _STRING,
    "docs_dir": _STRING,
    "src_dir": _STRING,
    "documents": [_DOCUMENT],
    "documents_total": _INT,
    "other_doc_files": [_STRING],
    "other_doc_files_total": _INT,
    "source_top_level": [_TOP],
    "source_top_level_total": _INT,
    "source_files_total": _INT,
}
INDEX_SCHEMA = {
    "version": _INT,
    "batch": _STRING,
    "statements": [
        {
            "item_id": _STRING,
            "session": _STRING,
            "doc": _STRING,
            "line": _INT,
            "col": _INT,
            "doc_type": _STRING,
            "cited": _BOOL,
        }
    ],
    "sessions": [_STRING],
}
ORDER_SCHEMA = {"version": _INT, "batch": _STRING, "order": [_STRING]}


def _fits(value: Any, schema: Any) -> bool:
    """Does ``value`` have exactly the shape of ``schema``: no other key, no other type?

    A bool is not an int here."""
    if isinstance(schema, dict):
        if not isinstance(value, dict):
            return False
        required = {k for k, s in schema.items() if not isinstance(s, Opt)}
        if not required <= set(value) or not set(value) <= set(schema):
            return False
        return all(
            _fits(value[k], s.schema if isinstance(s, Opt) else s)
            for k, s in schema.items()
            if k in value
        )
    if isinstance(schema, list):
        return isinstance(value, list) and all(_fits(v, schema[0]) for v in value)
    if isinstance(schema, tuple):
        return any(_fits(value, s) for s in schema)
    if schema is type(None):
        return value is None
    if schema is bool:
        return isinstance(value, bool)
    if schema is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, schema)


def _stem(item_id: str) -> str:
    """A packet's file name without ``.json``: the sampler writes the item id's colon as ``_``."""
    return item_id.replace(":", "_")


def _load_json(path: str, role: str) -> Any:
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            raise FormError(f"{role} is missing")
        with open(path, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise FormError(f"{role} cannot be read") from exc
    if len(data) > MAX_FILE_BYTES:
        raise FormError(f"{role} is too large")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FormError(f"{role} is not valid JSON") from exc


def _natural(item_id: str) -> tuple[str, int]:
    head, _, n = item_id.rpartition(":")
    return (head, int(n))


def _derived(seed: int, name: str) -> random.Random:
    digest = hashlib.sha256(f"rating-form:{seed}:{name}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _shuffle(items: list[str], rng: random.Random) -> None:
    for i in range(len(items) - 1, 0, -1):
        j = min(i, int(rng.random() * (i + 1)))
        items[i], items[j] = items[j], items[i]


# -- reading the packets directory -------------------------------------------------------------
def read_packets(packets_dir: str) -> dict[str, Any]:
    """The index, the statement packets and the session packets of a sampler's directory.

    Raises FormError for a path that is not a directory, for anything in it that is not the
    sampler's own layout, and for a packet with a field outside the closed list."""
    if os.path.islink(packets_dir) or not os.path.isdir(packets_dir):
        raise FormError("the packets path is not a directory")
    names = set(os.listdir(packets_dir))
    if not names <= ALLOWED_TOP_LEVEL:
        raise FormError("the packets directory holds something that is not a packet")
    index = _load_json(os.path.join(packets_dir, "index.json"), "the index")
    if (
        not _fits(index, INDEX_SCHEMA)
        or index["version"] != 1
        or set(index) != {"version", "batch", "statements", "sessions"}
        or not _BATCH.match(index["batch"])
    ):
        raise FormError("the index does not have the contract's shape")
    batch = index["batch"]
    stmt_ids = [e["item_id"] for e in index["statements"]]
    if len(set(stmt_ids)) != len(stmt_ids):
        raise FormError("the index lists an item twice")
    statements: dict[str, Any] = {}
    sessions: dict[str, Any] = {}
    total = 0
    for sub, ids, schema, store in (
        ("packets", stmt_ids, STATEMENT_SCHEMA, statements),
        ("sessions", list(index["sessions"]), SESSION_SCHEMA, sessions),
    ):
        folder = os.path.join(packets_dir, sub)
        present = (
            set(os.listdir(folder))
            if os.path.isdir(folder) and not os.path.islink(folder)
            else set()
        )
        if present != {f"{_stem(i)}.json" for i in ids}:
            raise FormError(f"the {sub} directory does not hold exactly the packets of the index")
        for item_id in ids:
            path = os.path.join(folder, f"{_stem(item_id)}.json")
            total += os.path.getsize(path) if os.path.isfile(path) else 0
            if total > MAX_PACKET_BYTES:
                raise FormError("the packets are too large for one page")
            packet = _load_json(path, "a packet")
            if (
                not _fits(packet, schema)
                or packet["version"] != 1
                or packet["item_id"] != item_id
                or packet["batch"] != batch
                or packet["kind"] != ("statement" if sub == "packets" else "session")
            ):
                raise FormError("a packet does not have the contract's shape")
            store[item_id] = packet
    for e in index["statements"]:
        m = _ITEM_ID.match(e["item_id"])
        if (
            not m
            or m.group(1) != e["session"]
            or statements[e["item_id"]]["session"] != e["session"]
        ):
            raise FormError("an item id does not match its session")
    if not all(_SESSION_ID.match(s) for s in index["sessions"]) or len(
        set(index["sessions"])
    ) != len(index["sessions"]):
        raise FormError("the index lists a session badly")
    if not statements and not sessions:
        raise FormError("the index has no item")
    order = None
    if "order.json" in names:
        order = _load_json(os.path.join(packets_dir, "order.json"), "the order file")
        if not _fits(order, ORDER_SCHEMA) or order["version"] != 1 or order["batch"] != batch:
            raise FormError("the order file does not have the contract's shape")
        if sorted(order["order"]) != sorted(list(statements) + list(sessions)):
            raise FormError("the order file is not an order of the items of the index")
    return {
        "batch": batch,
        "statements": statements,
        "sessions": sessions,
        "order": order["order"] if order else None,
        "total_bytes": total,
    }


def make_order(packets: dict[str, Any], order_seed: int | None) -> list[dict[str, str]]:
    """The items in the order the rater sees them: statements, then sessions."""
    stmts, sess = sorted(packets["statements"], key=_natural), sorted(packets["sessions"])
    if order_seed is None and packets["order"] is not None:
        ids = packets["order"]
        return [
            {"id": i, "kind": "statement" if i in packets["statements"] else "session"} for i in ids
        ]
    seed = order_seed
    if seed is None:
        seed = int.from_bytes(
            hashlib.sha256(f"rating-form-batch:{packets['batch']}".encode()).digest()[:8], "big"
        )
    _shuffle(stmts, _derived(seed, "statements"))
    _shuffle(sess, _derived(seed, "sessions"))
    return [{"id": i, "kind": "statement"} for i in stmts] + [
        {"id": i, "kind": "session"} for i in sess
    ]


# -- the page ----------------------------------------------------------------------------------
CSS = r"""
:root {
  color-scheme: light dark;
  --bg: #ffffff; --fg: #14161a; --muted: #454a55; --card: #f1f3f7; --line: #b9bfcb;
  --accent: #0b57d0; --on-accent: #ffffff; --hi: #fff0b3; --pre: #fafbfc;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #14161a; --fg: #eceef2; --muted: #b6bbc6; --card: #1e2128; --line: #444a57;
    --accent: #8ab4f8; --on-accent: #0b1b33; --hi: #4d3f0c; --pre: #101216;
  }
}
* { box-sizing: border-box; }
html { font-size: 100%; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 1rem/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 62rem; margin: 0 auto; padding: 1rem; }
h1 { font-size: 1.5rem; line-height: 1.3; margin: 1rem 0 .5rem; }
h2 { font-size: 1.25rem; line-height: 1.3; margin: 1.5rem 0 .5rem; }
h3 { font-size: 1.125rem; margin: 1rem 0 .5rem; }
p, ul, dl { margin: .5rem 0; }
.meta, .hint { color: var(--muted); }
progress { width: 100%; height: 1rem; }
.bar { display: flex; flex-wrap: wrap; gap: .5rem 1rem; align-items: center;
  justify-content: space-between; }
.statement { margin: .5rem 0; padding: .75rem 1rem; border-left: 6px solid var(--accent);
  background: var(--card); white-space: pre-wrap; overflow-wrap: anywhere; }
.src { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 1rem;
  background: var(--pre); border: 1px solid var(--line); border-radius: .5rem; overflow: auto;
  max-height: 26rem; margin: .25rem 0 1rem; }
.row { display: flex; gap: .75rem; padding: 0 .5rem; white-space: pre-wrap;
  overflow-wrap: anywhere; border-left: 4px solid transparent; }
.row.cited { background: var(--hi); border-left-color: var(--accent); }
.no { flex: none; min-width: 3.5rem; text-align: right; color: var(--muted); user-select: none; }
.note { padding: .5rem .75rem; border: 1px dashed var(--line); border-radius: .5rem; }
.files { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 1rem;
  background: var(--pre); border: 1px solid var(--line); border-radius: .5rem; padding: .5rem;
  max-height: 16rem; overflow: auto; margin: 0; padding-left: 2rem; overflow-wrap: anywhere; }
dl.rubric dt { font-weight: 700; margin-top: .5rem; }
dl.rubric dd { margin: 0 0 0 1rem; }
button, .choice { font: inherit; min-height: 2.75rem; padding: .5rem 1rem; color: var(--fg);
  background: var(--card); border: 2px solid var(--line); border-radius: .5rem; cursor: pointer; }
button[aria-pressed="true"] { background: var(--accent); border-color: var(--accent);
  color: var(--on-accent); font-weight: 700; }
button:disabled { opacity: .55; cursor: default; }
.choices { display: flex; flex-wrap: wrap; gap: .5rem; margin: .5rem 0; }
.nav { display: flex; flex-wrap: wrap; gap: .5rem; margin: 1.5rem 0; }
.choice { display: inline-flex; align-items: center; gap: .5rem; }
.choice input { width: 1.25rem; height: 1.25rem; margin: 0; }
fieldset { border: 1px solid var(--line); border-radius: .5rem; margin: 1rem 0;
  padding: .5rem 1rem 1rem; }
legend { font-weight: 700; padding: 0 .5rem; }
textarea { display: block; width: 100%; font: inherit; min-height: 5rem; padding: .5rem;
  color: var(--fg); background: var(--bg); border: 2px solid var(--line); border-radius: .5rem; }
textarea.csv { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 1rem;
  min-height: 16rem; }
label.field { display: block; font-weight: 700; margin: 1rem 0 .25rem; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
h1[tabindex="-1"]:focus { outline: none; }
details { margin: .5rem 0; }
summary { cursor: pointer; padding: .25rem 0; }
.doc ul { margin: .25rem 0 .5rem; padding-left: 1.5rem; }
.l2 { margin-left: 1rem; } .l3 { margin-left: 2rem; } .l4 { margin-left: 3rem; }
.l5 { margin-left: 4rem; } .l6 { margin-left: 5rem; }
"""

JS = r"""
(function () {
  "use strict";

  var LABELS = [
    { label: "SUPPORTED", rating: "2", key: "1" },
    { label: "PARTLY", rating: "1", key: "2" },
    { label: "NOT SUPPORTED", rating: "0", key: "3" },
    { label: "CANNOT JUDGE", rating: "", key: "4" }
  ];
  var RUBRIC = [
    ["SUPPORTED", "Every substantive element (name, number, behaviour) of the statement is on " +
      "the cited lines or within the 5-line margin, or on another range the same statement " +
      "cites."],
    ["PARTLY", "Something is true but not shown by the citation, or the statement is slightly " +
      "overstated."],
    ["NOT SUPPORTED", "The statement is wrong or invented."],
    ["CANNOT JUDGE", "You cannot tell."]
  ];
  var CRITERIA = [
    { id: "coverage", title: "Coverage",
      help: "List the repository's top-level modules and its public routes or commands from the " +
        "source first. How many of them are documented?" },
    { id: "diagrams", title: "Diagrams",
      help: "Those present are valid and name only things that exist, and those the repository's " +
        "shape calls for (component for several packages, sequence for a flow, ER for stored " +
        "data, deployment for infrastructure, class and state where they exist) are there." },
    { id: "sources", title: "Sources",
      help: "Each document ends with a Sources section whose files exist and are the ones the " +
        "text uses." },
    { id: "inventions", title: "Inventions", help: "Nothing is named that does not exist." }
  ];
  var ANCHORS = [
    ["4", "No defect found in what was checked."],
    ["3", "Minor defects only (a wrong detail with no consequence)."],
    ["2", "Several minor defects, or one material defect."],
    ["1", "Several material defects."],
    ["0", "Unusable."]
  ];
  var CSV_HEADER = ["item_id", "kind", "batch", "rated_on", "rating", "label", "note"];
  var NOTE_MAX = 2000;

  // ---- pure functions: the CSV block ---------------------------------------------------------
  function csvField(value) {
    var s = String(value);
    if (/[",\r\n]/.test(s) || /^\s|\s$/.test(s)) {
      return "\"" + s.replace(/"/g, "\"\"") + "\"";
    }
    return s;
  }
  function csvLine(fields) { return fields.map(csvField).join(","); }
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  function localDate(d) {
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
  }
  function naturalCmp(a, b) {
    var ia = a.lastIndexOf(":"), ib = b.lastIndexOf(":");
    var ha = ia < 0 ? a : a.slice(0, ia), hb = ib < 0 ? b : b.slice(0, ib);
    if (ha !== hb) { return ha < hb ? -1 : 1; }
    return (parseInt(a.slice(ia + 1), 10) || 0) - (parseInt(b.slice(ib + 1), 10) || 0);
  }
  function labelInfo(name) {
    for (var i = 0; i < LABELS.length; i++) { if (LABELS[i].label === name) { return LABELS[i]; } }
    return null;
  }
  function sessionDone(a) {
    return !!a && CRITERIA.every(function (c) { return typeof a.scores[c.id] === "number"; });
  }
  function isAnswered(kind, a) {
    if (!a) { return false; }
    return kind === "statement" ? !!labelInfo(a.label) : sessionDone(a);
  }
  function buildCsv(order, batch, rerate, answers, today) {
    var rows = [CSV_HEADER];
    var ids = { statement: [], session: [] };
    order.forEach(function (it) { ids[it.kind].push(it.id); });
    ids.statement.sort(naturalCmp);
    ids.session.sort();
    ids.statement.forEach(function (id) {
      var a = answers[id];
      if (!isAnswered("statement", a)) { return; }
      var info = labelInfo(a.label);
      rows.push([id, rerate ? "statement_rerate" : "statement", batch, today, info.rating,
        info.label, a.note || ""]);
    });
    ids.session.forEach(function (id) {
      var a = answers[id];
      if (!isAnswered("session", a)) { return; }
      var sum = 0;
      var parts = CRITERIA.map(function (c) {
        sum += a.scores[c.id];
        return c.id + "=" + a.scores[c.id];
      });
      rows.push([id, rerate ? "session_rerate" : "session", batch, today,
        (sum / CRITERIA.length).toFixed(2), parts.join(";"), a.note || ""]);
    });
    return rows.map(csvLine).join("\n") + "\n";
  }

  // ---- the data and the state ----------------------------------------------------------------
  var data = JSON.parse(document.getElementById("dq-data").textContent);
  var app = document.getElementById("app");
  var order = data.order;
  var answers = {};
  var pos = 0;
  var view = null;
  document.title = "Rating form: " + data.batch + (data.rerate ? " (re-rating)" : "");

  function answerFor(id, kind) {
    if (!answers[id]) {
      answers[id] = kind === "statement" ? { label: "", note: "" }
        : { scores: { coverage: null, diagrams: null, sources: null, inventions: null }, note: "" };
    }
    return answers[id];
  }
  function countAnswered() {
    var n = 0;
    order.forEach(function (it) { if (isAnswered(it.kind, answers[it.id])) { n++; } });
    return n;
  }

  var storageKey = "dq-rating-form:" + data.batch + (data.rerate ? ":r:" : ":o:") + data.fp;
  function saveDraft() {
    var cur = pos >= order.length ? "#end" : order[pos].id;
    try { window.localStorage.setItem(storageKey, JSON.stringify({ cur: cur, answers: answers })); }
    catch (e) { /* the page works without it */ }
  }
  function loadDraft() {
    try {
      var raw = window.localStorage.getItem(storageKey);
      if (!raw) { return; }
      var d = JSON.parse(raw);
      order.forEach(function (it) {
        var a = d.answers && d.answers[it.id];
        if (!a || typeof a !== "object") { return; }
        var note = typeof a.note === "string" ? a.note.slice(0, NOTE_MAX) : "";
        if (it.kind === "statement") {
          if (labelInfo(a.label)) { answers[it.id] = { label: a.label, note: note }; }
        } else {
          var scores = {}, any = false;
          CRITERIA.forEach(function (c) {
            var v = a.scores ? a.scores[c.id] : null;
            scores[c.id] = (typeof v === "number" && v >= 0 && v <= 4 && v % 1 === 0) ? v : null;
            any = any || scores[c.id] !== null;
          });
          if (any || note) { answers[it.id] = { scores: scores, note: note }; }
        }
      });
      if (d.cur === "#end") { pos = order.length; }
      order.forEach(function (it, i) { if (it.id === d.cur) { pos = i; } });
    } catch (e) { /* ignore a draft that cannot be read */ }
  }

  // ---- small DOM helpers (text is only ever set with textContent) -----------------------------
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined && text !== null) { e.textContent = text; }
    return e;
  }
  function add(parent) {
    for (var i = 1; i < arguments.length; i++) {
      if (arguments[i]) { parent.appendChild(arguments[i]); }
    }
    return parent;
  }
  function button(text, handler) {
    var b = el("button", "", text);
    b.type = "button";
    b.addEventListener("click", handler);
    return b;
  }
  function show(node) { app.replaceChildren(node); }

  function go(n) {
    pos = Math.max(0, Math.min(order.length, n));
    saveDraft();
    render();
    window.scrollTo(0, 0);
  }
  function firstUnanswered() {
    for (var i = 0; i < order.length; i++) {
      if (!isAnswered(order[i].kind, answers[order[i].id])) { return i; }
    }
    return -1;
  }

  function progressBar(title) {
    var root = el("div", "bar");
    var text = el("span", "meta", "");
    var prog = el("progress");
    prog.max = order.length;
    prog.value = Math.min(pos + 1, order.length);
    prog.setAttribute("aria-label", "Progress");
    add(root, text);
    var wrap = el("div", "");
    add(wrap, root, prog);
    var update = function () {
      text.textContent = title + " " + (pos + 1) + " of " + order.length + " \u00b7 " +
        countAnswered() + " answered";
    };
    update();
    return { node: wrap, update: update };
  }

  function navRow() {
    var row = el("div", "nav");
    var back = button("Back (p)", function () { go(pos - 1); });
    back.disabled = pos === 0;
    var last = pos === order.length - 1;
    var next = button(last ? "Finish (n)" : "Next (n)", function () { go(pos + 1); });
    var jump = button("Go to the CSV block", function () { go(order.length); });
    add(row, back, next, jump);
    return row;
  }

  // ---- a statement ------------------------------------------------------------------------------
  function sourceBlock(lines) {
    var box = el("div", "src");
    lines.forEach(function (ln) {
      var row = el("div", ln.c ? "row cited" : "row");
      add(row, el("span", "no", String(ln.n)), el("span", "tx", ln.t));
      box.appendChild(row);
    });
    return box;
  }

  function renderStatement(it) {
    var p = data.statements[it.id];
    var a = answerFor(it.id, "statement");
    var root = el("section", "item");
    var bar = progressBar("Statement");
    var h = el("h1", "", "Statement " + it.id);
    h.tabIndex = -1;
    add(root, bar.node, h);
    add(root, el("p", "meta", "Session " + p.session + " \u00b7 " + p.doc + " line " + p.line +
      (p.section ? " \u00b7 under \u201c" + p.section + "\u201d" : "") +
      " \u00b7 " + (p.citations_total > 0 ? "has a citation" : "no citation")));
    add(root, el("h2", "", "The statement"));
    add(root, el("div", "statement", p.text));
    if (p.text_clipped) {
      add(root, el("p", "note", "The statement is cut here; it is longer in the document."));
    }
    if (p.citations.length) {
      add(root, el("h2", "", "What it cites"));
      p.citations.forEach(function (c) {
        var range = c.start === c.end ? String(c.start) : c.start + "-" + c.end;
        add(root, el("h3", "", c.path + ":" + range));
        if (c.note) { add(root, el("p", "note", c.note)); }
        if (c.lines.length) { add(root, sourceBlock(c.lines)); }
      });
      if (p.citations_total > p.citations.length) {
        add(root, el("p", "note", (p.citations_total - p.citations.length) +
          " more citations are not shown; search the source tree."));
      }
    } else {
      add(root, el("h2", "", "No citation"));
      add(root, el("p", "note", p.note || ""));
      if (p.source_files && p.source_files.length) {
        var det = el("details", "");
        add(det, el("summary", "", "The source's files (" + p.source_files.length + " of " +
          p.source_files_total + ", paths only)"));
        var ul = el("ul", "files");
        p.source_files.forEach(function (f) { ul.appendChild(el("li", "", f)); });
        add(det, ul);
        add(root, det);
      }
    }
    var rub = el("details", "");
    rub.open = true;
    add(rub, el("summary", "", "The rubric"));
    var dl = el("dl", "rubric");
    RUBRIC.forEach(function (r) { add(dl, el("dt", "", r[0]), el("dd", "", r[1])); });
    add(rub, dl);
    add(root, rub);

    add(root, el("h2", "", "Your rating"));
    var choices = el("div", "choices");
    var buttons = LABELS.map(function (L) {
      var b = el("button", "", L.key + "  " + L.label);
      b.type = "button";
      b.setAttribute("aria-pressed", a.label === L.label ? "true" : "false");
      b.addEventListener("click", function () { chooseLabel(L.label); });
      choices.appendChild(b);
      return b;
    });
    add(root, choices);
    add(root, el("p", "hint", "Keys: 1 to 4 choose, n next, p back."));
    var lab = el("label", "field", "Note (optional; no secret and no personal data)");
    lab.setAttribute("for", "note");
    var note = el("textarea", "");
    note.id = "note";
    note.maxLength = NOTE_MAX;
    note.value = a.note;
    note.addEventListener("input", function () { a.note = note.value; saveDraft(); });
    add(root, lab, note, navRow());
    function chooseLabel(name) {
      a.label = a.label === name ? "" : name;
      buttons.forEach(function (b, i) {
        b.setAttribute("aria-pressed", LABELS[i].label === a.label ? "true" : "false");
      });
      bar.update();
      saveDraft();
    }
    view = { kind: "statement", choose: chooseLabel, heading: h };
    return root;
  }

  // ---- a session --------------------------------------------------------------------------------
  function renderSession(it) {
    var p = data.sessions[it.id];
    var a = answerFor(it.id, "session");
    var root = el("section", "item");
    var bar = progressBar("Session");
    var h = el("h1", "", "Session " + it.id);
    h.tabIndex = -1;
    add(root, bar.node, h);
    add(root, el("p", "meta", p.repo + " \u00b7 documents in " + p.docs_dir + " \u00b7 source in " +
      p.src_dir));
    add(root, el("p", "", "Grade each of the four items from 0 to 4, from what you checked in " +
      "the documents and the source. The session grade is the mean of the four."));

    add(root, el("h2", "", "The documents (" + p.documents_total + ")"));
    p.documents.forEach(function (d) {
      var det = el("details", "doc");
      add(det, el("summary", "", d.path + " \u00b7 " + d.doc_type +
        (d.over_limit ? " \u00b7 too large to read" : "") + " \u00b7 " + d.headings_total +
        " headings"));
      var ul = el("ul", "");
      d.headings.forEach(function (hd) {
        var li = el("li", "l" + Math.max(1, Math.min(6, hd.level)), hd.text);
        ul.appendChild(li);
      });
      add(det, ul);
      add(root, det);
    });
    if (p.documents_total > p.documents.length) {
      add(root, el("p", "note", (p.documents_total - p.documents.length) +
        " more documents are not listed."));
    }
    if (p.other_doc_files.length) {
      var others = el("details", "");
      add(others, el("summary", "", "Other files among the documents (" +
        p.other_doc_files_total + ")"));
      var oul = el("ul", "files");
      p.other_doc_files.forEach(function (f) { oul.appendChild(el("li", "", f)); });
      add(others, oul);
      add(root, others);
    }
    add(root, el("h2", "", "The source's top level (" + p.source_top_level_total + " entries, " +
      p.source_files_total + " files)"));
    var tul = el("ul", "files");
    p.source_top_level.forEach(function (t) {
      tul.appendChild(el("li", "", t.name +
        (t.kind === "dir" ? "/  (" + t.files + " files)" : "")));
    });
    add(root, tul);

    add(root, el("h2", "", "Anchors for each item"));
    var anchors = el("ul", "");
    ANCHORS.forEach(function (r) { anchors.appendChild(el("li", "", r[0] + "  " + r[1])); });
    add(root, anchors);

    CRITERIA.forEach(function (c) {
      var fs = el("fieldset", "");
      add(fs, el("legend", "", c.title));
      add(fs, el("p", "hint", c.help));
      var row = el("div", "choices");
      ANCHORS.forEach(function (r) {
        var lab = el("label", "choice", "");
        var inp = el("input", "");
        inp.type = "radio";
        inp.name = "crit-" + c.id;
        inp.value = r[0];
        inp.checked = a.scores[c.id] === parseInt(r[0], 10);
        inp.addEventListener("change", function () {
          a.scores[c.id] = parseInt(r[0], 10);
          bar.update();
          saveDraft();
        });
        add(lab, inp, el("span", "", r[0]));
        row.appendChild(lab);
      });
      add(fs, row);
      add(root, fs);
    });
    var lab = el("label", "field", "Note (optional; no secret and no personal data)");
    lab.setAttribute("for", "note");
    var note = el("textarea", "");
    note.id = "note";
    note.maxLength = NOTE_MAX;
    note.value = a.note;
    note.addEventListener("input", function () { a.note = note.value; saveDraft(); });
    add(root, lab, note, navRow());
    view = { kind: "session", heading: h };
    return root;
  }

  // ---- the end: the CSV block ---------------------------------------------------------------
  function renderResults() {
    var root = el("section", "item");
    var h = el("h1", "", "Your ratings as a CSV block");
    h.tabIndex = -1;
    add(root, h);
    var missing = order.length - countAnswered();
    add(root, el("p", "", countAnswered() + " of " + order.length + " items answered" +
      (missing ? "; " + missing + " not answered and not in the block." : ".")));
    if (missing) {
      add(root, button("Go to the first item not answered", function () {
        go(firstUnanswered());
      }));
    }
    add(root, el("p", "", "Copy the block below into a new ratings file (its first line is the " +
      "header), exactly as it is. Nothing has been sent anywhere."));
    var ta = el("textarea", "csv");
    ta.readOnly = true;
    ta.setAttribute("aria-label", "CSV block");
    ta.value = buildCsv(order, data.batch, data.rerate, answers, localDate(new Date()));
    var status = el("p", "hint", "");
    status.setAttribute("role", "status");
    var row = el("div", "nav");
    var selectAll = function () { ta.focus(); ta.select(); };
    add(row, button("Copy", function () { copyText(ta, status); }), button("Select all", selectAll),
      button("Back to the items", function () { go(order.length - 1); }));
    add(root, ta, row, status);
    view = { kind: "results", heading: h };
    return root;
  }
  function copyText(ta, status) {
    var fallback = function () {
      var ok = false;
      try { ta.focus(); ta.select(); ok = document.execCommand("copy"); } catch (e) { ok = false; }
      status.textContent = ok ? "Copied." :
        "Could not copy: the text is selected, press Ctrl+C (or Cmd+C).";
    };
    try {
      if (window.navigator && window.navigator.clipboard && window.navigator.clipboard.writeText) {
        window.navigator.clipboard.writeText(ta.value).then(function () {
          status.textContent = "Copied.";
        }, fallback);
        return;
      }
    } catch (e) { /* use the fallback */ }
    fallback();
  }

  function render() {
    var node;
    if (pos >= order.length) { node = renderResults(); }
    else if (order[pos].kind === "statement") { node = renderStatement(order[pos]); }
    else { node = renderSession(order[pos]); }
    show(node);
    if (view && view.heading && view.heading.focus) { view.heading.focus(); }
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey) { return; }
    var t = ev.target, tag = t && t.tagName ? String(t.tagName).toLowerCase() : "";
    if (tag === "textarea" || tag === "select" || (tag === "input" && t.type !== "radio")) {
      return;
    }
    if (ev.key === "n") { go(pos + 1); }
    else if (ev.key === "p") { go(pos - 1); }
    else if (view && view.kind === "statement") {
      for (var i = 0; i < LABELS.length; i++) {
        if (LABELS[i].key === ev.key) { view.choose(LABELS[i].label); }
      }
    }
  });

  loadDraft();
  render();
})();
"""

_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; \
script-src 'sha256-{js_hash}'; style-src 'sha256-{css_hash}'; base-uri 'none'; form-action 'none'">
<title>Rating form</title>
<style>{css}</style>
</head>
<body>
<main id="app"><noscript>This form needs JavaScript. It uses no network.</noscript></main>
<script type="application/json" id="dq-data">{data}</script>
<script>{js}</script>
</body>
</html>
"""


def _embed(obj: Any) -> str:
    """JSON for a script element whatever it holds: no ``<``, ``>`` or ``&`` survives."""
    text = json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _csp_hash(text: str) -> str:
    return base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


def render_html(packets: dict[str, Any], order: list[dict[str, str]], rerate: bool) -> str:
    ids = [item["id"] for item in order]
    data = {
        "version": VERSION,
        "batch": packets["batch"],
        "rerate": rerate,
        "order": order,
        "fp": hashlib.sha256("\n".join(sorted(ids)).encode("utf-8")).hexdigest()[:16],
        "statements": packets["statements"],
        "sessions": packets["sessions"],
    }
    return _HTML.format(
        css=CSS, js=JS, data=_embed(data), js_hash=_csp_hash(JS), css_hash=_csp_hash(CSS)
    )


def build_form(
    packets_dir: str, *, rerate: bool = False, order_seed: int | None = None
) -> tuple[str, dict[str, int]]:
    """The page for the packets of a directory, and counts."""
    packets = read_packets(packets_dir)
    order = make_order(packets, order_seed)
    html = render_html(packets, order, rerate)
    return html, {
        "statements": len(packets["statements"]),
        "sessions": len(packets["sessions"]),
        "bytes": len(html.encode("utf-8")),
    }


# -- the command line --------------------------------------------------------------------------
def _check_out(out: str, packets_dir: str) -> str:
    """The real path of the output file: not a link, not inside the packets, the repository or a
    git working tree (the page holds public repositories' text, for this test only)."""
    here = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.realpath(os.path.join(here, "..", "..", ".."))
    if os.path.islink(out) or os.path.isdir(out):
        raise FormError("the output must be a plain file path")
    real = os.path.realpath(out)
    pdir = os.path.realpath(packets_dir)
    for root in (pdir, repo):
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            raise FormError("the output must be outside the packets directory and the repository")
    probe = os.path.dirname(real)
    while True:
        if os.path.exists(os.path.join(probe, ".git")):
            raise FormError("the output must be outside any git working tree")
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if not os.path.isdir(os.path.dirname(real)):
        raise FormError("the output's directory does not exist")
    return real


def run(argv: Sequence[str] | None = None) -> dict[str, object]:
    ap = argparse.ArgumentParser(
        prog="python -m docugen.quality.rating.form",
        description="One self-contained HTML rating form from rating packets.",
    )
    ap.add_argument("--packets", required=True, help="a directory made by the sampler")
    ap.add_argument("--rerate", action="store_true", help="the kinds of the CSV rows are *_rerate")
    ap.add_argument("--order-seed", type=int, default=None)
    ap.add_argument("--out", required=True, help="the HTML file to write")
    args = ap.parse_args(argv)
    out = _check_out(args.out, args.packets)
    html, counts = build_form(args.packets, rerate=args.rerate, order_seed=args.order_seed)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(html)
    return {**counts, "html_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest()}


def main(argv: Sequence[str] | None = None) -> int:
    try:
        summary = run(argv)
    except FormError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
