"""Pattern matching shared by the checks: citations, words, and the "tokens" a statement relies on.

Everything here is a regular expression or a small function over a string. Nothing reads a file, and
nothing returns text for a report: tokens are used to look things up and are then dropped.

Two kinds of token are extracted from the same prose:

* support tokens (A1b): what a statement's cited lines must contain, in the spot check's own terms:
  code spans, CamelCase, snake_case, paths, ENV_VARS, ``--flags``, numbers and quoted strings;
* identifier tokens (A2): names the source must define somewhere (identifiers, paths, flags).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .codespan import CODE_SPAN as _CODE_SPAN  # the validator's code-span rule with its opening run bounded (codespan.py)
from .external_names import is_external

# Extensions of files a citation or a path in prose may name. A token such as ``api.example.com:443`` is NOT a
# citation because ``com`` is not here. A citation to a file with another extension is not parsed (the statement then
# counts as uncited, which can only lower a score, never raise it).
EXTENSIONS = frozenset("""
py pyi pyx md mdx rst txt adoc yaml yml json jsonc json5 toml ini cfg conf env lock example sample template dist
js jsx mjs cjs ts tsx mts cts vue svelte astro html htm css scss sass less
java kt kts scala groovy gradle go rs rb php cs fs vb c h cc cpp cxx hpp hh m mm swift dart lua pl pm r jl
sh bash zsh fish ps1 bat cmd sql tf tfvars hcl proto graphql gql xml xsd xsl csv tsv
puml plantuml mmd mermaid svg png jpg jpeg gif ipynb mako jinja j2 tpl mk cmake gemspec rake erb ex exs erl hs ml
clj cljs elm nix properties plist gitignore dockerignore editorconfig npmrc nvmrc snap
""".split())
EXTENSIONLESS = frozenset({"Makefile", "Procfile", "Jenkinsfile", "Gemfile", "Rakefile", "Vagrantfile",
                           "LICENSE", "CODEOWNERS", "Brewfile", "Pipfile"})
DOTFILES = frozenset({"gitignore", "dockerignore", "editorconfig", "env", "npmrc", "nvmrc", "gitattributes"})

MAX_TOKEN_LEN = 80
MIN_TOKEN_LEN = 3

_SEG = r"[A-Za-z0-9_@+~.-]"
# path:N and path:N-M. Not preceded by a path character (so the middle of a URL or a longer token never matches) and
# not followed by a word character. A leading "/" is allowed so that an absolute path is parsed (and refused later).
CITATION_RE = re.compile(
    rf"(?<![\w./@+~:%$-])(?P<path>/?(?:{_SEG}+/)*{_SEG}+):(?P<a>\d{{1,9}})(?:-(?P<b>\d{{1,9}}))?(?!\w)"
)


def extension_ok(last_segment: str) -> bool:
    """True if a file name looks like a file a document would cite (a known extension, a known bare name)."""
    if not last_segment or last_segment in (".", ".."):
        return False
    if last_segment in EXTENSIONLESS or last_segment.startswith("Dockerfile"):
        return True
    if last_segment.startswith(".") and last_segment.count(".") == 1:
        return last_segment[1:].lower() in DOTFILES
    if "." not in last_segment:
        return False
    stem, _, ext = last_segment.rpartition(".")
    return bool(stem) and ext.lower() in EXTENSIONS


@dataclass(frozen=True)
class Citation:
    path: str       # as written
    start: int      # first line cited
    end: int        # last line cited (== start for ``path:N``)
    pos: int        # offset of the citation in the text it was found in


def find_citations(text: str) -> list[Citation]:
    out: list[Citation] = []
    for m in CITATION_RE.finditer(text):
        path = m.group("path")
        if not any(ch.isalpha() for ch in path):
            continue
        if not extension_ok(path.rstrip("/").rsplit("/", 1)[-1]):
            continue
        a = int(m.group("a"))
        b = int(m.group("b")) if m.group("b") else a
        out.append(Citation(path, a, b, m.start()))
    return out


def strip_citations(text: str) -> str:
    """The text with every citation removed (what is left is what the statement says)."""
    cites = find_citations(text)
    if not cites:
        return text
    spans = sorted((c.pos, _citation_end(text, c.pos)) for c in cites)
    parts: list[str] = []
    last = 0
    for s, e in spans:
        parts.append(text[last:s])
        last = e
    parts.append(text[last:])
    return "".join(parts)


def _citation_end(text: str, pos: int) -> int:
    m = CITATION_RE.match(text, pos)
    if m is None:  # pos came from this regex, so this cannot happen; stay safe rather than loop
        return pos
    return m.end()


# ── words ────────────────────────────────────────────────────────────────────────────────────────────────────
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_'’-]*")
_NONSPACE_RUN = re.compile(r"\S+")     # one pass over the runs: \S*/\S* is quadratic on a long run without a slash
_ALPHA = re.compile(r"[A-Za-z]")
_LINK_TARGET = re.compile(r"\]\([^)\s]{0,1000}(?:\s+(?:\"[^\"]{0,300}\"|'[^']{0,300}'))?\)")
_URL = re.compile(r"<?https?://[^\s)>\]]+>?")


def count_words(text: str) -> int:
    """Words in a statement, not counting citations, paths or URLs (the spot check's own definition)."""
    t = _NONSPACE_RUN.sub(lambda m: " " if "/" in m.group(0) else m.group(0), strip_citations(text))
    return len(_WORD.findall(t))


def has_alpha(text: str) -> bool:
    return _ALPHA.search(strip_citations(text)) is not None


def clean_markup(text: str) -> str:
    """Citations, link targets, URLs and bold markers removed; code spans left alone."""
    t = strip_citations(text)
    t = _LINK_TARGET.sub("]", t)
    t = _URL.sub(" ", t)
    return t.replace("**", " ")


# ── shapes ───────────────────────────────────────────────────────────────────────────────────────────────────
_PATHLIKE = re.compile(r"(?<![\w/.@+~:%$-])(?:\.{1,2}/)?(?:[A-Za-z0-9_@+~.-]+/)*[A-Za-z0-9_@+~.-]+/?")
_ROUTE = re.compile(r"(?<![\w/.:@~-])/[A-Za-z][\w{}.\-]*(?:/[\w{}.\-:]*)*")
_FLAG = re.compile(r"(?<![\w-])--[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]")
_ENV = re.compile(r"(?<!\w)[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?!\w)")
_SNAKE = re.compile(r"(?<!\w)_{0,2}[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?!\w)")
_CAMEL = re.compile(
    r"(?<!\w)(?:(?:[A-Z][a-z0-9]+){2,}[A-Za-z0-9]*"            # SessionRef, GitHub
    r"|[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+"                      # getMe, operationId
    r"|[A-Z]{2,}[a-z]+(?:[A-Z][a-z0-9]*)*)(?!\w)"              # HTTPException, APIRouter
)
_PLURAL_ACRONYM = re.compile(r"^[A-Z]{2,}s$")
# "Response `200` (`CreatedSession`)": a status code that only introduces a schema is not a claim the cited lines
# must show (the spot check's own exemption, section (c)); ``409`` in "a 409 is returned" is.
_RESPONSE_CODE = re.compile(r"(\b[Rr]esponses?\s+)`?[1-5]\d\d`?")
_DATE = re.compile(r"(?<![\w.])\d{4}-\d{2}-\d{2}(?!\w)")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)*(?!\w)")
_QUOTED = re.compile(rf"\"([^\"\n]{{2,{MAX_TOKEN_LEN}}})\"|“([^”\n]{{2,{MAX_TOKEN_LEN}}})”")
_BARE = re.compile(r"[A-Za-z_]\w{2,}")
_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
_CALL = re.compile(r"([A-Za-z_][\w.]{0,200})\(.{0,500}\)")
_PLACEHOLDER = re.compile(r"\{[^}]{0,200}\}")


