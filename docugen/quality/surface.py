"""B3's signals: what the SOURCE tree is made of, read from its text and never run.

The scorer asks "which diagrams should this repository's documents have?", and the answer comes from counts, not from
names: how many top-level packages, routes, command-line commands, ORM models or tables, deployment files, classes that
inherit from a class of the project, and status enums the source holds. A ``Surface`` is those counts and nothing else:
no name, no path and no line of the source is kept (so it is safe to put in a result).

Everything is a regular expression over the text of a file, a ``json.loads`` of a manifest, or (for the classes of a
Python file) ``ast.parse``, which parses and never imports, evaluates or executes. A Python file that does not parse
(or whose tree is too deep for the parser: RecursionError, MemoryError) gives no class signal and is counted in
``py_unparsed``. Each signal is therefore an APPROXIMATION of what a language front end would find, and the
approximations are stated here:

* ``packages``: Python directories with an ``__init__.py`` whose parent is not one (top-level only); the packages of an
  npm ``workspaces`` list (directories with a ``package.json`` that match a pattern); Java: the sub-directories, below
  the directory all ``.java`` files share, that hold ``.java`` files, plus that directory if it holds some itself.
* ``routes``: the larger of the routes written in code and the operations of an OpenAPI file (any YAML file whose first
  key is ``openapi:`` or ``swagger:``, or a JSON file named for them), so that a route written
  twice (code and contract) is not counted twice. In code: ``@app.get("/x")``-style decorators with a path string
  (Flask, FastAPI, Starlette and similar), Express/Fastify ``app.get('/x', ...)``, Spring ``@GetMapping`` and friends and
  a ``@RequestMapping`` that is not on a class.
* ``cli_commands``: argparse ``.add_parser(`` calls and click/typer ``@x.command`` decorators in a file that imports
  click or typer. A parser with flags and no sub-commands is not counted.
* ``orm_models`` and ``ddl_tables``: SQLAlchemy ``__tablename__``, Django ``models.Model``, SQLModel ``table=True``, JPA
  and TypeORM ``@Entity``, Prisma ``model`` blocks; ``CREATE TABLE`` in ``.sql`` files.
* deployment files: ``Dockerfile``, docker-compose files, ``.tf`` files, Kubernetes manifests (``apiVersion`` and a
  known ``kind``), and AWS CDK ``Stack`` classes. CloudFormation, SAM, Pulumi and Helm charts are not read.
* ``inheriting_classes``: classes whose base (Python), ``extends`` or ``implements`` (Java, TypeScript, JavaScript) is a
  class or interface WRITTEN IN THE PROJECT, matched by its simple name, under two exclusions that are limits:

  1. an EXCEPTION class is not counted: a hierarchy of errors is not a design a class diagram is called for. Python: the
     class's base chain reaches a builtin exception name (a fixed list below, never taken by import), or the chain leaves
     the project (an external base) and the class's own name ends in ``Error``, ``Exception`` or ``Warning``. Java: it
     extends a name ending in ``Exception`` or ``Error`` (or ``Throwable``), or a project class that does. TypeScript and
     JavaScript: it extends ``Error``, a name ending in ``Error``, or a project class that does. So a hierarchy of
     exceptions that is a real design is not demanded either.
  2. a MARKER base is not counted: a project base counts only if its own body holds a member (Python: a ``def`` or an
     assignment or annotated attribute, so ``class Base(DeclarativeBase): pass``, a docstring or ``...`` is a marker; Java
     and TypeScript: a ``;``, ``(``, ``=`` or ``:`` outside comments and strings in the body, so ``interface Marker {}`` is
     one). ``__slots__ = ()`` is an assignment and makes a base real.
* ``status_enums``: enums named ``*Status``, ``*State`` or ``*Phase`` with at least three members (Python ``Enum`` and
  its variants, Java and TypeScript ``enum``). A union of string literals is not an enum here.

Tests, documentation, examples, vendored and build directories are not the system: they are skipped by directory name
(``NON_SYSTEM_DIRS``). A file over ``MAX_FILE_BYTES`` is skipped and counted; over ``MAX_TOTAL_BYTES`` of text to read
the scan raises ``OverLimit`` and B3 is not_measured, never partial; so does more than ``MAX_CLASSES`` classes. Regular
expressions use ``[ \\t]*`` and bounded repeats, never ``^\\s*`` in multi-line mode, so a hostile file cannot make a
pattern quadratic.
"""

from __future__ import annotations

import ast
import fnmatch
import json
import posixpath
import re
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field

