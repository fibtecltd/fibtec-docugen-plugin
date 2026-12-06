"""The rating form: one self-contained page from packets alone, hostile packet content kept as
text, a CSV block of the contract's seven columns, keyboard and storage handled, and a generator
that cannot be given scorer data (protocol section 7 step 5; the security rule of the brief)."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from docugen.quality.rating import form as F
from docugen.quality.rating import sampler as S
from tests.quality.test_rating_sampler import (
    World,
    index_of,
    make_session,
    read_packet,
    write_ratings,
)
from tests.quality.util import REPO

HOSTILE = (
    "</script><img src=x onerror=alert(1)> \"quoted\" 'single' `tick` <!-- &amp; \u2028 ]]> {{x}}"
)
CSV_HEADER = ["item_id", "kind", "batch", "rated_on", "rating", "label", "note"]


def build(w: World, batch: str = "b1", **kw: object) -> tuple[Path, str]:
    out, _ = w.run(batch)
    html, _ = F.build_form(str(out), **kw)  # type: ignore[arg-type]
    return out, html


class Page(HTMLParser):
    """What a browser's parser would make of the page: its elements and attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str]] = []
        self.scripts: list[tuple[dict[str, str | None], str]] = []
        self.styles: list[str] = []
        self._cur: str | None = None
        self._attrs: dict[str, str | None] = {}
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs.extend((k, v or "") for k, v in attrs)
        if tag in ("script", "style"):
            self._cur, self._attrs, self._buf = tag, dict(attrs), []

    def handle_endtag(self, tag: str) -> None:
        if tag == self._cur:
            text = "".join(self._buf)
            (
                self.scripts.append((self._attrs, text))
                if tag == "script"
                else self.styles.append(text)
            )
            self._cur = None

    def handle_data(self, data: str) -> None:
        if self._cur:
            self._buf.append(data)


def parse(html: str) -> Page:
    page = Page()
    page.feed(html)
    page.close()
    return page


def data_of(html: str) -> dict:
    page = parse(html)
    blocks = [t for a, t in page.scripts if a.get("type") == "application/json"]
    assert len(blocks) == 1
    return json.loads(blocks[0])