def classify_path(token: str, *, in_code: bool) -> tuple[str, str] | None:
    """(normalised path, kind) if ``token`` is a path a document may name, else None.

    kind is ``file`` (a known extension), ``dir`` (ends with "/") or ``slash`` (inside a code span, has a "/" and no
    extension: ``service/docugen_service``; outside code such a token is an alternatives list like ``read/write``).
    """
    p = token if token.endswith("...") else token.rstrip(".,;:")      # "store/..." keeps its ellipsis: a placeholder
    if not p or not any(ch.isalpha() for ch in p):
        return None
    while p.startswith("./"):
        p = p[2:]
    if not p:
        return None
    is_dir = p.endswith("/")
    last = p.rstrip("/").rsplit("/", 1)[-1]
    if not last:
        return None
    if is_dir:
        return p.rstrip("/"), "dir"
    if extension_ok(last):
        return p, "file"
    if "/" in p and in_code:
        return p, "slash"
    return None


_PLACEHOLDER = re.compile(r"\{[^}]{0,200}\}|/?\.\.\./?|…")
# an ALL-CAPS segment between separators in a token that also has lower-case letters is a placeholder the author wrote:
# ``docugen-ENV-box``, ``dgk_KEY_ID_SECRET``, ``/workspace/REPO``, ``ingest-would-refuse:RULE``
_CAPS_SEGMENT = re.compile(r"(?<=[-_/:=?.&])[A-Z][A-Z0-9]*(?=[-_/:=?.&]|$)")