from .fs import MAX_FILE_BYTES, MAX_TOTAL_BYTES, Budget, Listing, OverLimit, is_binary_name, looks_binary, read_regular

NON_SYSTEM_DIRS = frozenset({
    "tests", "test", "__tests__", "testing", "spec", "specs", "docs", "doc", "examples", "example", "fixtures",
    "samples", "sample", "vendor", "third_party", "build", "dist", "target", "site-packages", "venv", "cdk.out",
    "coverage", "htmlcov", ".tox", ".eggs", "__pypackages__",
})

MIN_COMPONENT_PACKAGES = 2     # a component diagram is required from this many top-level packages
MIN_SEQUENCE_ROUTES = 3        # a sequence diagram is required from this many routes (or one command-line command)
MIN_CLASS_INHERITORS = 3       # a class diagram is required from this many classes that inherit from a project class
MIN_ENUM_MEMBERS = 3
MAX_CLASSES = 200_000          # classes the inheritance signal may hold in memory; over it the scan raises OverLimit

_PY = frozenset({"py"})
_JVM = frozenset({"java", "kt"})
_JS = frozenset({"ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts"})
_YAML = frozenset({"yaml", "yml"})


@dataclass(frozen=True)
class Surface:
    """Counts of what the source holds. Fixed field names, integers only."""

    packages: int = 0
    routes: int = 0                  # the larger of routes_code and routes_openapi
    routes_code: int = 0
    routes_openapi: int = 0
    cli_commands: int = 0
    orm_models: int = 0
    ddl_tables: int = 0
    dockerfiles: int = 0
    compose_files: int = 0
    terraform_files: int = 0
    k8s_manifests: int = 0
    cdk_stacks: int = 0
    inheriting_classes: int = 0
    status_enums: int = 0
    files_read: int = 0
    skipped_large: int = 0
    py_unparsed: int = 0             # Python files that did not parse: they give no class signal (not a signal itself)

    @property
    def deployment_files(self) -> int:
        return self.dockerfiles + self.compose_files + self.terraform_files + self.k8s_manifests + self.cdk_stacks

    def signals(self) -> dict[str, int]:
        """The counts under their fixed names (what a result may carry)."""
        return {
            "packages": self.packages, "routes": self.routes, "routes_code": self.routes_code,
            "routes_openapi": self.routes_openapi, "cli_commands": self.cli_commands, "orm_models": self.orm_models,
            "ddl_tables": self.ddl_tables, "dockerfiles": self.dockerfiles, "compose_files": self.compose_files,
            "terraform_files": self.terraform_files, "k8s_manifests": self.k8s_manifests, "cdk_stacks": self.cdk_stacks,
            "inheriting_classes": self.inheriting_classes, "status_enums": self.status_enums,
        }


# The diagram types a signal can require, in the order B3 reports them. Activity and use case are never required.
REQUIRABLE = ("component", "sequence", "er", "deployment", "class", "state")


def required_diagrams(s: Surface) -> tuple[str, ...]:
    """The diagram types the source's shape calls for. Empty means no signal: B3 is not_applicable."""
    out: list[str] = []
    if s.packages >= MIN_COMPONENT_PACKAGES:
        out.append("component")
    if s.routes >= MIN_SEQUENCE_ROUTES or s.cli_commands >= 1:
        out.append("sequence")
    if s.orm_models + s.ddl_tables >= 1:
        out.append("er")
    if s.deployment_files >= 1:
        out.append("deployment")
    if s.inheriting_classes >= MIN_CLASS_INHERITORS:
        out.append("class")
    if s.status_enums >= 1:
        out.append("state")
    return tuple(out)


# ── patterns ─────────────────────────────────────────────────────────────────────────────────────────────────
_PY_ROUTE = re.compile(
    r"^[ \t]*@[ \t]*(?:app|api|bp|blueprint|router|routes?|[A-Za-z_]\w*_(?:app|api|bp|blueprint|router|routes?)"
    r"|[A-Za-z_]\w*(?:Router|App|Api|Blueprint))"
    r"\.(?:get|post|put|delete|patch|head|options|route|websocket|api_route)[ \t]*\([ \t]*"
    r"(?:path[ \t]*=[ \t]*)?[rRbBuUfF]{0,2}(?:\"/|'/|\"\"|'')", re.M)
_JS_ROUTE = re.compile(
    r"\b(?:app|router|server|fastify|[A-Za-z_$][\w$]{0,40}[Rr]outer|[A-Za-z_$][\w$]{0,40}[Aa]pp)"
    r"\.(?:get|post|put|delete|patch|head|options|all)\([ \t]*[\"'`]/")
