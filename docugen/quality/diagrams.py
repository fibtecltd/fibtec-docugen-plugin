"""The diagrams of the delivered documents: which TYPES are present (B3) and whether their LABELS name things the
source has (A3).

A diagram is a ``.mmd``/``.mermaid``/``.puml``/``.plantuml``/``.pu`` file of the documents directory, or a fenced
``mermaid``/``plantuml``/``puml`` block of a Markdown document. Nothing is rendered and nothing is run: the scorer reads
the diagram source as text, with the size limits of ``docugen.verify.diagram_check`` (200 KiB, 5000 lines).

**Types.** Nine, as the box's skill lists them. Mermaid is classified by its first keyword (``flowchart``/``graph``,
``sequenceDiagram``, ``classDiagram``, ``stateDiagram``/``stateDiagram-v2``, ``erDiagram``); PlantUML by documented
keyword heuristics (see ``classify_plantuml``): component (``component``, ``interface``, ``[x]``, ``package``),
deployment (``node``, ``artifact``, ``deployment``; ``cloud`` or ``database`` alone), activity (``start``, ``:action;``,
``if (...)``), use case (``usecase``, ``(x)`` ovals). A diagram that fits none of them, or two of them at once, is
``unclassified``: it is counted and never guessed (a PlantUML sequence or class diagram is one).

**Labels (A3).** For each node (flowchart node, sequence participant, class, state, entity, component, actor, use
case, activity action or condition) the text the picture SHOWS is its label: the text of ``A[text]``, the alias of
``participant X as text`` or ``[text] as X``, otherwise the name itself. A handle that has a separate label is NOT a
label (``Portal`` in ``[web-portal] as Portal``): it is an arbitrary name the author chose. Identifier-shaped tokens of a
label (CamelCase, snake_case, ENV_VARS, dotted names, paths, ``--flags``, code spans: the tokenizer of A2) are looked up
in the same source index as A2 and judged by the same rule, with external names excluded and counted as in A2. A label
with no such token (``Sign in``, ``Ingest``, ``created``) is prose: excluded and counted, never a failure.

**What is NOT checked**, and stays a documented limit: edges (a swapped arrow or a wrong relation is invisible), edge
and relation labels, notes, titles, class members and entity attributes, and names that are plain words. A label that
names something real wrongly (``PortalApi`` for ``KeyApi``) passes if the name exists anywhere in the source.

A diagram that is too large, holds a NUL byte or cannot be read makes A3 and B3 ``not_measured`` (the set is not
complete, and a partial number would be wrong); an unclosed fence is ignored and counted. Lines over 1000 characters
are cut before parsing, and every pattern is bounded, so a hostile diagram costs time in proportion to its size.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..verify.common import Finding
from ..verify.diagram_check import MAX_BYTES, MAX_LINES
from ..verify.md_policy import _FENCE
from .external_names import is_external
from .fs import Budget, DocSet, read_regular
from .identifiers import FOUND, MISSING, PLACEHOLDER, SLASH_IGNORED, SourceIndex, verdict
from .model import Component
from .surface import REQUIRABLE, Surface, required_diagrams
from .tokens import MIN_TOKEN_LEN, IdentToken, extension_ok, identifier_tokens

TYPES = ("flowchart", "sequence", "class", "state", "er", "component", "deployment", "activity", "use_case")
FILE_SYNTAX = {"mmd": "mermaid", "mermaid": "mermaid", "puml": "plantuml", "plantuml": "plantuml", "pu": "plantuml"}
DIAGRAM_EXTENSIONS = frozenset(FILE_SYNTAX)
FENCE_LANGS = {"mermaid": "mermaid", "plantuml": "plantuml", "puml": "plantuml"}
MAX_LINE = 1000          # a longer line is cut before it is parsed
MAX_LABEL = 300
MAX_BLOCK_LINES = MAX_LINES


@dataclass(frozen=True)
class Node:
    handle: str          # the name edges use ("" when the node has none)
    label: str           # the text the picture shows
    aliased: bool        # the label is written apart from the handle (``X as text``): the handle is not shown
    line: int            # 1-based line inside the diagram source


@dataclass
class Diagram:
    path: str            # the diagram file, or the Markdown document that holds the block
    offset: int          # add to a Node.line to get the line in ``path`` (0 for a file, the fence's line for a block)
    syntax: str          # "mermaid" | "plantuml"
    kind: str | None     # one of TYPES, or None (unclassified)
    nodes: list[Node] = field(default_factory=list)
    long_lines: int = 0


@dataclass
class DiagramSet:
    diagrams: list[Diagram] = field(default_factory=list)
    files: int = 0               # diagram source files found
    fenced: int = 0              # fenced diagram blocks found (closed ones)
    unreadable: int = 0          # sources over a limit, with a NUL, or unreadable: the set is incomplete
    unclosed: int = 0            # fenced blocks never closed: ignored

    @property
    def total(self) -> int:
        return len(self.diagrams)

    @property
    def unclassified(self) -> int:
        return sum(1 for d in self.diagrams if d.kind is None)

    def type_counts(self) -> Counter[str]:
        return Counter(d.kind for d in self.diagrams if d.kind is not None)


# ── finding the diagrams ─────────────────────────────────────────────────────────────────────────────────────
def _blank_comments(text: str) -> str:
    """The text with each closed ``<!-- ... -->`` replaced by as many newlines (so lines keep their numbers). Linear."""
    out: list[str] = []
    i = 0
    while True:
        a = text.find("<!--", i)
        if a < 0:
            out.append(text[i:])
            break
        b = text.find("-->", a + 4)
        if b < 0:
            out.append(text[i:])        # an unclosed comment is text, as in ``mdparse``
            break
        out.append(text[i:a])
        out.append("\n" * text.count("\n", a, b + 3))
        i = b + 3
    return "".join(out)


def find_diagrams(docset: DocSet, budget: Budget) -> DiagramSet:
    """Every diagram source of the delivered documents (files and fenced blocks), parsed and classified."""
    out = DiagramSet()
    listing = docset.listing
    for rel in sorted(listing.files):
        base = rel.rsplit("/", 1)[-1]
        syntax = FILE_SYNTAX.get(base.rpartition(".")[2].lower()) if "." in base else None
        if syntax is None:
            continue
        budget.check()
        out.files += 1
        if listing.files[rel] > MAX_BYTES:
            out.unreadable += 1
            continue
        data = read_regular(listing.root, rel, MAX_BYTES)
        if data is None or len(data) > MAX_BYTES:
            out.unreadable += 1
            continue
        text = data.decode("utf-8", errors="replace")
        if "\x00" in text or text.count("\n") + 1 > MAX_LINES:
            out.unreadable += 1
            continue
        out.diagrams.append(build(rel, 0, syntax, text))
    for doc in docset.docs:
        budget.check()
        if doc.over_limit or "```" not in doc.text and "~~~" not in doc.text:
            continue
        _fenced_blocks(doc.path, doc.text, out)
    return out


def _fenced_blocks(path: str, text: str, out: DiagramSet) -> None:
    lines = _blank_comments(text).split("\n")
    fence: str | None = None
    syntax: str | None = None
    start = 0
    body: list[str] = []
    size = 0
    over = False
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip("\r")
        m = _FENCE.match(line)
        if fence is None:
            if not m:
                continue
            fence = m.group(1)
            info = line[m.end():].strip().split(None, 1)
            lang = info[0].lower().strip("{}.") if info else ""
            syntax = FENCE_LANGS.get(lang)
            start, body, size, over = n, [], 0, False
            continue
        if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip(" `~") == "":
            if syntax is not None:
                if over or any("\x00" in b for b in body):
                    out.unreadable += 1
                else:
                    out.fenced += 1
                    out.diagrams.append(build(path, start, syntax, "\n".join(body)))
            fence = None
            syntax = None
            continue
        if syntax is not None and not over:
            size += len(line) + 1
            if size > MAX_BYTES or len(body) >= MAX_BLOCK_LINES:
                over = True
                body = []
            else:
                body.append(line)
    if fence is not None and syntax is not None:
        out.unclosed += 1          # an unclosed diagram block would swallow the rest of the document: ignored, counted


# ── building and classifying ─────────────────────────────────────────────────────────────────────────────────
def build(path: str, offset: int, syntax: str, text: str) -> Diagram:
    raw = text.split("\n")
    long_lines = sum(1 for ln in raw if len(ln) > MAX_LINE)
    lines = [ln.rstrip("\r")[:MAX_LINE] for ln in raw]
    if syntax == "mermaid":
        body = _mermaid_body(lines)
        kind = classify_mermaid(body)
        nodes = _MERMAID_EXTRACT[kind](body) if kind in _MERMAID_EXTRACT else []
    else:
        body = _plantuml_body(lines)
        kind = classify_plantuml(body)
        nodes = _plantuml_nodes(body, kind) if kind is not None else []
    return Diagram(path, offset, syntax, kind, nodes, long_lines)


def _mermaid_body(lines: list[str]) -> list[tuple[int, str]]:
    """(line number, stripped text) after the front matter, with comments, directives and blank lines dropped."""
    n = len(lines)
    i = 0
    first = next((k for k, ln in enumerate(lines) if ln.strip()), None)
    if first is None:
        return []
    if lines[first].strip() == "---":
        j = first + 1
        while j < n and lines[j].strip() != "---":
            j += 1
        i = j + 1
    out: list[tuple[int, str]] = []
    in_directive = False
    for k in range(i, n):
        s = lines[k].strip()
        if in_directive:
            if "}%%" in s:
                in_directive = False
            continue
        if not s:
            continue
        if s.startswith("%%{"):
            in_directive = "}%%" not in s
            continue
        if s.startswith("%%"):
            continue
        out.append((k + 1, s))
    return out


_MERMAID_TYPES = {
    "flowchart": "flowchart", "graph": "flowchart", "sequenceDiagram": "sequence", "classDiagram": "class",
    "classDiagram-v2": "class", "stateDiagram": "state", "stateDiagram-v2": "state", "erDiagram": "er",
}


def classify_mermaid(body: list[tuple[int, str]]) -> str | None:
    if not body:
        return None
    word = re.split(r"[\s;]", body[0][1], maxsplit=1)[0]
    return _MERMAID_TYPES.get(word)


# ── PlantUML ─────────────────────────────────────────────────────────────────────────────────────────────────
_PU_BLOCK_END = {"note": "end note", "legend": "end legend", "title": "end title", "header": "end header",
                 "footer": "end footer", "caption": "end caption"}
_PU_FOREIGN_START = re.compile(r"^@start(?!uml\b)", re.I)


def _plantuml_body(lines: list[str]) -> list[tuple[int, str]] | None:
    """(line number, stripped text) of the first ``@startuml`` block (the whole text if it has no ``@start`` line).

    Comments, notes, legends, titles and preprocessor lines are dropped. ``None`` if the block is another PlantUML
    kind (``@startmindmap``, ``@startgantt``...), which is not one of the nine types.
    """
    has_tag = any(ln.lstrip().lower().startswith("@start") for ln in lines)
    started = not has_tag
    in_comment = False
    skip_until: str | None = None
    out: list[tuple[int, str]] = []
    for k, raw in enumerate(lines):
        s = raw.strip()
        if in_comment:
            in_comment = "'/" not in s
            continue
        if s.startswith("/'"):
            in_comment = "'/" not in s[2:]
            continue
        if not s or s.startswith("'"):
            continue
        low = s.lower()
        if not started:
            if _PU_FOREIGN_START.match(s):
                return None
            started = low.startswith("@startuml")
            continue
        if low.startswith("@enduml"):
            break
        if skip_until is not None:
            if low.startswith(skip_until):
                skip_until = None
            continue
        word = re.match(r"[a-z]+", low)
        if word and word.group(0) in _PU_BLOCK_END and (low.split(None, 1)[0] == word.group(0)):
            rest = low[len(word.group(0)):].strip()
            if word.group(0) == "note":
                if ":" not in rest and " as " not in rest:
                    skip_until = _PU_BLOCK_END["note"]
            elif word.group(0) == "legend" or not rest:
                skip_until = _PU_BLOCK_END[word.group(0)]
            continue
        if low.startswith("skinparam") and low.endswith("{"):
            skip_until = "}"
            continue
        if low.startswith(("!", "skinparam", "hide ", "show ", "scale ", "left to right", "top to bottom", "autonumber")):
            continue
        out.append((k + 1, s))
    return out


_PU_DEP = re.compile(r"^(?:node|artifact|deployment)\b", re.I)
_PU_DEP_WEAK = re.compile(r"^(?:cloud|database)\b", re.I)
_PU_COMP = re.compile(r"^(?:component|interface)\b", re.I)
_PU_COMP_WEAK = re.compile(r"^package\b", re.I)
_PU_BRACKET = re.compile(r"^\[(?![*\]])[^\]\[\n]{1,200}\]|(?:-|\.|=)[>|]?[ \t]*\[(?![*\]])[^\]\[\n]{1,200}\][ \t]*(?:as\b|:|$)")
_PU_ACT = re.compile(r"^(?:start|stop|end|detach|kill|fork|fork again|end fork|split|split again|end split|repeat|backward)\b|"
                     r"^(?:if|elseif|while|switch|repeat[ \t]+while|partition|swimlane)\b[ \t]*[(\w\"]|^:[^\n]*;[ \t]*$|^\(\*\)|^\|[^|\n]+\|$",
                     re.I)
_PU_UC = re.compile(r"^usecase\b", re.I)
_PU_UC_OVAL_DECL = re.compile(r"^\((?!\*\))[^()\n]{1,200}\)(?:[ \t]+as[ \t]+\w+)?[ \t]*$")
_PU_UC_OVAL_REL = re.compile(r"(?:-[-.]*>|\.\.>|--|\.\.)[ \t]*\((?!\*\))[^()\n]{1,200}\)|\((?!\*\))[^()\n]{1,200}\)[ \t]*(?:<?-[-.]*|<?\.\.)")
_PU_UC_ACTOR = re.compile(r"^:[^:;\n]{1,100}:(?:[ \t]|$)")
_PU_FOREIGN = re.compile(r"^(?:participant|autonumber|activate|deactivate|class|abstract|enum|object|state|map|json|salt|"
                         r"mindmap|wbs|gantt|ref over|return)\b|^\[\*\]", re.I)


def classify_plantuml(body: list[tuple[int, str]] | None) -> str | None:
    """Component, deployment, activity or use case from keyword evidence; None when the evidence is absent or mixed.

    Deployment markers (``node``, ``artifact``, ``deployment``) win over component markers when both are present: a
    PlantUML deployment diagram is a component diagram with nodes. ``cloud`` and ``database`` make a deployment only
    when nothing else decides, and ``package`` a component only then too (a package also groups use cases).
    """
    if not body:
        return None
    dep = comp = dep_w = comp_w = act = uc = foreign = 0
    for _n, s in body:
        if _PU_FOREIGN.match(s):
            foreign += 1
        if _PU_DEP.match(s):
            dep += 1
        elif _PU_DEP_WEAK.match(s):
            dep_w += 1
        if _PU_COMP.match(s) or _PU_BRACKET.search(s):
            comp += 1
        elif _PU_COMP_WEAK.match(s):
            comp_w += 1
        if _PU_ACT.match(s):
            act += 1
        if _PU_UC.match(s) or _PU_UC_OVAL_DECL.match(s) or _PU_UC_OVAL_REL.search(s) \
                or (_PU_UC_ACTOR.match(s) and not s.endswith(";")):
            uc += 1
    if foreign:
        return None
    strong = [name for name, count in (("activity", act), ("use_case", uc), ("dep", dep), ("comp", comp)) if count]
    if not strong:
        if comp_w and not dep_w:
            return "component"
        if dep_w and not comp_w:
            return "deployment"
        return None
    if len(strong) == 1:
        return {"activity": "activity", "use_case": "use_case", "dep": "deployment", "comp": "component"}[strong[0]]
    if set(strong) == {"dep", "comp"}:
        return "deployment"
    return None


# ── labels ───────────────────────────────────────────────────────────────────────────────────────────────────
_BREAKS = re.compile(r"\\[nlr]|<br[ \t]*/?>", re.I)
_TAGS = re.compile(r"<[^<>\n]{0,100}>")


def clean_label(text: str) -> str:
    """A label as shown: line breaks (written ``\\n`` or ``<br/>``) and stereotypes removed, white space collapsed."""
    s = _BREAKS.sub(" ", text).replace("#quot;", '"')
    s = _TAGS.sub(" ", s)
    return " ".join(s.split())[:MAX_LABEL]


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return s


def _node(handle: str, label: str | None, line: int) -> Node:
    """A node. ``label`` None means the handle itself is what the picture shows; otherwise the label is written apart
    from the handle (``[Ingest] as Ingest``, ``participant X as text``), even when the two strings are equal."""
    h = _unquote(handle)
    if label is None:
        return Node(h, clean_label(h), False, line)
    return Node(h, clean_label(_unquote(label)), True, line)


class _Nodes:
    """Nodes in order of first appearance; a node found again with a label upgrades one that had only its handle."""

    def __init__(self) -> None:
        self.items: dict[str, Node] = {}

    def add(self, handle: str, label: str | None, line: int) -> None:
        if not handle:
            return
        node = _node(handle, label, line)
        got = self.items.get(node.handle)
        if got is None or (not got.aliased and node.aliased):
            self.items[node.handle] = node

    def list(self) -> list[Node]:
        return list(self.items.values())


_ID = r"[A-Za-z_](?:[\w.-]{0,60}\w)?"          # never ends in "-", so ``A-->B`` is A, an arrow, B
_QID = rf"(?:\"[^\"\n]{{1,100}}\"|{_ID})"


# ── Mermaid extraction ───────────────────────────────────────────────────────────────────────────────────────
_FC_SKIP = re.compile(r"^(?:classDef|class|style|linkStyle|click|direction|end|accTitle|accDescr|title)\b")
_FC_SHAPE = re.compile(
    r"(?<![\w-])(" + _ID + r")[ \t]*(?:\(\(\(|\(\(|\(\[|\[\[|\[\(|\{\{|\[/|\[\\|\[|\(|\{|>)[ \t]*"
    r"(\"[^\"\n]{0,300}\"|[^\]\)\}\n\"]{0,300})[\]\)\}/\\]*")
_FC_EDGE_LABEL = re.compile(r"(?<=[-.=>ox])\|[^|\n]{0,300}\||(?:--|==)[ \t]+[^\n>]{1,300}?[ \t]+(?:-->|==>)")
_FC_ARROW = re.compile(r"<?-{2,}[>xo]?|<?={2,}[>xo]?|<?-\.+-?[>xo]?|~{3,}|&")
_FC_SUBGRAPH = re.compile(rf"^subgraph[ \t]+(?:({_ID})[ \t]*(?:\[[ \t]*(\"[^\"\n]*\"|[^\]\n]*)[ \t]*\])?|(\"[^\"\n]*\"))[ \t]*$")
_FC_BARE = re.compile(r"^[A-Za-z_][\w-]{0,60}$")


def _flowchart(body: list[tuple[int, str]]) -> list[Node]:
    nodes = _Nodes()
    bare: list[tuple[str, int]] = []
    for n, s in body[1:]:
        for stmt in s.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            sg = _FC_SUBGRAPH.match(stmt)
            if sg:
                if sg.group(3):
                    nodes.add(sg.group(3), None, n)
                elif sg.group(1):
                    nodes.add(sg.group(1), sg.group(2) if sg.group(2) else None, n)
                continue
            if _FC_SKIP.match(stmt):
                continue
            clean = _FC_EDGE_LABEL.sub(" --> ", stmt)
            for m in _FC_SHAPE.finditer(clean):
                nodes.add(m.group(1), m.group(2).strip().rstrip("/\\"), n)
            rest = _FC_SHAPE.sub(lambda m: " " + m.group(1) + " ", clean)
            for tok in _FC_ARROW.sub(" \x00 ", rest).split("\x00"):
                tok = tok.strip()
                if _FC_BARE.match(tok):
                    bare.append((tok, n))
    for tok, n in bare:
        nodes.add(tok, None, n)
    return nodes.list()


_SEQ_SKIP = re.compile(r"^(?:note|loop|alt|else|opt|par|and|rect|end|break|critical|option|activate|deactivate|autonumber|"
                       r"title|box|link|links|accTitle|accDescr)\b", re.I)
_SEQ_DECL = re.compile(rf"^(?:create[ \t]+)?(?:participant|actor)[ \t]+({_QID})(?:[ \t]+as[ \t]+(.{{1,300}}))?$")
_SEQ_MSG = re.compile(rf"^({_QID})[ \t]*(?:-->>|->>|--x|-x|--\)|-\)|-->|->)[ \t]*[+-]?[ \t]*({_QID})[ \t]*:")


def _sequence(body: list[tuple[int, str]]) -> list[Node]:
    nodes = _Nodes()
    for n, s in body[1:]:
        d = _SEQ_DECL.match(s)
        if d:
            nodes.add(d.group(1), d.group(2), n)
            continue
        if _SEQ_SKIP.match(s):
            continue
        m = _SEQ_MSG.match(s)
        if m:
            nodes.add(m.group(1), None, n)
            nodes.add(m.group(2), None, n)
    return nodes.list()


_CLS_DECL = re.compile(rf"^class[ \t]+({_ID})(?:~[^~\n]*~)?(?:[ \t]*\[[ \t]*\"?([^\"\]\n]*)\"?[ \t]*\])?[ \t]*(\{{)?[ \t]*$")
_CLS_NS = re.compile(r"^namespace\b.*\{$")
_CLS_REL = re.compile(
    rf"^({_ID})(?:~[^~\n]*~)?[ \t]*(?:\"[^\"\n]{{0,50}}\"[ \t]*)?(?:<\|--|--\|>|<\|\.\.|\.\.\|>|\*--|--\*|o--|--o|<--|-->|<\.\.|\.\.>|--|\.\.)"
    rf"[ \t]*(?:\"[^\"\n]{{0,50}}\"[ \t]*)?({_ID})(?:~[^~\n]*~)?")
_CLS_MEMBER = re.compile(rf"^({_ID})[ \t]*:")


def _class(body: list[tuple[int, str]]) -> list[Node]:
    nodes = _Nodes()
    stack: list[str] = []
    for n, s in body[1:]:
        if stack and stack[-1] == "class":
            if s == "}":
                stack.pop()
            continue
        if s == "}":
            if stack:
                stack.pop()
            continue
        if _CLS_NS.match(s):
            stack.append("ns")
            continue
        d = _CLS_DECL.match(s)
        if d:
            nodes.add(d.group(1), d.group(2) or None, n)
            if d.group(3):
                stack.append("class")
            continue
        if s.startswith(("<<", "direction", "note", "link", "click", "callback", "style", "cssClass", "classDef")):
            continue
        r = _CLS_REL.match(s)
        if r:
            nodes.add(r.group(1), None, n)
            nodes.add(r.group(2), None, n)
            continue
        m = _CLS_MEMBER.match(s)
        if m:
            nodes.add(m.group(1), None, n)
    return nodes.list()


_ST_DECL = re.compile(rf"^state[ \t]+(?:\"([^\"\n]{{1,200}})\"[ \t]+as[ \t]+({_ID})|({_ID}))(?:[ \t]*<<[^>\n]*>>)?[ \t]*\{{?[ \t]*$")
_ST_TRANS = re.compile(rf"^(\[\*\]|{_ID})[ \t]*-->[ \t]*(\[\*\]|{_ID})")
_ST_DESC = re.compile(rf"^({_ID})[ \t]*:")


def _state(body: list[tuple[int, str]]) -> list[Node]:
    nodes = _Nodes()
    for n, s in body[1:]:
        d = _ST_DECL.match(s)
        if d:
            if d.group(2):
                nodes.add(d.group(2), d.group(1), n)
            else:
                nodes.add(d.group(3), None, n)
            continue
        t = _ST_TRANS.match(s)
        if t:
            for g in (t.group(1), t.group(2)):
                if g != "[*]":
                    nodes.add(g, None, n)
            continue
        m = _ST_DESC.match(s)
        if m and not s.startswith(("note", "direction", "classDef", "class ", "style")):
            nodes.add(m.group(1), None, n)
    return nodes.list()


_ER_REL = re.compile(rf"^({_QID})(?:\[[^\]\n]*\])?[ \t]+[|}}o][|o](?:--|\.\.)[|o][|{{o][ \t]+({_QID})(?:\[[^\]\n]*\])?[ \t]*:")
_ER_DECL = re.compile(rf"^({_QID})(?:[ \t]*\[[ \t]*\"?([^\"\]\n]*)\"?[ \t]*\])?[ \t]*(\{{)?[ \t]*(\}})?$")


def _er(body: list[tuple[int, str]]) -> list[Node]:
    nodes = _Nodes()
    in_block = False
    for n, s in body[1:]:
        if in_block:
            in_block = s != "}"
            continue
        r = _ER_REL.match(s)
        if r:
            nodes.add(r.group(1), None, n)
            nodes.add(r.group(2), None, n)
            continue
        d = _ER_DECL.match(s)
        if d and not s.startswith(("direction", "title", "accTitle", "accDescr", "style", "classDef", "class ")):
            nodes.add(d.group(1), d.group(2) or None, n)
            in_block = bool(d.group(3)) and not d.group(4)
    return nodes.list()


_MERMAID_EXTRACT = {"flowchart": _flowchart, "sequence": _sequence, "class": _class, "state": _state, "er": _er}


# ── PlantUML extraction ──────────────────────────────────────────────────────────────────────────────────────
_PU_KEYWORDS = ("component|node|artifact|cloud|database|storage|package|folder|frame|rectangle|queue|card|agent|file|actor|"
                "interface|usecase|stack|collections|boundary|control|entity|person|hexagon|label|circle")
_PU_DECL = re.compile(rf"^(?:{_PU_KEYWORDS})[ \t]+(.{{1,400}})$", re.I)
_PU_DECL_REST = re.compile(
    r"^(?:\"([^\"\n]{0,300})\"|\[([^\]\n]{0,300})\]|([A-Za-z_][\w.:-]{0,80}))(?:[ \t]*<<[^>\n]*>>)?(?:[ \t]+as[ \t]+(\"[^\"\n]*\"|[A-Za-z_][\w.:-]{0,80}))?")
_PU_BRACKET_DECL = re.compile(r"^\[([^\]\[\n*][^\]\[\n]{0,300})\](?:[ \t]*<<[^>\n]*>>)?(?:[ \t]+as[ \t]+(\"[^\"\n]*\"|[A-Za-z_][\w.:-]{0,80}))?[ \t]*(?:\{[ \t]*)?$")
_PU_OVAL_DECL = re.compile(r"^\(([^()\n]{1,200})\)(?:[ \t]+as[ \t]+(\w+))?[ \t]*$")
_PU_ENDPOINT = (r"(?:\[[^\]\[\n*]{1,200}\]|\([^()\n]{0,200}\)|:[^:;\n]{1,100}:|\"[^\"\n]{1,200}\"|[A-Za-z_][\w.]{0,80})")
_PU_REL = re.compile(
    rf"^(?P<l>{_PU_ENDPOINT})[ \t]*(?:\"[^\"\n]{{0,50}}\"[ \t]*)?"
    r"(?P<arrow>[<*o#+xX}{|)(]{0,2}(?:-|\.|=){1,3}(?:\[[^\]\n]{0,40}\]|[a-z]{0,12})(?:-|\.|=){0,3}[>*o#+xX}{|)(]{0,2})"
    rf"[ \t]*(?:\"[^\"\n]{{0,50}}\"[ \t]*)?(?P<r>{_PU_ENDPOINT})")
_PU_ACTION = re.compile(r"^:(.*)$")
_PU_COND = re.compile(r"^(?:if|elseif|while|repeat[ \t]+while|switch)[ \t]*\(([^()\n]{1,300})\)", re.I)
_PU_NO_ENDPOINT = frozenset({"left", "right", "top", "bottom", "up", "down", "title", "note", "hide", "show", "skinparam",
                             "end", "else", "endif", "endwhile", "start", "stop", "package", "node", "component", "database",
                             "cloud", "usecase", "actor", "rectangle", "interface", "artifact", "storage", "folder", "frame"})


def _pu_endpoint(nodes: _Nodes, text: str, n: int) -> None:
    t = text.strip()
    if t.startswith("["):
        nodes.add(t[1:-1], None, n)
    elif t.startswith("("):
        if t[1:-1].strip():
            nodes.add(t[1:-1], None, n)
    elif t.startswith(":"):
        nodes.add(t[1:-1], None, n)
    elif t.startswith('"'):
        nodes.add(t[1:-1], None, n)
    elif t.lower() not in _PU_NO_ENDPOINT:
        nodes.add(t, None, n)


def _plantuml_nodes(body: list[tuple[int, str]] | None, kind: str) -> list[Node]:
    if not body:
        return []
    if kind == "activity":
        return _pu_activity(body)
    nodes = _Nodes()
    declared: list[tuple[int, str]] = []
    for n, s in body:
        s = s.rstrip("{").strip()
        d = _PU_DECL.match(s)
        if d:
            r = _PU_DECL_REST.match(d.group(1).strip())
            if r:
                q, b, name, alias = r.group(1), r.group(2), r.group(3), r.group(4)
                text = q if q is not None else (b if b is not None else name)
                if alias:
                    nodes.add(alias, text, n)
                else:
                    nodes.add(text or "", None, n)
            continue
        b2 = _PU_BRACKET_DECL.match(s)
        if b2:
            if b2.group(2):
                nodes.add(b2.group(2), b2.group(1), n)
            else:
                nodes.add(b2.group(1), None, n)
            continue
        o = _PU_OVAL_DECL.match(s)
        if o and kind == "use_case":
            if o.group(2):
                nodes.add(o.group(2), o.group(1), n)
            else:
                nodes.add(o.group(1), None, n)
            continue
        declared.append((n, s))
    for n, s in declared:
        m = _PU_REL.match(s)
        if m:
            _pu_endpoint(nodes, m.group("l"), n)
            _pu_endpoint(nodes, m.group("r"), n)
    return nodes.list()


def _pu_activity(body: list[tuple[int, str]]) -> list[Node]:
    out: list[Node] = []
    i = 0
    while i < len(body):
        n, s = body[i]
        c = _PU_COND.match(s)
        if c:
            out.append(Node("", clean_label(c.group(1)), False, n))
        elif s.startswith(":") and not s.startswith("::"):
            text = s[1:]
            j = i
            while not text.rstrip().endswith(";") and j + 1 < len(body) and j - i < 20:
                j += 1
                text += " " + body[j][1]
            if text.rstrip().endswith(";"):
                out.append(Node("", clean_label(text.rstrip()[:-1]), False, n))
            i = j
        i += 1
    return out


# ── tokens (A3) ──────────────────────────────────────────────────────────────────────────────────────────────
_DOTTED = re.compile(r"(?<![\w./@-])[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?![\w@-])")
_TLDS = frozenset("com org net io uk co dev ai app eu us de fr edu gov info cloud local internal xyz".split())


def label_tokens(label: str) -> list[IdentToken]:
    """Identifier-shaped tokens of a label: the tokenizer of A2, plus dotted names (each part of three or more letters)."""
    out = list(identifier_tokens(label))
    for m in _DOTTED.finditer(label):
        name = m.group(0)
        last = name.rsplit(".", 1)[-1]
        if extension_ok(name) or last.lower() in _TLDS:
            continue
        out.extend(IdentToken("ident", p) for p in name.split(".") if len(p) >= MIN_TOKEN_LEN)
    return out


@dataclass
class _Seen:
    kind: str
    path: str
    line: int


@dataclass
class LabelTokens:
    seen: dict[tuple[str, str], _Seen] = field(default_factory=dict)
    nodes: int = 0                 # nodes of classified diagrams
    prose_labels: int = 0          # nodes with no identifier-shaped token
    external_occurrences: int = 0
    external_names: set[str] = field(default_factory=set)

    def extra(self) -> list[tuple[str, str, str]]:
        """The tokens as (group, kind, value), for the A2 scan to look up as well."""
        return [(_group(info.kind), info.kind, value) for (_g, value), info in self.seen.items()]


def _group(kind: str) -> str:
    return "path" if kind in ("file", "dir", "slash") else kind


def collect_tokens(dset: DiagramSet, budget: Budget) -> LabelTokens:
    lt = LabelTokens()
    for d in dset.diagrams:
        if d.kind is None:
            continue
        budget.check()
        for node in d.nodes:
            lt.nodes += 1
            toks = label_tokens(node.label)
            if not toks:
                lt.prose_labels += 1
                continue
            for tok in toks:
                if is_external(tok.value):
                    lt.external_occurrences += 1
                    lt.external_names.add(tok.value.lower())
                    continue
                key = (_group(tok.kind), tok.value)
                if key not in lt.seen:
                    lt.seen[key] = _Seen(tok.kind, d.path, d.offset + node.line)
    return lt


def grounding(dset: DiagramSet, lt: LabelTokens, index: SourceIndex) -> tuple[Component, list[Finding]]:
    """A3: the share of distinct label tokens that the source has (precision-type, Wilson lower bound, n >= 10)."""
    checked = found = placeholder = slash = 0
    findings: list[Finding] = []
    for (group, value), info in sorted(lt.seen.items()):
        got = verdict(index, group, info.kind, value)
        if got == PLACEHOLDER:
            placeholder += 1
        elif got == SLASH_IGNORED:
            slash += 1
        else:
            checked += 1
            if got == FOUND:
                found += 1
            elif got == MISSING:
                findings.append(Finding("label-not-found", "named in a diagram, not in the source", info.path, info.line))
    detail: dict[str, int | float | bool | str] = {
        "diagrams": dset.total, "unclassified": dset.unclassified, "unclosed_fences": dset.unclosed, "nodes": lt.nodes,
        "prose_labels": lt.prose_labels, "distinct_checked": checked, "found": found,
        "external_excluded": len(lt.external_names), "external_occurrences": lt.external_occurrences,
        "placeholder_ignored": placeholder, "slash_ignored": slash,
    }
    return Component.precision("A3", found, checked, detail), findings


# ── B3 ───────────────────────────────────────────────────────────────────────────────────────────────────────
def coverage(surface: Surface, dset: DiagramSet) -> Component:
    """B3: of the diagram types the source's shape calls for, how many the documents have (coverage-type, exact)."""
    required = required_diagrams(surface)
    have = dset.type_counts()
    detail: dict[str, int | float | bool | str] = {f"required_{t}": int(t in required) for t in REQUIRABLE}
    detail.update({f"present_{t}": have[t] for t in TYPES})
    detail["unclassified"] = dset.unclassified
    detail["diagrams"] = dset.total
    for name, value in surface.signals().items():
        detail[f"sig_{name}"] = value
    if not required:
        return Component.not_applicable("B3", detail)
    if dset.unreadable:
        return Component.not_measured("B3", "diagram_unreadable", detail)
    return Component.coverage("B3", sum(1 for t in required if have[t] > 0), len(required), detail)


def has_any(dset: DiagramSet) -> bool:
    """Is there any diagram source at all, read or not? A3 has nothing to look at otherwise (an unclosed fence is ignored)."""
    return bool(dset.diagrams or dset.unreadable)