# An ALL-CAPS segment that is the NAME OF A FILE is not a placeholder: ``service/README.md``, ``docs/CHANGELOG.md``,
# ``src/MY_FILE.py`` (a final ``STEM.ext``), and the usual extensionless ones at the end of a path (``a/LICENSE``).
# ``/workspace/REPO`` and ``x/ENV/y`` stay placeholders: a bare capital name that is not one of these is the author's.
_CAPS_FILE_NAMES = frozenset({"README", "LICENSE", "LICENCE", "NOTICE", "AUTHORS", "CODEOWNERS", "COPYING",
                              "CHANGELOG", "CONTRIBUTING", "MAINTAINERS", "MANIFEST", "VERSION", "SECURITY"})
_CAPS_FINAL_WITH_EXT = re.compile(r"[A-Z][A-Z0-9_-]*\.[A-Za-z0-9]{1,8}")


def _is_file_name_segment(token: str, m: re.Match[str]) -> bool:
    """Is this ALL-CAPS hit inside the FINAL path segment, and is that segment a file name (``STEM.ext``, or a known bare name)?"""
    slash = token.rfind("/")
    if slash < 0 or m.start() <= slash:
        return False
    final = token[slash + 1:]
    return bool(_CAPS_FINAL_WITH_EXT.fullmatch(final)) or final in _CAPS_FILE_NAMES


def fragments(token: str) -> list[str] | None:
    """The fixed parts of a token that has placeholders (``{id}``, ``...``, an ALL-CAPS segment), else None.

    ``/sessions/{id}/start`` -> ``/sessions/``, ``/start``; ``docugen-ENV-box`` -> ``docugen-``, ``-box``;
    ``store.transition(...`` -> ``store.transition(``. Parts shorter than 2 characters are dropped. The name of a
    file written in capitals (``service/README.md``, ``a/LICENSE``) is a name, not a placeholder.
    """
    work = token
    has = bool(_PLACEHOLDER.search(work))
    if re.search(r"[a-z]", work):
        hits = [m for m in _CAPS_SEGMENT.finditer(work) if not _is_file_name_segment(work, m)]
        if hits:
            work = _CAPS_SEGMENT.sub(lambda m: m.group(0) if _is_file_name_segment(token, m) else "\x00", work)
            has = True
    if not has:
        return None
    work = _PLACEHOLDER.sub("\x00", work)
    return [f for f in work.split("\x00") if len(f) >= 2]