_SPRING_ROUTE = re.compile(r"^[ \t]*@(?:Get|Post|Put|Delete|Patch)Mapping\b", re.M)
_SPRING_REQUEST = re.compile(r"^[ \t]*@RequestMapping\b", re.M)
_JVM_CLASS_HEAD = re.compile(
    r"^(?:public[ \t]+|protected[ \t]+|private[ \t]+|static[ \t]+|final[ \t]+|abstract[ \t]+|sealed[ \t]+|open[ \t]+|data[ \t]+)*"
    r"(?:class|interface|object)\b")
_PY_ADD_PARSER = re.compile(r"\.add_parser[ \t]*\(")
_PY_CLICK_IMPORT = re.compile(r"^[ \t]*(?:import|from)[ \t]+(?:click|typer)\b", re.M)
_PY_COMMAND = re.compile(r"^[ \t]*@(?:click|typer|[A-Za-z_]\w*)\.command\b", re.M)
_PY_TABLENAME = re.compile(r"^[ \t]+__tablename__[ \t]*(?::[^=\n]{0,80})?=", re.M)
_PY_DJANGO_MODEL = re.compile(r"^class[ \t]+\w+[ \t]*\([ \t]*(?:[\w.]{0,60}\.)?Model[ \t]*[,)]", re.M)
_PY_SQLMODEL = re.compile(r"^class[ \t]+\w+[ \t]*\([^)\n]{0,200}\btable[ \t]*=[ \t]*True", re.M)
_ENTITY = re.compile(r"^[ \t]*@Entity\b", re.M)
_SQL_CREATE = re.compile(
    r"^[ \t]*create[ \t]+(?:or[ \t]+replace[ \t]+)?(?:(?:global[ \t]+|local[ \t]+)?temp(?:orary)?[ \t]+|unlogged[ \t]+"
    r"|virtual[ \t]+|external[ \t]+)?table[ \t]+(?:if[ \t]+not[ \t]+exists[ \t]+)?[`\"\[\w]", re.M | re.I)
_PRISMA_MODEL = re.compile(r"^[ \t]*model[ \t]+\w+[ \t]*\{", re.M)
_K8S_API = re.compile(r"^apiVersion:[ \t]*\S", re.M)
_K8S_KIND = re.compile(
    r"^kind:[ \t]*[\"']?(?:Deployment|StatefulSet|DaemonSet|ReplicaSet|Job|CronJob|Pod|Service|Ingress)[\"']?[ \t]*(?:#.*)?$", re.M)
_CDK_PY = re.compile(r"^class[ \t]+\w+[ \t]*\([^)\n]{0,200}\bStack\b[^)\n]{0,200}\)", re.M)
_CDK_TS = re.compile(r"\bclass[ \t]+\w+[ \t]+extends[ \t]+(?:[\w$]{1,40}\.)?Stack\b")
_DOCKERFILE = re.compile(r"^(?:Dockerfile(?:\.[\w.-]+)?|[\w.-]+\.Dockerfile|Containerfile)$")
_COMPOSE = re.compile(r"^(?:docker-)?compose(?:\.[\w-]+)*\.ya?ml$", re.I)
_OPENAPI_JSON_NAME = re.compile(r"^[\w.-]*(?:openapi|swagger)[\w.-]*\.json$", re.I)
_OPENAPI_YAML_ROOT = re.compile(r"^[\"']?(?:openapi|swagger)[\"']?[ \t]*:", re.M)
_YAML_PATH_KEY = re.compile(r"^([ \t]+)[\"']?(/[^\s\"']*)[\"']?[ \t]*:[ \t]*(?:#.*)?$")
_YAML_METHOD_KEY = re.compile(r"^([ \t]+)(?:get|put|post|delete|options|head|patch|trace)[ \t]*:", re.I)
_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})

