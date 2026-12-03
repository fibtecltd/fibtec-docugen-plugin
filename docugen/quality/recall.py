"""B1 (surface recall), A4 (surface precision) and B2 (module coverage): what the documents say about the SURFACE of the
source, against the items ``surface.scan_all`` extracted. Reads text; runs and imports nothing.

* B1, recall, coverage-type (exact ratio over ALL items of all kinds). An item is covered only when one STATEMENT of the
  documents (a table row, a list item or a sentence) both names it and cites a file that defines it, the citation holding
  (A1a's rule). B1 IS FILE-LEVEL: the cited lines are NOT compared with the line where the item is defined. A range anywhere
  in a defining file pays (``ids.py:1-5`` covers a class defined at ``ids.py:59``); whether the statement's own tokens are in
  the cited lines is A1b's question, not B1's. A list of names with no citation does not pay, and neither does a citation of
  a file that does not define the item. The class kind is only the Python classes that other code imports often (see
  ``surface.Items``); Java, TypeScript and Go classes are not items. How a
  statement names an item: a route, by its normalised path (with the method when the statement names one); a command, by
  its words in a code span; a configuration key, by its name (an ALL-CAPS name anywhere, any other spelling in a code
  span); a class, by its name (a CamelCase name anywhere, any other in a code span). The per-kind counts, and how many
  items were named but not covered, are in the detail. No items at all: not_applicable.
* A4, precision (Wilson lower bound, fewer than 10 claims is not_measured). The routes (``METHOD /path`` in a code span, a
  table row or a heading) and the command lines (a program of the source followed by its sub-command, in a code span or a
  shell block) the documents state exist in the extracted surface. It is what sees a route that was removed from the
  source and is still written in a document. A source with no route and no command is not_applicable: the language is not
  read, and nothing is guessed.
* B2, coverage-type (exact, weighted by lines of code). The top-level directories that hold code (tests, fixtures, vendored
  and build directories skipped by name) are covered when a document names the directory: ``dir/`` as the start of a path
  (in text, a citation or a layout in a code block) or the name alone in a code span.

Every pattern here is linear or bounded: a single character class under a bounded or simple repeat, no nested
quantifier, no lazy match to a terminator that may be absent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ..verify.common import Finding
from ..verify.md_policy import _FENCE
from .citations import OK, SourceFiles, Statement
from .fs import Budget, DocSet, normalise_rel
from .mdparse import _TABLE_ROW, ParsedDoc, blank_comments
from .model import Component
from .surface import ITEM_KINDS, Item, Items, Scan, norm_route_path

MAX_TOKENS_PER_STATEMENT = 400          # identifiers, paths and code spans read from one statement (a hostile one is cut)
MAX_PREFIX_SEGMENTS = 6

_HTTP = "GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE|WS|WEBSOCKET"
_ROUTE_CHARS = r"A-Za-z0-9_{}<>:.~%$@+*!/\-"
DOC_ROUTE = re.compile(rf"(?<![\w/.])({_HTTP})[ \t]+(/[{_ROUTE_CHARS}]{{0,200}})")
PATH_ONLY = re.compile(rf"(?<![\w/.:@~$-])(/[{_ROUTE_CHARS}]{{0,200}})")
METHOD_WORD = re.compile(rf"(?<![\w/.-])({_HTTP})(?![\w/-])")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,63}")
_WORD = re.compile(r"^[a-z][a-z0-9_-]{0,30}$")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PYTHON = re.compile(r"^(?:python[0-9.]*|py)$")
_RUNNERS = frozenset({"uv", "poetry", "pipenv", "pipx", "hatch", "pdm"})
_SHELL_LANGS = frozenset({"bash", "sh", "shell", "console", "zsh", "terminal", "shell-session", "sh-session"})
# A code span with no backtick inside it, of one or two backticks, at most 300 characters. ``md_policy._CODE_SPAN`` (which the
# rest of the scorer uses) is cubic on a run of backticks (500 of them take 0.5 s, 2,000 take 80 s), so it is not used here.
_SPAN = re.compile(r"(?<!`)(`{1,2})(?!`)([^`\n]{1,300})\1(?!`)")
_ROOT_PATH = re.compile(r"(?<![\w./@+~:%$-])(?:\./)?([A-Za-z0-9_@+~-][A-Za-z0-9_@+~.-]{0,99})/")
_ROOT_NAME = re.compile(r"^[A-Za-z0-9_@+~][A-Za-z0-9_@+~.-]{0,99}/?$")


# ── what a document says ─────────────────────────────────────────────────────────────────────────────────────
def route_claims(text: str) -> list[tuple[str, str]]:
    """(METHOD, normalised path) of every ``METHOD /path`` in ``text``. A path with ``...`` is a pattern, not a route."""
    out: list[tuple[str, str]] = []
    for m in DOC_ROUTE.finditer(text):
        raw = m.group(2).rstrip(".:,;")
        if "..." in m.group(2) or text[m.end():m.end() + 1] == "\u2026":
            continue
        path = norm_route_path(raw, caps_are_placeholders=True)
        if path is not None:
            out.append(("WS" if m.group(1) == "WEBSOCKET" else m.group(1), path))
    return out


def _spans(line: str) -> list[str]:
    out: list[str] = []
    for m in _SPAN.finditer(line):
        out.append(m.group(2).strip())
        if len(out) >= MAX_TOKENS_PER_STATEMENT:
            break
    return out


def path_variants(path: str, prefixes: set[str], unknown: bool = False) -> list[str]:
    """``path`` as written, and with each known router prefix taken off (a route that the source gives relative to a router
    mounted elsewhere is written in full in a document). When a router is mounted with a prefix that is not a literal
    (``prefix=settings.api_prefix``) every tail of the path is a candidate too, except a lone placeholder: the prefix is
    unknown, so what the documents write in front of the route cannot be told from the route."""
    out = [path]
    segs = path.strip("/").split("/")
    if prefixes:
        for k in range(1, min(len(segs), MAX_PREFIX_SEGMENTS) + 1):
            if "/" + "/".join(segs[:k]) in prefixes:
                out.append("/" + "/".join(segs[k:]))
    if unknown:
        for k in range(1, min(len(segs), MAX_PREFIX_SEGMENTS + 1)):
            tail = segs[k:]
            if tail != ["{}"]:
                out.append("/" + "/".join(tail))
    return out


def _route_exists(items: Items, method: str, path: str) -> bool:
    keys = items.route_keys
    return any(f"{method} {v}" in keys or f"ANY {v}" in keys
               for v in path_variants(path, items.route_prefixes, items.prefix_unknown))


# ── B1 ───────────────────────────────────────────────────────────────────────────────────────────────────────
class _Index:
    """The items by the spellings a statement may use for them."""

    def __init__(self, items: Items) -> None:
        self.route_by_path: dict[str, list[Item]] = {}
        self.cli_by_path: dict[str, list[Item]] = {}
        self.config_by_name: dict[str, list[Item]] = {}
        self.class_by_name: dict[str, list[Item]] = {}
        for it in items.by_kind["route"].values():
            for p in {it.path} | it.names:
                self.route_by_path.setdefault(p, []).append(it)
        for it in items.by_kind["cli"].values():
            self.cli_by_path.setdefault(it.path.replace("_", "-"), []).append(it)
        for it in items.by_kind["config"].values():
            for name in it.names:
                self.config_by_name.setdefault(name, []).append(it)
        for it in items.by_kind["class"].values():
            for name in it.names:
                self.class_by_name.setdefault(name, []).append(it)
        self.prefixes = items.route_prefixes
        self.prefix_unknown = items.prefix_unknown


def _multi_hump(name: str) -> bool:
    """``SessionRef``: a capital, a lower-case letter and a second capital. ``Session`` alone is an ordinary word."""
    return name[:1].isupper() and sum(1 for ch in name if ch.isupper()) >= 2 and any(ch.islower() for ch in name)


def _named(text: str, idx: _Index) -> list[Item]:
    """The items a statement names (before any citation is looked at)."""
    out: dict[tuple[str, str], Item] = {}

    def take(items: Iterable[Item]) -> None:
        for it in items:
            out[(it.kind, it.key)] = it

    spans = _spans(text)
    if idx.route_by_path:
        paths: list[str] = []
        for m in PATH_ONLY.finditer(text):
            p = norm_route_path(m.group(1).rstrip(".:,;"), caps_are_placeholders=True)
            if p is not None and "..." not in m.group(1):
                paths.append(p)
            if len(paths) >= MAX_TOKENS_PER_STATEMENT:
                break
        if paths:
            methods = {"WS" if w == "WEBSOCKET" else w for w in METHOD_WORD.findall(text)}
            for p in paths:
                for v in path_variants(p, idx.prefixes, idx.prefix_unknown):
                    for it in idx.route_by_path.get(v, ()):
                        if it.method == "ANY" or not methods or it.method in methods:
                            take([it])
    if idx.cli_by_path:
        for span in spans:
            words = [w.strip(",;:()[]\"'`|").replace("_", "-") for w in span.split()[:20]]
            for i in range(len(words)):
                for n in (1, 2, 3):
                    if i + n <= len(words):
                        take(idx.cli_by_path.get(" ".join(words[i:i + n]), ()))
    if idx.config_by_name or idx.class_by_name:
        in_code: set[str] = set()
        for span in spans:
            in_code.update(_IDENT.findall(span)[:MAX_TOKENS_PER_STATEMENT])
        anywhere = set(_IDENT.findall(text)[:MAX_TOKENS_PER_STATEMENT]) | in_code
        for tok in anywhere:
            for it in idx.config_by_name.get(tok, ()):
                if tok in in_code or tok.upper() == tok:
                    take([it])
            for it in idx.class_by_name.get(tok, ()):
                if tok in in_code or _multi_hump(tok):
                    take([it])
    return list(out.values())


def recall(items: Items, stmts: Sequence[Statement], files: SourceFiles, budget: Budget) -> Component:
    """B1. Raises BudgetExceeded."""
    counts = {k: items.count(k) for k in ITEM_KINDS}
    detail: dict[str, int | float | bool | str] = {f"items_{k}": counts[k] for k in ITEM_KINDS}
    if items.over:
        detail.update({f"over_{k}": True for k in sorted(items.over)})
        return Component.not_measured("B1", "items_over_limit", detail)
    total = sum(counts.values())
    if total == 0:
        return Component.not_applicable("B1", detail)
    idx = _Index(items)
    named: set[tuple[str, str]] = set()
    covered: set[tuple[str, str]] = set()
    for s in stmts:
        budget.check()
        cited = {rel for c in s.cites if (rel := normalise_rel(c.path)) is not None and files.check(c) == OK}
        for it in _named(s.text, idx):
            ident = (it.kind, it.key)
            named.add(ident)
            if cited & it.files:
                covered.add(ident)
    for k in ITEM_KINDS:
        got = sum(1 for kind, _ in covered if kind == k)
        detail[f"covered_{k}"] = got
        detail[f"named_uncited_{k}"] = sum(1 for kind, _ in named if kind == k) - got
    return Component.coverage("B1", len(covered), total, detail)


# ── A4 ───────────────────────────────────────────────────────────────────────────────────────────────────────
def command_lines(text: str) -> list[tuple[int, str]]:
    """(line, text) of what may be a command line: each inline code span, and each logical line of a fenced block whose
    language is a shell. A backslash at the end of a line joins it to the next."""
    out: list[tuple[int, str]] = []
    fence: str | None = None
    shell = False
    pending = ""
    pending_line = 0
    for n, raw in enumerate(blank_comments(text).split("\n"), 1):
        line = raw.rstrip("\r")
        m = _FENCE.match(line)
        if fence is None:
            if m:
                fence = m.group(1)
                info = line[m.end():].strip().split(None, 1)
                shell = bool(info) and info[0].lower().strip("{}.") in _SHELL_LANGS
                continue
            for span in _spans(line):
                out.append((n, span))
            continue
        if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip(" `~") == "":
            if pending:
                out.append((pending_line, pending))
            pending = ""
            fence = None
            continue
        if not shell:
            continue
        body = line.strip()
        if not pending:
            pending_line = n
        if body.endswith("\\"):
            pending += " " + body[:-1]
            continue
        out.append((pending_line, (pending + " " + body).strip()))
        pending = ""
    if pending:
        out.append((pending_line, pending))
    return out


def cli_index(items: Items) -> dict[str, set[str]]:
    """Each command path (``credit grant``; ``_`` written ``-``) -> the files that define a command of that path."""
    out: dict[str, set[str]] = {}
    for it in items.by_kind["cli"].values():
        out.setdefault(it.path.replace("_", "-"), set()).update(it.files)
    return out


def _command_claim(line: str, items: Items, index: dict[str, set[str]],
                   memo: dict[frozenset[str], list[str]] | None = None) -> tuple[tuple[str, ...], str] | str | None:
    """What a command line claims: ``((files of the program), "word word")``; ``"ambiguous"`` when the program is known but a
    flag comes before the sub-command, so the sub-command cannot be told from a flag's value; None when it is not a claim the
    surface can be asked about (another program, a program with no sub-commands, a placeholder)."""
    toks = line.strip().lstrip("$>").split()[:40]
    while toks and (_ENV_ASSIGN.match(toks[0]) or toks[0] in ("sudo", "time", "exec", "nohup")):
        toks = toks[1:]
    if len(toks) >= 2 and toks[0] in _RUNNERS and toks[1] == "run":
        toks = toks[2:]
    if toks and _PYTHON.match(toks[0]):
        toks = toks[1:]
        while toks and toks[0].startswith("-") and toks[0] != "-m":
            toks = toks[1:]
        if toks and toks[0] == "-m":
            toks = toks[1:]
    if not toks:
        return None
    prog = toks[0][2:] if toks[0].startswith("./") else toks[0]
    owners = items.cli_programs.get(prog)
    if not owners:
        return None
    key = frozenset(owners)
    commands = memo.get(key) if memo is not None else None
    if commands is None:
        commands = [p for p, files in index.items() if files & owners]
        if memo is not None:
            memo[key] = commands
    if not commands:
        return None
    words: list[str] = []
    for tok in toks[1:]:
        if tok.startswith("-"):
            return (tuple(sorted(owners)), " ".join(words)) if words else "ambiguous"
        if not _WORD.match(tok):
            break
        if words and not any(p.startswith(" ".join(words) + " ") for p in commands):
            break                                      # the earlier word is a leaf: what follows is an argument
        words.append(tok.replace("_", "-"))
    return (tuple(sorted(owners)), " ".join(words)) if words else None


def precision(items: Items, parsed: Sequence[ParsedDoc], docset: DocSet, budget: Budget) -> tuple[Component, list[Finding]]:
    """A4. Raises BudgetExceeded."""
    detail: dict[str, int | float | bool | str] = {
        "surface_routes": items.count("route"), "surface_commands": items.count("cli")}
    if "route" in items.over or "cli" in items.over:
        return Component.not_measured("A4", "items_over_limit", detail), []
    if items.count("route") == 0 and items.count("cli") == 0:
        return Component.not_applicable("A4", detail), []
    route_first: dict[tuple[str, str], tuple[str, int]] = {}
    for doc in parsed:
        budget.check()
        for n, line in doc.lines:
            regions: list[str] = _spans(line)
            if line.lstrip(" ")[:1] == "#" or _TABLE_ROW.match(line):
                regions.append(line)
            for region in regions:
                for claim in route_claims(region):
                    route_first.setdefault(claim, (doc.path, n))
    cmd_first: dict[tuple[tuple[str, ...], str], tuple[str, int]] = {}
    cli_paths = cli_index(items)
    memo: dict[frozenset[str], list[str]] = {}
    seen_lines: set[str] = set()
    ambiguous = 0
    for d in docset.docs:
        budget.check()
        if d.over_limit:
            continue
        for n, text in command_lines(d.text):
            if text in seen_lines:
                continue
            seen_lines.add(text)
            got = _command_claim(text, items, cli_paths, memo)
            if got == "ambiguous":
                ambiguous += 1
            elif isinstance(got, tuple):
                cmd_first.setdefault(got, (d.path, n))
    findings: list[Finding] = []
    routes_found = 0
    for (method, path), (doc, n) in sorted(route_first.items()):
        if _route_exists(items, method, path):
            routes_found += 1
        else:
            findings.append(Finding("route-not-in-source", "a documented route is not in the source", doc, n))
    commands_found = 0
    for (owners, words), (doc, n) in sorted(cmd_first.items()):
        if set(owners) & cli_paths.get(words, set()):
            commands_found += 1
        else:
            findings.append(Finding("command-not-in-source", "a documented command is not in the source", doc, n))
    detail.update({"routes_claimed": len(route_first), "routes_found": routes_found, "commands_claimed": len(cmd_first),
                   "commands_found": commands_found, "command_lines_ambiguous": ambiguous})
    k = routes_found + commands_found
    n_all = len(route_first) + len(cmd_first)
    return Component.precision("A4", k, n_all, detail), findings


# ── B2 ───────────────────────────────────────────────────────────────────────────────────────────────────────
def named_roots(text: str) -> set[str]:
    """The names a document gives to top-level directories: the first part of a path (``api/x.py``, ``api/``, in text, in a
    citation or in the layout of a code block) and a code span that is only a name (``api``)."""
    text = blank_comments(text)
    roots = {m.group(1) for m in _ROOT_PATH.finditer(text)}
    for m in _SPAN.finditer(text):
        inner = m.group(2).strip()
        if _ROOT_NAME.match(inner):
            roots.add(inner.rstrip("/"))
    return roots


def module_coverage(scan: Scan, docset: DocSet, budget: Budget) -> Component:
    """B2. Raises BudgetExceeded."""
    if scan.modules_over_limit:
        return Component.not_measured("B2", "over_limit", {"modules": len(scan.modules)})
    if not scan.modules:
        return Component.not_applicable("B2", {"modules": 0})
    roots: set[str] = set()
    for d in docset.docs:
        budget.check()
        if not d.over_limit:
            roots |= named_roots(d.text)
    total = sum(scan.modules.values())
    covered_loc = sum(n for name, n in scan.modules.items() if name in roots)
    detail: dict[str, int | float | bool | str] = {
        "modules": len(scan.modules), "modules_covered": sum(1 for name in scan.modules if name in roots),
        "loc_total": total, "loc_covered": covered_loc, "skipped_large": scan.modules_skipped_large}
    return Component.coverage("B2", covered_loc, total, detail)


__all__ = ["command_lines", "module_coverage", "named_roots", "precision", "recall", "route_claims"]