# ── support tokens (A1b) ─────────────────────────────────────────────────────────────────────────────────────
def support_tokens(text: str) -> list[str]:
    """The distinct tokens a statement's cited lines are expected to contain, in order of appearance.

    External names (the standard library, common frameworks and file formats) are not tokens: a statement is
    not unsupported because the cited lines do not repeat the word "GitHub".
    """
    out: list[str] = []
    s = _RESPONSE_CODE.sub(r"\1", clean_markup(text))

    def code(m: re.Match[str]) -> str:
        n = len(m.group(1))
        out.extend(_code_span_support(m.group(0)[n:-n].strip()))
        return " "

    s = _CODE_SPAN.sub(code, s)
    _general_support(s, out, in_code=False)
    seen: set[str] = set()
    result: list[str] = []
    for tok in out:
        if tok in seen or is_external(tok):
            continue
        frags = fragments(tok)
        if frags is not None and sum(len(f) for f in frags) < MIN_TOKEN_LEN:
            continue
        seen.add(tok)
        result.append(tok)
    return result


def _code_span_support(c: str) -> list[str]:
    if len(c) < 2:
        return []
    if re.fullmatch(r"\d+(?:[.,]\d+)*", c):
        return [c] if len(c) >= 2 else []
    if not re.search(r"\s", c):
        t = c.rstrip(",;:")
        if not (2 <= len(t) <= MAX_TOKEN_LEN and any(ch.isalnum() for ch in t)):
            return []
        return [t]
    out: list[str] = []
    _general_support(c, out, in_code=True)
    for part in c.split():
        t = part.strip(",;:()[]\"'`|")
        if MIN_TOKEN_LEN <= len(t) <= MAX_TOKEN_LEN and re.search(r"[-._/:]", t) and any(ch.isalpha() for ch in t):
            out.append(t)
    return out


def _general_support(s: str, out: list[str], *, in_code: bool) -> None:
    def quoted(m: re.Match[str]) -> str:
        inner = (m.group(1) or m.group(2) or "").strip()
        if len(inner) >= 2 and any(ch.isalnum() for ch in inner):
            out.append(inner)
        return " "

    def date(m: re.Match[str]) -> str:
        out.append(m.group(0))
        return " "

    def path(m: re.Match[str]) -> str:
        cl = classify_path(m.group(0), in_code=in_code)
        if cl is None:
            return m.group(0)
        out.append(cl[0] if cl[1] != "dir" else cl[0] + "/")
        return " "

    def route(m: re.Match[str]) -> str:
        t = m.group(0).rstrip(".,;:")
        if len(t) >= 3:
            out.append(t)
        return " "

    def simple(m: re.Match[str]) -> str:
        t = m.group(0)
        if len(t) >= MIN_TOKEN_LEN and not _PLURAL_ACRONYM.match(t):
            out.append(t)
        return " "

    def number(m: re.Match[str]) -> str:
        t = m.group(0)
        if len(t) >= 2:
            out.append(t)
        return " "

    s = _QUOTED.sub(quoted, s)
    s = _DATE.sub(date, s)
    s = _PATHLIKE.sub(path, s)
    s = _ROUTE.sub(route, s)
    s = _FLAG.sub(simple, s)
    s = _ENV.sub(simple, s)
    s = _SNAKE.sub(simple, s)
    s = _CAMEL.sub(simple, s)
    _NUMBER.sub(number, s)


_NUMBER_TOKEN = re.compile(r"\d[\d,.]*")
_PLAIN_WORD = re.compile(r"[A-Za-z]{3,}")
_PHRASE = re.compile(r"[A-Za-z][A-Za-z,'’-]*(?: [A-Za-z][A-Za-z,'’-]*)+")