_PY_ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"})
# The builtin exception and warning classes of Python 3.13, written out: the result must not depend on the interpreter
# that runs the scorer, and nothing is imported to find them.
_PY_BUILTIN_EXCEPTIONS = frozenset("""
ArithmeticError AssertionError AttributeError BaseException BaseExceptionGroup BlockingIOError BrokenPipeError
BufferError BytesWarning ChildProcessError ConnectionAbortedError ConnectionError ConnectionRefusedError
ConnectionResetError DeprecationWarning EOFError EncodingWarning EnvironmentError Exception ExceptionGroup
FileExistsError FileNotFoundError FloatingPointError FutureWarning GeneratorExit IOError ImportError ImportWarning
IndentationError IndexError InterruptedError IsADirectoryError KeyError KeyboardInterrupt LookupError MemoryError
ModuleNotFoundError NameError NotADirectoryError NotImplementedError OSError OverflowError PendingDeprecationWarning
PermissionError ProcessLookupError PythonFinalizationError RecursionError ReferenceError ResourceWarning RuntimeError
RuntimeWarning StopAsyncIteration StopIteration SyntaxError SyntaxWarning SystemError SystemExit TabError TimeoutError
TypeError UnboundLocalError UnicodeDecodeError UnicodeEncodeError UnicodeError UnicodeTranslateError UnicodeWarning
UserWarning ValueError Warning ZeroDivisionError
""".split())
_EXCEPTION_SUFFIXES = ("Error", "Exception", "Warning")
_JVM_EXCEPTION_SUFFIXES = ("Exception", "Error")
_MEMBER_PROBE_STEPS = 400_000      # characters one file may spend looking for the first member of its Java/TypeScript classes
_BRACE_TYPE = re.compile(r"\b(class|interface|enum|record)[ \t]+([A-Za-z_$][\w$]*)([^{};]{0,600})\{")
_STATUS_NAME = re.compile(r"(?:Status|State|Phase)$")
_GENERICS = re.compile(r"<[^<>]*>")


@dataclass(frozen=True)
class _Cls:
    """One class or interface, reduced to what the inheritance signal needs. Never kept in a result."""

    name: str
    bases: tuple[str, ...]       # every base name: Python bases; ``extends`` and ``implements`` in Java and TypeScript
    extends: tuple[str, ...]     # the bases the exception rule looks at (Python: all of them; Java/TS: ``extends`` only)
    has_body: bool               # its own body holds a member, so it is not a marker


@dataclass
class _Acc:
    code_routes: int = 0
    cli_commands: int = 0
    orm_models: int = 0
    ddl_tables: int = 0
    dockerfiles: int = 0
    compose_files: int = 0
    terraform_files: int = 0
    k8s_manifests: int = 0
    cdk_stacks: int = 0
    status_enums: int = 0
    openapi_ops: int = 0
    files_read: int = 0
    skipped_large: int = 0
    py_unparsed: int = 0
    class_total: int = 0
    # the classes of each language group (a class diagram is about classes of one language)
    py_classes: list[_Cls] = field(default_factory=list)
    jvm_classes: list[_Cls] = field(default_factory=list)
    js_classes: list[_Cls] = field(default_factory=list)
    py_enum_candidates: list[tuple[str, list[str], int]] = field(default_factory=list)   # name, bases, members
    py_package_dirs: set[str] = field(default_factory=set)
    java_dirs: set[str] = field(default_factory=set)
    package_json_dirs: set[str] = field(default_factory=set)
    workspace_patterns: list[str] = field(default_factory=list)


# ── helpers ──────────────────────────────────────────────────────────────────────────────────────────────────
def _ext(rel: str) -> str:
    base = rel.rsplit("/", 1)[-1]
    return base.rpartition(".")[2].lower() if "." in base else ""


def _in_non_system_dir(rel: str) -> bool:
    """Is the file under a directory that is not the system (tests, docs, examples, vendored code, build output)?

    A Maven or Gradle source root (``src/main/java``) ends the check: the directories below it are Java package names
    (``com/example/docs``), not folders of the repository.
    """
    segs = rel.split("/")[:-1]
    for i in range(2, len(segs)):
        if segs[i] in ("java", "kotlin", "scala") and segs[i - 1] in ("main", "test"):
            segs = segs[:i]
            break
    return any(seg in NON_SYSTEM_DIRS for seg in segs)


def _is_test_file(rel: str) -> bool:
    base = rel.rsplit("/", 1)[-1]
    return (base.startswith("test_") or base.endswith("_test.py") or base == "conftest.py" or ".test." in base
            or ".spec." in base or base.endswith(("Test.java", "Tests.java", "IT.java")))


def _split_top_level(text: str) -> list[str]:
    """Split a base list at commas that are not inside brackets."""
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in text:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _base_name(expr: str) -> str | None:
    """The simple name of one base class expression: ``a.b.Base[T]`` -> ``Base``; a keyword argument is not a base."""
    e = expr.strip()
    if not e or "=" in e.split("[", 1)[0].split("(", 1)[0]:
        return None
    e = re.split(r"[\[(<]", e, maxsplit=1)[0].strip()
    name = e.rsplit(".", 1)[-1].strip()
    return name if re.fullmatch(r"[A-Za-z_$][\w$]*", name) else None