# -- one page, no network ----------------------------------------------------------------------
def test_the_page_is_one_self_contained_file_with_the_items_in_it(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, html = build(w)
    page = parse(html)
    assert page.tags.count("script") == 2 and page.tags.count("style") == 1
    assert not {"link", "img", "iframe", "frame", "object", "embed", "form", "a", "base"} & set(
        page.tags
    )
    assert not [k for k, _ in page.attrs if k.startswith("on") or k in ("src", "href", "action")]
    for needle in ("http://", "https://", "@import", "url(", "//cdn", "<link"):
        assert needle not in html
    data = data_of(html)
    idx = index_of(out)
    assert set(data["statements"]) == {e["item_id"] for e in idx["statements"]}
    assert set(data["sessions"]) == set(idx["sessions"])
    for e in idx["statements"]:
        assert data["statements"][e["item_id"]] == read_packet(out, e["item_id"])
    assert data["batch"] == "b1" and data["rerate"] is False


def test_the_order_is_seeded_statements_then_sessions_and_not_written_into_the_page_csv(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    out, html = build(w, order_seed=5)
    order = data_of(html)["order"]
    kinds = [o["kind"] for o in order]
    assert kinds == ["statement"] * 24 + ["session"] * 8
    assert sorted(o["id"] for o in order if o["kind"] == "session") == sorted(
        index_of(out)["sessions"]
    )
    ids = [o["id"] for o in order if o["kind"] == "statement"]
    assert ids != sorted(ids, key=lambda i: (i.split(":")[0], int(i.split(":")[1])))
    again, _ = F.build_form(str(out), order_seed=5)
    assert again == html  # the same bytes
    other, _ = F.build_form(str(out), order_seed=6)
    assert data_of(other)["order"] != order
    default, _ = F.build_form(str(out))
    assert F.build_form(str(out))[0] == default and data_of(default)["order"] != order


def test_a_rerate_batch_uses_the_samplers_shuffled_order_unless_a_seed_is_given(
    tmp_path: Path,
) -> None:
    w = World(tmp_path, held=10, calib=4)
    base, _ = w.run("b1")
    idx = index_of(base)
    rows = [(e["item_id"], "statement", "SUPPORTED") for e in idx["statements"]]
    rows += [
        (s, "session", "coverage=4;diagrams=4;sources=4;inventions=4") for s in idx["sessions"]
    ]
    rated = write_ratings(tmp_path / "rated.csv", rows)
    out = w.out()
    S.run(w.args("rr1", out, "--rerate-of", str(rated), "--prior-index", str(base / "index.json")))
    wanted = json.loads((out / "order.json").read_text(encoding="utf-8"))["order"]
    html, counts = F.build_form(str(out), rerate=True)
    assert [o["id"] for o in data_of(html)["order"]] == wanted and data_of(html)["rerate"] is True
    assert counts == {"statements": 10, "sessions": 4, "bytes": len(html.encode("utf-8"))}
    seeded, _ = F.build_form(str(out), rerate=True, order_seed=3)
    assert [o["id"] for o in data_of(seeded)["order"]] != wanted


# -- the page cannot run or send anything it was not given -------------------------------------
def test_the_content_security_policy_allows_only_the_pages_own_script_and_style(
    tmp_path: Path,
) -> None:
    _, html = build(World(tmp_path))
    page = parse(html)
    meta = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert meta
    policy = dict(p.strip().split(" ", 1) for p in meta.group(1).split(";"))
    assert policy["default-src"] == "'none'" and policy["base-uri"] == "'none'"
    assert policy["form-action"] == "'none'" and "connect-src" not in policy

    def digest(text: str) -> str:
        return (
            "'sha256-"
            + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode()
            + "'"
        )

    code = [t for a, t in page.scripts if not a]
    assert len(code) == 1 and policy["script-src"] == digest(code[0])
    assert policy["style-src"] == digest(page.styles[0])
    assert "unsafe" not in meta.group(1)


def test_the_script_has_no_way_to_make_markup_run_code_or_reach_the_network(tmp_path: Path) -> None:
    _, html = build(World(tmp_path))
    code = [t for a, t in parse(html).scripts if not a][0]
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        'setTimeout("',
        'setInterval("',
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "sendBeacon",
        "import(",
        "importScripts",
        "createContextualFragment",
        "DOMParser",
        "srcdoc",
        "javascript:",
        'setAttribute("on',
        "location",
    ):
        assert banned not in code, banned
    assert not re.search(r"\.(src|href|action|data)\s*=", code)
    assert "textContent" in code and code.count("localStorage") == 2
    assert re.findall(r"try \{[^}]*localStorage", code)


def test_the_text_is_at_least_16px_and_the_page_has_a_light_and_a_dark_theme(
    tmp_path: Path,
) -> None:
    _, html = build(World(tmp_path))
    css = parse(html).styles[0]
    sizes = re.findall(r"font-size:\s*([\d.]+)(rem|px|em)", css) + re.findall(
        r"font:\s*[^;]*?([\d.]+)(rem|px|em)\b", css
    )
    assert sizes
    for value, unit in sizes:
        assert float(value) * (16 if unit == "rem" or unit == "em" else 1) >= 16, (value, unit)
    assert "font-size: 100%" in css or "font-size: 1rem" in css
    assert "prefers-color-scheme: dark" in css and "color-scheme: light dark" in css
    assert 'name="viewport"' in html and 'lang="en"' in html


# -- hostile packet content --------------------------------------------------------------------
def hostile_world(tmp_path: Path) -> tuple[World, Path, str]:
    w = World(tmp_path, held=1, calib=0)
    sid = w.held[0]
    docs = {
        "README.md": (
            f"# Heading {HOSTILE}\n\n"
            f"The hostile statement says {HOSTILE} in a sentence a.py:1-2 here.\n\n"
            "The second statement is uncited and has plenty of words in it.\n\n"
            "The third statement is also uncited and has plenty of words in it.\n\n"
            "The fourth statement is uncited and has plenty of words in it as well.\n"
        ),
        f"x{HOSTILE[:12]}.md".replace("/", "_")
        .replace("<", "_")
        .replace(
            ">", "_"
        ): "# T\n\nAnother document with plenty of words in its single sentence.\n",
    }
    src = {
        "a.py": f"line one {HOSTILE}\nline two {HOSTILE}\nline three\n",
        'dir/it\'s "odd" name.py': "x\n",
    }
    make_session(w.sessions, sid, docs, src)
    out, _ = w.run()
    return w, out, sid


def test_hostile_packet_text_round_trips_as_text_and_never_as_markup(tmp_path: Path) -> None:
    w, out, sid = hostile_world(tmp_path)
    html, _ = F.build_form(str(out))
    page = parse(html)
    assert page.tags.count("script") == 2 and "img" not in page.tags and "!--" not in page.tags
    assert (
        "<img" not in html and "</script><" not in html and "<!--" not in html.split("</style>")[1]
    )
    assert html.count("</script>") == 2 and html.count("<script") == 2
    assert "\u2028" not in html
    data = data_of(html)
    hostile = [p for p in data["statements"].values() if "The hostile statement" in p["text"]][0]
    assert HOSTILE in hostile["text"] and HOSTILE in hostile["section"]
    assert hostile["citations"][0]["lines"][0]["t"].endswith(HOSTILE)
    on_disk = read_packet(out, hostile["item_id"])
    assert hostile == on_disk
    assert any("odd" in f for p in data["statements"].values() for f in p.get("source_files", []))


# -- the page's script, run in a fake DOM under node -------------------------------------------
NODE = shutil.which("node")

DRIVER = r"""
const fs = require("fs"), vm = require("vm");
const [htmlPath, scenarioPath] = process.argv.slice(2);
const html = fs.readFileSync(htmlPath, "utf8");
const sc = JSON.parse(fs.readFileSync(scenarioPath, "utf8"));
const dataRe = /<script type="application\/json" id="dq-data">([\s\S]*?)<\/script>/;
const dataText = html.match(dataRe)[1];
const code = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const created = new Set();
class N {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase(); this.children = []; this._text = ""; this.attrs = {};
    this.l = {}; this.className = ""; this.value = ""; this.checked = false; this.disabled = false;
    this.type = ""; this.open = false; this.id = "";
  }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  set innerHTML(v) { throw new Error("innerHTML is not allowed"); }
  set outerHTML(v) { throw new Error("outerHTML is not allowed"); }
  appendChild(c) { this.children.push(c); return c; }
  replaceChildren(...n) { this.children = n; this._text = ""; }
  setAttribute(k, v) {
    if (/^on/i.test(k)) throw new Error("inline handler");
    this.attrs[k] = String(v);
  }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(t, f) { (this.l[t] = this.l[t] || []).push(f); }
  dispatch(t, ev) { (this.l[t] || []).forEach((f) => f(ev || { target: this })); }
  click() {
    if (this.disabled) return;
    if (this.tagName === "INPUT" && this.type === "radio") this.checked = true;
    this.dispatch("click");
    if (this.tagName === "INPUT" && this.type === "radio") this.dispatch("change");
  }
  focus() {} select() {}
}
function walk(n, fn) { fn(n); n.children.forEach((c) => walk(c, fn)); }
function find(root, pred) {
  const out = [];
  walk(root, (n) => { if (pred(n)) out.push(n); });
  return out;
}
const registry = { "dq-data": new N("script"), app: new N("main") };
registry["dq-data"]._text = dataText;
const doc = {
  title: "", l: {},
  createElement(tag) { created.add(String(tag).toLowerCase()); return new N(tag); },
  getElementById(id) { return registry[id] || null; },
  addEventListener(t, f) { (this.l[t] = this.l[t] || []).push(f); },
  dispatch(t, ev) { (this.l[t] || []).forEach((f) => f(ev)); },
  execCommand() { return false; },
};
const store = Object.assign({}, sc.preload || {});
let clipped = null;
const win = {
  scrollTo() {},
  navigator: sc.clipboard
    ? { clipboard: { writeText(t) { clipped = t; return Promise.resolve(); } } } : {},
};
if (sc.storage === "throw") {
  Object.defineProperty(win, "localStorage", { get() { throw new Error("denied"); } });
} else {
  win.localStorage = {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
  };
}
const ctx = vm.createContext({ document: doc, window: win, JSON, Date, Math, String, parseInt,
                               Object, Array, Promise });
(async () => {
  const app = registry.app;
  vm.runInContext(code, ctx);
  const views = [], texts = {};
  let guard = 0;
  const head = () => find(app, (n) => n.tagName === "H1")[0].textContent;
  const btn = (text) =>
    find(app, (n) => n.tagName === "BUTTON" && n.textContent.indexOf(text) === 0)[0];
  const press = (key) => doc.dispatch("keydown", {
    key, ctrlKey: false, metaKey: false, altKey: false, target: { tagName: "BODY", type: "" } });
  const num = (label) =>
    String(["SUPPORTED", "PARTLY", "NOT SUPPORTED", "CANNOT JUDGE"].indexOf(label) + 1);
  while (guard++ < 400) {
    const h = head();
    views.push(h);
    if (h.indexOf("Your ratings") === 0) break;
    if (sc.stop_after && views.length >= sc.stop_after) { break; }
    const id = h.replace(/^(Statement|Session) /, "");
    const a = (sc.answers || {})[id];
    if (h.indexOf("Statement") === 0) {
      texts[id] = find(app, (n) => n.className === "statement").map((n) => n.textContent);
      if (a && a.label) {
        if (sc.keyboard) press(num(a.label)); else btn(num(a.label) + " ").click();
      }
      if (a && a.note) {
        const ta = find(app, (n) => n.tagName === "TEXTAREA")[0];
        ta.value = a.note; ta.dispatch("input");
      }
    } else if (a && a.scores) {
      for (const [crit, v] of Object.entries(a.scores)) {
        find(app, (n) => n.tagName === "INPUT" && n.name === "crit-" + crit &&
                         n.value === String(v))[0].click();
      }
      if (a.note) {
        const ta = find(app, (n) => n.tagName === "TEXTAREA")[0];
        ta.value = a.note; ta.dispatch("input");
      }
    }
    if (sc.keyboard) press("n"); else (btn("Next") || btn("Finish")).click();
  }
  const out = { views, tags: [...created].sort(), title: doc.title, store };
  const csv = find(app, (n) => n.tagName === "TEXTAREA" && n.className === "csv")[0];
  if (csv) {
    out.csv = csv.value;
    out.intro = find(app, (n) => n.tagName === "P").map((n) => n.textContent);
    if (sc.clipboard) {
      btn("Copy").click(); await new Promise((r) => setTimeout(r, 0));
      out.clipped = clipped;
      out.status = find(app, (n) => n.attrs.role === "status")[0].textContent;
    }
  }
  out.statementTexts = texts;
  console.log(JSON.stringify(out));
})().catch((e) => {
  console.log(JSON.stringify({ error: String(e && e.stack || e) }));
  process.exit(1);
});
"""

ALLOWED_TAGS = {
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "p",
    "ul",
    "li",
    "details",
    "summary",
    "dl",
    "dt",
    "dd",
    "button",
    "textarea",
    "label",
    "input",
    "fieldset",
    "legend",
    "progress",
    "section",
}


def drive(tmp_path: Path, html: str, scenario: dict) -> dict:
    (tmp_path / "driver.js").write_text(DRIVER, encoding="utf-8")
    (tmp_path / "page.html").write_text(html, encoding="utf-8")
    (tmp_path / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    done = subprocess.run(
        [
            NODE,
            str(tmp_path / "driver.js"),
            str(tmp_path / "page.html"),
            str(tmp_path / "scenario.json"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    result = json.loads(
        done.stdout.strip().split("\n")[-1]
    )  # not splitlines: U+2028 is in the text
    assert "error" not in result, result.get("error")
    return result


def answers_for(data: dict) -> dict:
    """Each statement gets a label and some a note; every session scores 4, 3, 2, 3 (mean 3.00)."""
    labels = ["SUPPORTED", "PARTLY", "NOT SUPPORTED", "CANNOT JUDGE"]
    out: dict = {}
    for n, sid in enumerate(sorted(data["statements"], key=F._natural)):
        out[sid] = {
            "label": labels[n % 4],
            "note": f'note {n}, with "quotes"\nand a line' if n % 3 == 0 else "",
        }
    for sid in data["sessions"]:
        out[sid] = {
            "scores": {"coverage": 4, "diagrams": 3, "sources": 2, "inventions": 3},
            "note": "ok",
        }
    return out


def rows_of(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline="")))


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@needs_node
def test_the_page_walks_every_item_and_ends_with_a_csv_block_of_the_contracts_columns(
    tmp_path: Path,
) -> None:
    w = World(tmp_path, held=3, calib=1)
    out, html = build(w, order_seed=1)
    data = data_of(html)
    answers = answers_for(data)
    got = drive(tmp_path, html, {"storage": "throw", "answers": answers, "clipboard": True})
    assert len(got["views"]) == 12 + 4 + 1 and got["views"][-1] == "Your ratings as a CSV block"
    assert [v.split(" ")[0] for v in got["views"]] == ["Statement"] * 12 + ["Session"] * 4 + [
        "Your"
    ]
    assert set(got["tags"]) <= ALLOWED_TAGS and got["title"] == "Rating form: b1"
    rows = rows_of(got["csv"])
    assert rows[0] == CSV_HEADER and all(len(r) == 7 for r in rows)
    body = rows[1:]
    assert [r[0] for r in body] == sorted(data["statements"], key=F._natural) + sorted(
        data["sessions"]
    )
    today = body[0][3]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", today)
    mapping = {"SUPPORTED": "2", "PARTLY": "1", "NOT SUPPORTED": "0", "CANNOT JUDGE": ""}
    for r in body[:12]:
        assert r[1] == "statement" and r[2] == "b1" and r[3] == today
        assert (
            r[4] == mapping[r[5]]
            and r[5] == answers[r[0]]["label"]
            and r[6] == answers[r[0]]["note"]
        )
    for r in body[12:]:
        assert r[1] == "session" and r[4] == "3.00" and r[6] == "ok"
        assert r[5] == "coverage=4;diagrams=3;sources=2;inventions=3"
    order = [o["id"] for o in data["order"]]
    assert [r[0] for r in body] != [
        i for i in order if i in {x[0] for x in body}
    ]  # not the shown order
    assert got["clipped"] == got["csv"] and got["status"] == "Copied."
    assert "Nothing has been sent anywhere." in " ".join(got["intro"])


@needs_node
def test_a_rerate_page_writes_rerate_kinds(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=1)
    out, html = build(w, rerate=True)
    got = drive(tmp_path, html, {"storage": "throw", "answers": answers_for(data_of(html))})
    assert {r[1] for r in rows_of(got["csv"])[1:]} == {"statement_rerate", "session_rerate"}


@needs_node
def test_the_keyboard_chooses_labels_and_moves_on(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=0)
    out, html = build(w)
    answers = {s: {"label": "PARTLY"} for s in data_of(html)["statements"]}
    got = drive(tmp_path, html, {"storage": "throw", "keyboard": True, "answers": answers})
    assert got["views"][-1] == "Your ratings as a CSV block" and len(got["views"]) == 6
    # a session cannot be answered by key, so it stays out of the block; the statements are in it
    assert [r[5] for r in rows_of(got["csv"])[1:]] == ["PARTLY"] * 4


@needs_node
def test_unanswered_items_are_left_out_and_counted(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=1)
    out, html = build(w)
    data = data_of(html)
    first = sorted(data["statements"], key=F._natural)[0]
    got = drive(tmp_path, html, {"storage": "throw", "answers": {first: {"label": "SUPPORTED"}}})
    assert [r[0] for r in rows_of(got["csv"])[1:]] == [first]
    assert any("1 of 6 items answered; 5 not answered" in p for p in got["intro"])


@needs_node
def test_a_draft_is_kept_and_restored_and_the_page_works_without_storage(tmp_path: Path) -> None:
    w = World(tmp_path, held=1, calib=0)
    out, html = build(w, order_seed=2)
    data = data_of(html)
    first = [o["id"] for o in data["order"]][0]
    part = drive(
        tmp_path,
        html,
        {
            "storage": "memory",
            "stop_after": 3,
            "answers": {first: {"label": "NOT SUPPORTED", "note": "kept"}},
        },
    )
    assert len(part["views"]) == 3 and len(part["store"]) == 1
    again = drive(tmp_path, html, {"storage": "memory", "preload": part["store"], "stop_after": 1})
    assert again["views"][0] == part["views"][2]  # reopened where it was left
    done = drive(tmp_path, html, {"storage": "memory", "preload": part["store"]})
    row = rows_of(done["csv"])[1]
    assert row[0] == first and row[5] == "NOT SUPPORTED" and row[6] == "kept"
    other_order, _ = F.build_form(str(out), order_seed=3)           # made again with another seed
    kept = drive(tmp_path, other_order, {"storage": "memory", "preload": part["store"]})
    assert first in [r[0] for r in rows_of(kept["csv"])[1:]]
    broken = {k: "{not json" for k in part["store"]}
    works = drive(tmp_path, html, {"storage": "memory", "preload": broken})
    assert works["views"][0].startswith("Statement") and rows_of(works["csv"]) == [CSV_HEADER]
    tampered = {
        k: json.dumps({"pos": 99999, "answers": {first: {"label": "<img>", "note": 5}}})
        for k in part["store"]
    }
    odd = drive(tmp_path, html, {"storage": "memory", "preload": tampered})
    assert rows_of(odd["csv"]) == [CSV_HEADER]


@needs_node
def test_hostile_content_only_ever_becomes_text_nodes_in_the_page(tmp_path: Path) -> None:
    w, out, sid = hostile_world(tmp_path)
    html, _ = F.build_form(str(out), order_seed=1)
    data = data_of(html)
    answers = {i: {"label": "PARTLY", "note": HOSTILE} for i in data["statements"]}
    answers[sid] = {
        "scores": {"coverage": 1, "diagrams": 1, "sources": 1, "inventions": 1},
        "note": HOSTILE,
    }
    got = drive(tmp_path, html, {"storage": "throw", "answers": answers})
    assert set(got["tags"]) <= ALLOWED_TAGS  # no img, script, iframe, a, link ... was ever created
    shown = {i: t[0] for i, t in got["statementTexts"].items()}
    assert len(shown) == 4
    for item_id, text in shown.items():
        assert text == data["statements"][item_id]["text"]  # the very text, set as text
    assert any(HOSTILE in t for t in shown.values())
    rows = rows_of(got["csv"])
    assert len(rows) == 1 + 4 + 1 and all(len(r) == 7 for r in rows)
    assert {r[6] for r in rows[1:]} == {HOSTILE}  # notes with quotes and newlines survive the CSV


# -- reading packets only ----------------------------------------------------------------------
def test_the_generator_cannot_be_given_a_scores_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scores = tmp_path / "scores.json"
    scores.write_text(
        json.dumps({"scorer_version": "x", "sessions": {}, "statements": {}}), encoding="utf-8"
    )
    assert F.main(["--packets", str(scores), "--out", str(tmp_path / "f.html")]) == 2
    assert "not a directory" in capsys.readouterr().err
    w = World(tmp_path)
    out, _ = w.run()
    (out / "scores.json").write_text(scores.read_text(encoding="utf-8"), encoding="utf-8")
    assert F.main(["--packets", str(out), "--out", str(tmp_path / "f.html")]) == 2
    assert "not a packet" in capsys.readouterr().err and not (tmp_path / "f.html").exists()
    (out / "scores.json").unlink()
    (out / "packets" / "scores.json").write_text("{}", encoding="utf-8")
    with pytest.raises(F.FormError, match="exactly the packets"):
        F.build_form(str(out))


@pytest.mark.parametrize(
    "field,value",
    [
        ("score", 0.5),
        ("class", "SUPPORTED"),
        ("components", {"A1b": 1}),
        ("support", "SUPPORTED"),
    ],
)
def test_a_packet_with_a_field_outside_the_closed_list_is_refused(
    tmp_path: Path, field: str, value: object
) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    item = index_of(out)["statements"][0]["item_id"]
    path = out / "packets" / f"{item.replace(':', '_')}.json"
    packet = json.loads(path.read_text(encoding="utf-8"))
    packet[field] = value
    path.write_text(json.dumps(packet), encoding="utf-8")
    with pytest.raises(F.FormError, match="contract's shape"):
        F.build_form(str(out))
    packet.pop(field)
    packet["citations"] = [
        {"path": "a.py", "start": 1, "end": 1, "lines": [], "note": None, field: value}
    ]
    path.write_text(json.dumps(packet), encoding="utf-8")
    with pytest.raises(F.FormError):
        F.build_form(str(out))


def test_an_index_off_the_contract_is_refused(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    idx = index_of(out)
    idx["statements"][0]["score"] = 1
    (out / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    with pytest.raises(F.FormError, match="contract's shape"):
        F.build_form(str(out))
    idx = index_of(out)
    del idx["statements"][0]["score"]
    idx["version"] = 2
    (out / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    with pytest.raises(F.FormError):
        F.build_form(str(out))


def test_a_missing_or_extra_packet_is_refused(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    first = sorted((out / "packets").iterdir())[0]
    first.rename(tmp_path / "moved.json")
    with pytest.raises(F.FormError, match="exactly the packets"):
        F.build_form(str(out))
    (tmp_path / "moved.json").rename(first)
    (out / "sessions" / "extra.json").write_text("{}", encoding="utf-8")
    with pytest.raises(F.FormError, match="exactly the packets"):
        F.build_form(str(out))


def test_the_form_imports_nothing_of_the_scorer_or_the_sampler(tmp_path: Path) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    script = (
        "import json, os, sys, types, importlib.abc\n"
        "repo, packets = sys.argv[1:3]\n"
        "sys.path.insert(0, repo)\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name.startswith('docugen.quality.') and name.split('.')[2] != 'rating':\n"
        "            raise ImportError('blocked: ' + name)\n"
        "sys.meta_path.insert(0, Block())\n"
        "import docugen\n"
        "stub = types.ModuleType('docugen.quality')\n"
        "stub.__path__ = [os.path.join(repo, 'docugen', 'quality')]\n"
        "sys.modules['docugen.quality'] = stub\n"
        "docugen.quality = stub\n"
        "from docugen.quality.rating import form\n"
        "html, counts = form.build_form(packets)\n"
        "print(json.dumps({'counts': counts, 'loaded': sorted(m for m in sys.modules\n"
        "    if m.startswith('docugen.quality.'))}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(REPO), str(out)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])
    assert result["loaded"] == ["docugen.quality.rating", "docugen.quality.rating.form"]
    assert result["counts"]["statements"] == 24


# -- the command line and the output file ------------------------------------------------------
def test_the_cli_writes_the_file_and_prints_counts_and_a_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    target = tmp_path / "form.html"
    assert F.main(["--packets", str(out), "--order-seed", "4", "--out", str(target)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert set(printed) == {"statements", "sessions", "bytes", "html_sha256"}
    assert printed["html_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert printed["statements"] == 24 and printed["sessions"] == 8
    assert (
        F.main(["--packets", str(out), "--order-seed", "4", "--out", str(target)]) == 0
    )  # overwrites
    assert json.loads(capsys.readouterr().out)["html_sha256"] == printed["html_sha256"]


def test_the_output_is_refused_in_the_packets_the_repository_or_a_git_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = World(tmp_path)
    out, _ = w.run()
    repo2 = tmp_path / "other"
    (repo2 / ".git").mkdir(parents=True)
    link = tmp_path / "link.html"
    link.symlink_to(tmp_path / "elsewhere.html")
    for bad, word in [
        (out / "form.html", "packets"),
        (REPO / "form-test.html", "repository"),
        (repo2 / "form.html", "git working tree"),
        (tmp_path, "plain file"),
        (link, "plain file"),
        (tmp_path / "nodir" / "f.html", "does not exist"),
    ]:
        assert F.main(["--packets", str(out), "--out", str(bad)]) == 2
        assert word in capsys.readouterr().err
    assert not (REPO / "form-test.html").exists() and not (out / "form.html").exists()


def test_the_form_prints_nothing_of_a_packet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w, out, sid = hostile_world(tmp_path)
    assert F.main(["--packets", str(out), "--out", str(tmp_path / "f.html")]) == 0
    said = capsys.readouterr()
    assert "hostile statement" not in said.out + said.err and "onerror" not in said.out + said.err