def _exact(form: str, text: str, *, ci: bool = False) -> bool:
    """``form`` in ``text``, not glued to another word character on a side where it starts or ends with one."""
    if not ci and form not in text:
        return False
    pre = r"(?<![A-Za-z0-9_])" if (form[0].isalnum() or form[0] == "_") else ""
    post = r"(?![A-Za-z0-9_])" if (form[-1].isalnum() or form[-1] == "_") else ""
    if not ci and not pre and not post:
        return True
    return re.search(pre + re.escape(form) + post, text, re.I if ci else 0) is not None


def _forms(token: str) -> list[str]:
    """Spellings of one token that count as the same thing: itself; kebab and snake; a path's file name and stem."""
    forms = [token]
    if "-" in token and "/" not in token:
        forms.append(token.replace("-", "_"))
    if "_" in token and "/" not in token:
        forms.append(token.replace("_", "-"))
    if "/" in token or extension_ok(token):
        base = token.rstrip("/").rsplit("/", 1)[-1]
        if base != token and base:
            forms.append(base)
        stem = base.rpartition(".")[0] if "." in base[1:] else ""
        if len(stem) >= 4:
            forms.append(stem)
    return forms


def _find(token: str, text: str) -> bool:
    if not text:
        return False
    if _NUMBER_TOKEN.fullmatch(token):
        for form in {token, token.replace(",", "")}:
            if re.search(r"(?<![\w.])" + re.escape(form) + r"(?!\w)", text):
                return True
        return False
    frags = fragments(token)
    if frags is not None:
        return bool(frags) and all(f in text for f in frags)
    for form in _forms(token):
        if _exact(form, text):
            return True
    if " " in token and "**" in text and token in text.replace("**", ""):
        return True
    # a plain word is the same word in another case (``Deliver`` the state, ``deliver.py`` the module); so is a phrase
    # of ordinary words ("not verified" in the prose, "Not verified" in a heading). Code-like text keeps its case.
    if _PLAIN_WORD.fullmatch(token) or _PHRASE.fullmatch(token):
        return _exact(token, text.replace("**", "") if " " in token else text, ci=True)
    return False


def _segments(path: str) -> list[str]:
    return [p for p in path.strip("/").split("/") if p and p != "."]


def _norm_name(t: str) -> str:
    return t.lower().replace("-", "_")


def named_by_citation(token: str, cited: Sequence[str]) -> bool:
    """Does the citation itself say what the token says? A statement that names a file it cites, or the directory
    or module the cited file is in, is backed by the citation: the file's own path is not "in" its own lines.
    ``cited`` are the paths of cited files that exist, relative to the source root."""
    if not cited:
        return False
    if "/" in token or extension_ok(token.rstrip("/")):
        want = _segments(token)
        if not want:
            return False
        for c in cited:
            have = _segments(c)
            for i in range(len(have) - len(want) + 1):
                if have[i: i + len(want)] == want:
                    return True
        return False
    if re.fullmatch(r"[A-Za-z0-9_-]{3,}", token):
        want_name = _norm_name(token)
        for c in cited:
            for seg in _segments(c):
                if _norm_name(seg) == want_name or _norm_name(seg.rpartition(".")[0]) == want_name:
                    return True
    return False


def support_level(token: str, window: str, texts: Sequence[str], cited: Sequence[str]) -> int:
    """2: the cited lines (or the citation itself) carry the token; 1: only elsewhere in a cited file; 0: nowhere."""
    if named_by_citation(token, cited) or _find(token, window):
        return 2
    return 1 if any(_find(token, t) for t in texts) else 0