def _count_members(text: str, open_idx: int, limit: int = 20000) -> int:
    """Members of a brace-delimited enum whose ``{`` is at ``open_idx``: comma-separated items before a ``;`` or the ``}``."""
    depth = 0
    i = open_idx
    end = min(len(text), open_idx + limit)
    items = 0
    started = False       # the current item has a visible character
    in_str: str | None = None
    while i < end:
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "\"'`":
            in_str = ch
            if depth == 1:
                started = True
        elif ch == "/" and text[i + 1:i + 2] == "/":
            nl = text.find("\n", i)
            i = end if nl < 0 else nl
            continue
        elif ch == "/" and text[i + 1:i + 2] == "*":
            cl = text.find("*/", i + 2)
            i = end if cl < 0 else cl + 2
            continue
        elif ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
            if depth == 0:
                break
        elif depth == 1 and ch == ",":
            items += 1 if started else 0
            started = False
        elif depth == 1 and ch == ";":
            break
        elif depth == 1 and not ch.isspace():
            started = True
        i += 1
    return items + (1 if started else 0)


# ── per-language scans ───────────────────────────────────────────────────────────────────────────────────────
def _record(acc: _Acc, group: list[_Cls], cls: _Cls) -> None:
    """Keep a class for the inheritance signal. Over ``MAX_CLASSES`` the scan stops: a partial count would be wrong."""
    acc.class_total += 1
    if acc.class_total > MAX_CLASSES:
        raise OverLimit
    group.append(cls)