# ── the directory rule of A1b (DQ-0.3.1) ─────────────────────────────────────────────────────────────────────
def is_file_name(token: str) -> bool:
    """A BARE file name with an extension (``18-deploy-account-trail.sh``, ``.env.example``): no ``/``, a non-empty
    stem and an extension of ``EXTENSIONS``. A path (``scripts/deploy/a.sh``), a name without an extension (``Makefile``,
    ``Dockerfile``) and a dotfile with no stem (``.gitignore``) are not: the rule is narrow on purpose."""
    if "/" in token:
        return False
    stem, dot, ext = token.rpartition(".")
    return bool(dot) and bool(stem) and ext.lower() in EXTENSIONS


def path_runs(text: str) -> Iterator[str]:
    """The distinct runs of path characters that carry a ``/`` in a statement, in order of appearance, one at a time: the places
    the statement may be naming a directory (``scripts/deploy``, ``service/``, ``./a/b``; in a code span or not). Citations, link
    targets and URLs are not read. A trailing ``/`` and trailing punctuation are dropped, a leading ``./`` too. Not looked up
    here: whether a run IS a directory of the source is the caller's question. Uses ``_PATHLIKE``, the pattern ``support_tokens``
    already runs over the same text, so it adds no new pattern to the hostile-input surface."""
    seen: set[str] = set()
    for m in _PATHLIKE.finditer(clean_markup(text)):
        run = m.group(0)
        if "/" not in run:
            continue
        p = run.rstrip(".,;:")
        while p.startswith("./"):
            p = p[2:]
        p = p.rstrip("/")
        if p and p not in seen:
            seen.add(p)
            yield p


# ── identifier tokens (A2) ───────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class IdentToken:
    kind: str        # ident | file | dir | slash | flag
    value: str


def identifier_tokens(line: str) -> list[IdentToken]:
    """Identifier-shaped tokens in one line of prose or a table: from code spans, and snake_case, CamelCase, ENV_VARS,
    paths and ``--flags`` anywhere. NOT filtered (the caller drops and counts ``is_external`` ones) and not deduplicated."""
    out: list[IdentToken] = []
    s = clean_markup(line)

    def code(m: re.Match[str]) -> str:
        n = len(m.group(1))
        out.extend(_code_span_idents(m.group(0)[n:-n].strip()))
        return " "

    s = _CODE_SPAN.sub(code, s)
    _general_idents(s, out, in_code=False)
    return out


def _code_span_idents(c: str) -> list[IdentToken]:
    if len(c) < 2:
        return []
    m = _CALL.fullmatch(c)
    if m:
        c = m.group(1)
    if re.search(r"\s", c):
        out: list[IdentToken] = []
        _general_idents(c, out, in_code=True)
        return out
    cl = classify_path(c, in_code=True)
    if cl is not None:
        return [IdentToken(cl[1], cl[0])]
    if _FLAG.fullmatch(c):
        return [IdentToken("flag", c)]
    if _DOTTED.fullmatch(c):
        return [IdentToken("ident", p) for p in c.split(".") if len(p) >= MIN_TOKEN_LEN]
    if _BARE.fullmatch(c):
        return [IdentToken("ident", c)]
    out = []
    _general_idents(c, out, in_code=True)
    return out


def _general_idents(s: str, out: list[IdentToken], *, in_code: bool) -> None:
    def path(m: re.Match[str]) -> str:
        cl = classify_path(m.group(0), in_code=in_code)
        if cl is None:
            return m.group(0)
        out.append(IdentToken(cl[1], cl[0]))
        return " "

    def flag(m: re.Match[str]) -> str:
        out.append(IdentToken("flag", m.group(0)))
        return " "

    def ident(m: re.Match[str]) -> str:
        t = m.group(0)
        if len(t) >= MIN_TOKEN_LEN and not _PLURAL_ACRONYM.match(t):
            out.append(IdentToken("ident", t))
        return " "

    s = _PATHLIKE.sub(path, s)
    s = _FLAG.sub(flag, s)
    s = _ENV.sub(ident, s)
    s = _SNAKE.sub(ident, s)
    _CAMEL.sub(ident, s)