def _py_parse(text: str) -> ast.Module | None:
    """The syntax tree of a Python file, or None. ``ast.parse`` never imports or runs the file; a tree too deep for the
    parser, a NUL byte or a syntax error is a file that gives no class signal."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        return None


def _ast_base_name(node: ast.expr) -> str | None:
    """The simple name of a base class expression: ``a.b.Base[T]`` -> ``Base``. A call or anything else has none."""
    for _ in range(64):
        if not isinstance(node, ast.Subscript):
            break
        node = node.value
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _py_body_has_member(body: Sequence[ast.stmt]) -> bool:
    """A ``def`` or an assignment or annotated attribute: not just ``pass``, a docstring or ``...``."""
    return any(isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign, ast.AnnAssign)) for st in body)


def _py_enum_members(body: Sequence[ast.stmt]) -> int:
    """Members of an enum body: ``NAME = value`` statements (never ``_private`` or dunder names, never a bare annotation)."""
    count = 0
    for st in body:
        if isinstance(st, ast.Assign):
            names = [t.id for t in st.targets if isinstance(t, ast.Name)]
        elif isinstance(st, ast.AnnAssign) and st.value is not None and isinstance(st.target, ast.Name):
            names = [st.target.id]
        else:
            continue
        if any(not nm.startswith("_") for nm in names):
            count += 1
    return count


def _scan_python(rel: str, text: str, acc: _Acc) -> None:
    acc.code_routes += len(_PY_ROUTE.findall(text))
    acc.cli_commands += len(_PY_ADD_PARSER.findall(text))
    if _PY_CLICK_IMPORT.search(text):
        acc.cli_commands += len(_PY_COMMAND.findall(text))
    acc.orm_models += len(_PY_TABLENAME.findall(text)) + len(_PY_SQLMODEL.findall(text))
    if "django" in text:
        acc.orm_models += len(_PY_DJANGO_MODEL.findall(text))
    if "aws_cdk" in text:
        acc.cdk_stacks += len(_CDK_PY.findall(text))
    if "class" not in text:
        return
    tree = _py_parse(text)
    if tree is None:
        acc.py_unparsed += 1
        return
    for node in ast.walk(tree):                        # iterative: a deep tree cannot overflow the stack here
        if not isinstance(node, ast.ClassDef):
            continue
        bases = tuple(b for b in (_ast_base_name(e) for e in node.bases) if b)
        _record(acc, acc.py_classes, _Cls(node.name, bases, bases, _py_body_has_member(node.body)))
        if _STATUS_NAME.search(node.name) and bases:
            acc.py_enum_candidates.append((node.name, list(bases), _py_enum_members(node.body)))


def _annotation_end(text: str, pos: int) -> int:
    """The index after the annotation that starts at ``pos`` (``@Name`` and its parenthesised arguments, if any)."""
    m = re.compile(r"@[\w.]+").match(text, pos)
    if m is None:
        return pos
    i = m.end()
    j = i
    while j < len(text) and text[j] in " \t":
        j += 1
    if j < len(text) and text[j] == "(":
        depth = 0
        for k in range(j, min(len(text), j + 2000)):
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    return k + 1
        return min(len(text), j + 2000)
    return i


def _request_mapping_is_route(text: str, match_start: int) -> bool:
    """``@RequestMapping`` on a class (or interface) is a prefix, not a route; anywhere else it is one."""
    pos = text.find("@", match_start)
    pos = _annotation_end(text, pos)
    for _ in range(16):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if text.startswith("@", pos):
            nxt = _annotation_end(text, pos)
            if nxt == pos:
                break
            pos = nxt
            continue
        break
    return _JVM_CLASS_HEAD.match(text[pos:pos + 200]) is None


def _has_members(text: str, open_idx: int, spent: list[int]) -> bool:
    """Does the body whose ``{`` is at ``open_idx`` hold a member: a ``;``, ``(``, ``=`` or ``:`` outside comments and
    strings, before the matching ``}``? ``spent`` is what the file may still spend; when it runs out the answer is no."""
    depth = 0
    i = open_idx
    end = len(text)
    in_str: str | None = None
    while i < end:
        spent[0] -= 1
        if spent[0] < 0:
            return False
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "\"'`":
            in_str = ch
        elif ch == "/" and text[i + 1:i + 2] == "/":
            nl = text.find("\n", i)
            i = end if nl < 0 else nl
            continue
        elif ch == "/" and text[i + 1:i + 2] == "*":
            cl = text.find("*/", i + 2)
            i = end if cl < 0 else cl + 2
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth <= 0:
                return False
        elif ch in ";(=:":
            return True
        i += 1
    return False


_CLAUSE_KEYWORD = re.compile(r"\b(extends|implements|permits)\b")


def _clause_bases(clause: str) -> tuple[list[str], list[str]]:
    """(``extends`` names, ``implements`` names) of the text between a type's name and its ``{``. ``permits`` lists
    subclasses, not bases, and is dropped; generics (``<T extends Bound>``) are removed first."""
    for _ in range(3):
        clause = _GENERICS.sub("", clause)
    parts = _CLAUSE_KEYWORD.split(clause)       # [before, keyword, text, keyword, text, ...]
    extends: list[str] = []
    implements: list[str] = []
    for kw, chunk in zip(parts[1::2], parts[2::2], strict=False):
        names = [b for b in (_base_name(p) for p in _split_top_level(chunk)) if b]
        if kw == "extends":
            extends += names
        elif kw == "implements":
            implements += names
    return extends, implements


def _brace_types(text: str, acc: _Acc, group: list[_Cls]) -> None:
    spent = [_MEMBER_PROBE_STEPS]
    for m in _BRACE_TYPE.finditer(text):
        kind, name, clause = m.group(1), m.group(2), m.group(3) or ""
        extends, implements = _clause_bases(clause)
        _record(acc, group, _Cls(name, tuple(extends + implements), tuple(extends), _has_members(text, m.end() - 1, spent)))
        if kind == "enum" and _STATUS_NAME.search(name) and _count_members(text, m.end() - 1) >= MIN_ENUM_MEMBERS:
            acc.status_enums += 1


def _scan_jvm(rel: str, text: str, acc: _Acc) -> None:
    acc.code_routes += len(_SPRING_ROUTE.findall(text))
    for m in _SPRING_REQUEST.finditer(text):
        if _request_mapping_is_route(text, m.start()):
            acc.code_routes += 1
    acc.orm_models += len(_ENTITY.findall(text))
    if rel.endswith(".java"):
        _brace_types(text, acc, acc.jvm_classes)


def _scan_js(rel: str, text: str, acc: _Acc) -> None:
    acc.code_routes += len(_JS_ROUTE.findall(text))
    acc.orm_models += len(_ENTITY.findall(text))
    if "aws-cdk-lib" in text or "@aws-cdk/" in text:
        acc.cdk_stacks += len(_CDK_TS.findall(text))
    _brace_types(text, acc, acc.js_classes)


def _openapi_yaml_operations(text: str) -> int:
    """Operations (path x method) of an OpenAPI YAML file, by indentation. 0 if the file has no ``paths:`` block."""
    in_paths = False
    path_indent = -1
    method_indent: int | None = None
    ops = 0
    for line in text.split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            in_paths = line.startswith("paths:")
            path_indent = -1
            method_indent = None
            continue
        if not in_paths:
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        pm = _YAML_PATH_KEY.match(line)
        if pm and (path_indent < 0 or indent == path_indent):
            path_indent = indent
            method_indent = None
            continue
        if path_indent < 0 or indent <= path_indent:
            continue
        mm = _YAML_METHOD_KEY.match(line)
        if method_indent is None:
            method_indent = indent
        if mm and indent == method_indent:
            ops += 1
    return ops


def _openapi_json_operations(obj: object) -> int:
    if not isinstance(obj, dict):
        return 0
    paths = obj.get("paths")
    if not isinstance(paths, dict):
        return 0
    ops = 0
    for item in paths.values():
        if isinstance(item, dict):
            ops += sum(1 for k in item if isinstance(k, str) and k.lower() in _HTTP_METHODS)
    return ops


def _scan_manifest(rel: str, text: str, acc: _Acc) -> None:
    base = rel.rsplit("/", 1)[-1]
    ext = _ext(rel)
    if base == "package.json":
        acc.package_json_dirs.add(posixpath.dirname(rel))
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            return
        ws = obj.get("workspaces") if isinstance(obj, dict) else None
        if isinstance(ws, dict):
            ws = ws.get("packages")
        if isinstance(ws, list):
            root = posixpath.dirname(rel)
            for pat in ws[:200]:
                if isinstance(pat, str) and pat and ".." not in pat.split("/") and not pat.startswith("/") and not pat.startswith("!"):
                    acc.workspace_patterns.append(posixpath.normpath(posixpath.join(root, pat[2:] if pat.startswith("./") else pat)))
        return
    if ext == "json":
        try:
            obj = json.loads(text)
        except (ValueError, RecursionError):
            return
        if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj):
            acc.openapi_ops += _openapi_json_operations(obj)
    elif _OPENAPI_YAML_ROOT.search(text):
        acc.openapi_ops += _openapi_yaml_operations(text)
    elif _K8S_API.search(text) and _K8S_KIND.search(text):
        acc.k8s_manifests += 1


def _scan_file(rel: str, text: str, acc: _Acc) -> None:
    ext = _ext(rel)
    if ext in _PY:
        _scan_python(rel, text, acc)
    elif ext in _JVM:
        _scan_jvm(rel, text, acc)
    elif ext in _JS:
        _scan_js(rel, text, acc)
    elif ext == "sql":
        acc.ddl_tables += len(_SQL_CREATE.findall(text))
    elif ext == "prisma":
        acc.orm_models += len(_PRISMA_MODEL.findall(text))
    elif ext in _YAML or ext == "json":
        _scan_manifest(rel, text, acc)


def _wants_read(rel: str) -> bool:
    ext = _ext(rel)
    if ext in _PY or ext in _JVM or ext in _JS or ext in _YAML or ext in ("sql", "prisma"):
        return True
    base = rel.rsplit("/", 1)[-1]
    return ext == "json" and (base == "package.json" or bool(_OPENAPI_JSON_NAME.match(base)))


# ── the scan ─────────────────────────────────────────────────────────────────────────────────────────────────
def scan(source: Listing, budget: Budget, exclude_prefix: str | None = None) -> Surface:
    """Count the signals of ``source``. Reads text files, never runs them. Raises OverLimit, BudgetExceeded."""
    acc = _Acc()
    todo: list[str] = []
    total = 0
    for rel in sorted(source.files):
        if _in_non_system_dir(rel) or is_binary_name(rel):
            continue
        if exclude_prefix and (rel == exclude_prefix or rel.startswith(exclude_prefix + "/")):
            continue
        base = rel.rsplit("/", 1)[-1]
        ext = _ext(rel)
        if _DOCKERFILE.match(base):
            acc.dockerfiles += 1
        elif _COMPOSE.match(base):
            acc.compose_files += 1
        elif ext == "tf":
            acc.terraform_files += 1
        if base == "__init__.py" and "/" in rel:
            acc.py_package_dirs.add(posixpath.dirname(rel))
        if ext == "java" and not _is_test_file(rel):
            acc.java_dirs.add(posixpath.dirname(rel))
        if not _wants_read(rel) or _is_test_file(rel):
            continue
        size = source.files[rel]
        if size > MAX_FILE_BYTES:
            acc.skipped_large += 1
            continue
        total += size
        if total > MAX_TOTAL_BYTES:
            raise OverLimit
        todo.append(rel)
    for rel in todo:
        budget.check()
        data = read_regular(source.root, rel, MAX_FILE_BYTES)
        if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
            continue
        acc.files_read += 1
        _scan_file(rel, data.decode("utf-8", errors="replace"), acc)
    return _finish(acc)


def _propagate(classes: Sequence[_Cls], start: set[str]) -> set[str]:
    """``start`` plus every class that extends (through any number of project classes) a class already in the set."""
    subs: dict[str, list[str]] = {}
    for c in classes:
        for b in c.extends:
            subs.setdefault(b, []).append(c.name)
    out = set(start)
    todo = list(start)
    while todo:
        for sub in subs.get(todo.pop(), ()):
            if sub not in out:
                out.add(sub)
                todo.append(sub)
    return out


def _python_exceptions(classes: Sequence[_Cls]) -> set[str]:
    """Names of project classes that are exceptions: the base chain reaches a builtin exception name, or it leaves the
    project (an external base) and the class's own name ends in Error, Exception or Warning."""
    names = {c.name for c in classes}
    leaves = _propagate(classes, {c.name for c in classes if any(b not in names for b in c.bases)})
    direct = {c.name for c in classes
              if any(b in _PY_BUILTIN_EXCEPTIONS for b in c.bases)
              or (c.name.endswith(_EXCEPTION_SUFFIXES) and c.name in leaves)}
    return _propagate(classes, direct)


def _jvm_exceptions(classes: Sequence[_Cls]) -> set[str]:
    """A class that extends a name ending in Exception or Error (or Throwable), or a project class that does."""
    return _propagate(classes, {c.name for c in classes
                                if any(b.endswith(_JVM_EXCEPTION_SUFFIXES) or b == "Throwable" for b in c.extends)})


def _js_exceptions(classes: Sequence[_Cls]) -> set[str]:
    """A class that extends Error or a name ending in Error, or a project class that does."""
    return _propagate(classes, {c.name for c in classes if any(b.endswith("Error") for b in c.extends)})


def _inheritors(classes: Sequence[_Cls], exceptions: set[str]) -> int:
    """Classes that are not exceptions and have a base that is a project class with a body of its own."""
    names = {c.name for c in classes}
    real: dict[str, bool] = {}
    for c in classes:
        real[c.name] = real.get(c.name, False) or c.has_body
    return sum(1 for c in classes
               if c.name not in exceptions and any(b in names and b != c.name and real[b] for b in c.bases))


def _python_packages(dirs: set[str]) -> int:
    return sum(1 for d in dirs if posixpath.dirname(d) not in dirs and d != "")


def _java_packages(dirs: set[str]) -> int:
    if not dirs:
        return 0
    split = [d.split("/") if d else [] for d in dirs]
    common = split[0]
    for parts in split[1:]:
        n = 0
        while n < len(common) and n < len(parts) and common[n] == parts[n]:
            n += 1
        common = common[:n]
    depth = len(common)
    children = {parts[depth] for parts in split if len(parts) > depth}
    return len(children) + (1 if any(len(parts) == depth for parts in split) else 0)


def _workspace_packages(dirs: set[str], patterns: list[str]) -> int:
    found: set[str] = set()
    for pat in patterns:
        depth = pat.count("/")
        for d in dirs:
            if d and d.count("/") == depth and fnmatch.fnmatchcase(d, pat):
                found.add(d)
    return len(found)


def _finish(acc: _Acc) -> Surface:
    enums = acc.status_enums
    enum_names = {n for n, bases, _m in acc.py_enum_candidates if any(b in _PY_ENUM_BASES for b in bases)}
    project_enum_bases = {c.name for c in acc.py_classes if any(b in _PY_ENUM_BASES for b in c.bases)}
    for _ in range(3):                     # a project enum base (class Base(Enum)) makes its subclasses enums too
        project_enum_bases |= {c.name for c in acc.py_classes if any(b in project_enum_bases for b in c.bases)}
    for name, bases, members in acc.py_enum_candidates:
        if members >= MIN_ENUM_MEMBERS and (name in enum_names or any(b in project_enum_bases for b in bases)):
            enums += 1
    packages = (_python_packages(acc.py_package_dirs) + _java_packages(acc.java_dirs)
                + _workspace_packages(acc.package_json_dirs, acc.workspace_patterns))
    inheritors = (_inheritors(acc.py_classes, _python_exceptions(acc.py_classes))
                  + _inheritors(acc.jvm_classes, _jvm_exceptions(acc.jvm_classes))
                  + _inheritors(acc.js_classes, _js_exceptions(acc.js_classes)))
    return Surface(
        packages=packages, routes=max(acc.code_routes, acc.openapi_ops), routes_code=acc.code_routes,
        routes_openapi=acc.openapi_ops, cli_commands=acc.cli_commands, orm_models=acc.orm_models,
        ddl_tables=acc.ddl_tables, dockerfiles=acc.dockerfiles, compose_files=acc.compose_files,
        terraform_files=acc.terraform_files, k8s_manifests=acc.k8s_manifests, cdk_stacks=acc.cdk_stacks,
        inheriting_classes=inheritors, status_enums=enums, files_read=acc.files_read, skipped_large=acc.skipped_large,
        py_unparsed=acc.py_unparsed)
