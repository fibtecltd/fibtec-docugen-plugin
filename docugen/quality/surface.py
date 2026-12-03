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

ITEMS (slice 2b). The same scan also keeps, IN MEMORY ONLY and never in a result, the named things the recall checks
(B1, A4, B2) look for: routes (method + normalised path), command-line commands, configuration and environment keys,
public classes, and the lines of code of each top-level directory. The languages each kind covers are stated in
``Items``; a language that is not listed gives no item, never a guess. At most ``MAX_ITEMS_PER_KIND`` items of a kind are
kept; a kind that goes over it is marked in ``Items.over`` and the checks that need it are not_measured, never partial.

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
import tomllib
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
_GO = frozenset({"go"})

MAX_ITEMS_PER_KIND = 500       # items of one kind kept; over it the kind is marked and the checks that need it are not_measured
MAX_ROUTE_PREFIXES = 200       # router prefixes kept (they only widen how a documented path may match a route)
MAX_PATH_SEGMENTS = 64
CLASS_MIN_IMPORTERS = 3        # a Python class is an item only if it is imported by name from this many other source files
MAX_IMPORT_NAMES = 200_000     # distinct imported names (and class candidates) kept; over it the class kind is over the limit
ITEM_KINDS = ("route", "cli", "config", "class")
# Code that is weighed for B2 (lines of code per top-level directory). Markup, data and configuration are not code.
CODE_EXTENSIONS = frozenset((
    "py ts tsx js jsx mjs cjs mts cts vue svelte java kt kts scala groovy go rs rb php cs c h cc cpp cxx hpp hh swift dart "
    "lua pl pm sh bash zsh r jl ex exs erl hs ml clj elm").split())
# Variables every process has: reading one is not a setting of this system, so it is not an item (counted, not listed).
SYSTEM_ENV_NAMES = frozenset((
    "PATH HOME USER USERNAME LOGNAME PWD OLDPWD SHELL TERM LANG LANGUAGE LC_ALL LC_CTYPE TMPDIR TEMP TMP TZ HOSTNAME PYTHONPATH "
    "VIRTUAL_ENV CI NO_COLOR COLUMNS LINES NODE_ENV DEBUG_COLORS FORCE_COLOR").split())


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


# ── items: the named things of the surface (kept in memory, never in a result) ─────────────────────────────────────
@dataclass
class Item:
    """One thing the documents could name. ``files`` are the repository-relative files that DEFINE it (a route written in
    code and in a contract has both)."""

    kind: str                          # route | cli | config | class
    key: str                           # unique within its kind
    files: set[str]
    method: str = ""                   # route: GET, POST, ..., WS, or ANY
    path: str = ""                     # route: the normalised path; cli: the command words joined by a space
    names: set[str] = field(default_factory=set)    # config, class: the spellings a statement may use


class Items:
    """The items of a scan, by kind. Over ``MAX_ITEMS_PER_KIND`` a kind is marked in ``over`` and nothing more is kept for
    it: a partial list would be a wrong list, so the checks that need the kind do not run.

    Languages: ROUTES from Python (decorators and ``add_api_route``/``add_url_rule`` by ``ast``; a prefix given to the
    router in the same file is applied), an OpenAPI or Swagger file (its paths and operations exactly), Express/Fastify
    (``app.get('/x'``), Spring (``@GetMapping`` and friends, a class-level ``@RequestMapping`` as the prefix) and Go
    (``net/http``, chi, gin, echo, gorilla) by regular expression. COMMANDS from Python only: argparse ``add_parser`` (nested
    sub-commands, and a local helper that wraps ``add_parser``), click and typer. CONFIG from Python (``os.environ``,
    ``os.getenv``, ``env.get`` on a name ``env``/``environ``/``environment``, and the fields of a pydantic ``BaseSettings``),
    JavaScript and TypeScript (``process.env``, ``import.meta.env``), Java and Kotlin (``System.getenv``) and Go
    (``os.Getenv``). CLASSES: Python only, and only a public top-level class that other code imports by name (``from m import
    Name``, ``ast.ImportFrom``) in at least ``CLASS_MIN_IMPORTERS`` other source files of the system: a class nothing depends
    on is not part of the surface that documents must name. Java, TypeScript, JavaScript and Go classes are NOT items (the kind
    is then not_applicable for them, never guessed). Anything else (Rust, C#, Ruby, PHP, NestJS, Django URL files, routes written only in infrastructure
    code such as API Gateway or CDK) gives no item of that kind.
    """

    def __init__(self) -> None:
        self.by_kind: dict[str, dict[str, Item]] = {k: {} for k in ITEM_KINDS}
        self.over: set[str] = set()
        self.route_prefixes: set[str] = set()      # normalised, no trailing slash: where a router may be mounted
        self.route_keys: set[str] = set()          # "METHOD /path" of every route, also written without its same-file prefix
        self.prefix_unknown = False                # a router is mounted or created with a prefix that is not a string literal
        self.cli_files: set[str] = set()           # files that define a command-line program
        self.cli_programs: dict[str, set[str]] = {}    # a way to write the program on a command line -> its files
        self.system_env_skipped = 0

    def add(self, kind: str, key: str, rel: str, **attrs: object) -> Item | None:
        table = self.by_kind[kind]
        got = table.get(key)
        if got is not None:
            got.files.add(rel)
            return got
        if len(table) >= MAX_ITEMS_PER_KIND:
            self.over.add(kind)
            return None
        item = Item(kind, key, {rel})
        for name, val in attrs.items():
            setattr(item, name, val)
        table[key] = item
        return item

    def add_prefix(self, prefix: str) -> None:
        p = norm_route_path(prefix)
        if p is not None and p != "/" and len(self.route_prefixes) < MAX_ROUTE_PREFIXES:
            self.route_prefixes.add(p)

    def count(self, kind: str) -> int:
        return len(self.by_kind[kind])

    def total(self) -> int:
        return sum(len(t) for t in self.by_kind.values())


_PH_SEG = re.compile(r"^(?:\{[^{}/]{0,100}\}|<[^<>/]{0,100}>|:[A-Za-z_][\w-]{0,60}\??|\*[\w-]{0,60})$")
_PH_INLINE = re.compile(r"\{[^{}/]{0,100}\}|<[^<>/]{0,100}>")


def norm_route_path(path: str, *, caps_are_placeholders: bool = False) -> str | None:
    """The one spelling of a route path: a leading ``/``, no trailing one, no query or fragment, and every placeholder
    (``{id}``, ``:id``, ``<id>``, ``<int:id>``, ``*rest``, ``{proxy+}``) written ``{}``. None if it has more than
    ``MAX_PATH_SEGMENTS`` segments. ``caps_are_placeholders`` is for a path written in a document, where ``/sessions/ID`` is
    the author's placeholder (the same reading as ``tokens.fragments``)."""
    p = path.strip()
    for sep in ("?", "#"):
        cut = p.find(sep)
        if cut >= 0:
            p = p[:cut]
    segs = [seg for seg in p.split("/") if seg]
    if len(segs) > MAX_PATH_SEGMENTS:
        return None
    out: list[str] = []
    for seg in segs:
        if _PH_SEG.match(seg) or (caps_are_placeholders and len(seg) >= 2 and seg[0].isupper() and seg.isupper()
                                  and all(ch.isalnum() or ch == "_" for ch in seg)):
            out.append("{}")
        else:
            out.append(_PH_INLINE.sub("{}", seg))
    return "/" + "/".join(out)


def join_route(prefix: str, path: str) -> str | None:
    return norm_route_path(prefix.rstrip("/") + "/" + path.lstrip("/"))


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{2,63}$")


def _add_env(items: Items, rel: str, name: str, *, extra: str = "") -> None:
    if not _ENV_NAME.match(name):
        return
    if name in SYSTEM_ENV_NAMES:
        items.system_env_skipped += 1
        return
    it = items.add("config", name, rel)
    if it is not None:
        it.names.add(name)
        if extra:
            it.names.add(extra)


def _add_route(items: Items, rel: str, method: str, path: str, prefix: str = "") -> None:
    """A route under its full path, and also known by the path before the router's own prefix: a document may write either."""
    npath = join_route(prefix, path) if prefix else norm_route_path(path)
    if npath is None:
        return
    it = items.add("route", f"{method} {npath}", rel, method=method, path=npath)
    if it is None:
        return
    items.route_keys.add(f"{method} {npath}")
    if prefix:
        bare = norm_route_path(path)
        if bare is not None and bare != npath:
            it.names.add(bare)
            items.route_keys.add(f"{method} {bare}")


# ── Python items, by ast ─────────────────────────────────────────────────────────────────────────────────────
_PY_RECV = re.compile(
    r"^(?:app|api|bp|blueprint|router|routes?|[A-Za-z_]\w*_(?:app|api|bp|blueprint|router|routes?)"
    r"|[A-Za-z_]\w*(?:Router|App|Api|Blueprint))$")
_PY_VERBS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH", "head": "HEAD",
             "options": "OPTIONS", "websocket": "WS"}
_PY_ROUTER_FACTORIES = frozenset({"APIRouter", "Router", "Blueprint"})
_PY_ADD_ROUTE = frozenset({"add_api_route", "add_url_rule", "add_route"})
_PY_ENV_NAMES = frozenset({"env", "environ", "environment"})
_PARSER_FACTORY = re.compile(r"(?:^|[a-z_])(?:Argument)?Parser$")
_HELPER_MAX_LINES = 200


def _const_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _recv_name(func: ast.expr) -> str | None:
    """The name a method is called on: ``router`` in ``router.get`` and ``v1.router.get``; None for anything computed."""
    if isinstance(func, ast.Attribute):
        v = func.value
        if isinstance(v, ast.Name):
            return v.id
        if isinstance(v, ast.Attribute):
            return v.attr
    return None


def _kw(call: ast.Call, *names: str) -> ast.expr | None:
    for k in call.keywords:
        if k.arg in names:
            return k.value
    return None


def _first_str(call: ast.Call, *kwnames: str) -> str | None:
    if call.args:
        return _const_str(call.args[0])
    return _const_str(_kw(call, *kwnames))


def _methods_kw(call: ast.Call) -> list[str]:
    node = _kw(call, "methods")
    out: list[str] = []
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for el in node.elts[:16]:
            v = _const_str(el)
            if v and v.isalpha():
                out.append(v.upper())
    return out


def _dec_call(dec: ast.expr) -> ast.Call | None:
    return dec if isinstance(dec, ast.Call) else None


def _settings_fields(cls: ast.ClassDef) -> list[tuple[str, str]]:
    """(field name, environment name) of the fields of a pydantic settings class: the prefix of ``env_prefix`` is applied,
    and an ``alias``, ``validation_alias`` or ``env`` string given to ``Field`` replaces the name."""
    prefix = ""
    for st in cls.body[:200]:
        if isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "model_config" for t in st.targets):
            if isinstance(st.value, ast.Call):
                v = _const_str(_kw(st.value, "env_prefix"))
            elif isinstance(st.value, ast.Dict):
                v = next((_const_str(val) for key, val in zip(st.value.keys, st.value.values, strict=False)
                          if _const_str(key) == "env_prefix"), None)
            else:
                v = None
            prefix = v or prefix
        elif isinstance(st, ast.ClassDef) and st.name == "Config":
            for inner in st.body[:50]:
                if isinstance(inner, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "env_prefix" for t in inner.targets):
                    prefix = _const_str(inner.value) or prefix
    out: list[tuple[str, str]] = []
    for st in cls.body[:500]:
        if not (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name)):
            continue
        name = st.target.id
        if name.startswith("_") or name == "model_config":
            continue
        ann = st.annotation
        base = ann.value if isinstance(ann, ast.Subscript) else ann
        if (isinstance(base, ast.Name) and base.id == "ClassVar") or (isinstance(base, ast.Attribute) and base.attr == "ClassVar"):
            continue
        alias = None
        if isinstance(st.value, ast.Call) and _call_name(st.value.func) == "Field":
            alias = _const_str(_kw(st.value, "alias", "validation_alias", "env"))
        out.append((name, (alias or prefix + name).upper()))
    return out


def _py_items(rel: str, tree: ast.Module, acc: _Acc, *, click: bool) -> None:
    """Routes, commands, configuration keys, class candidates and imports of one parsed Python file. Never runs or imports it."""
    items = acc.items
    prog_literals = acc.prog_literals
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    calls: list[ast.Call] = []
    assigns: list[ast.Assign] = []
    subs: list[ast.Subscript] = []
    classes: list[ast.ClassDef] = []
    imports: list[ast.ImportFrom] = []
    for node in ast.walk(tree):                              # iterative: a deep tree cannot overflow the stack here
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(node)
        elif isinstance(node, ast.Call):
            calls.append(node)
        elif isinstance(node, ast.Assign):
            assigns.append(node)
        elif isinstance(node, ast.Subscript):
            subs.append(node)
        elif isinstance(node, ast.ClassDef):
            classes.append(node)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node)

    # routes ---------------------------------------------------------------------------------------------------
    prefix_of: dict[str, str] = {}
    for a in assigns:
        v = a.value
        if isinstance(v, ast.Call) and _call_name(v.func) in _PY_ROUTER_FACTORIES:
            node = _kw(v, "prefix", "url_prefix")
            pre = _const_str(node)
            if pre:
                for t in a.targets:
                    if isinstance(t, ast.Name):
                        prefix_of[t.id] = pre
            elif node is not None:
                items.prefix_unknown = True
    for c in calls:
        if isinstance(c.func, ast.Attribute) and c.func.attr in ("include_router", "register_blueprint"):
            node = _kw(c, "prefix", "url_prefix")
            pre = _const_str(node)
            if pre:
                items.add_prefix(pre)
            elif node is not None:
                items.prefix_unknown = True                  # ``prefix=settings.api_prefix``: the path is not known in full
    for fn in funcs:
        for dec in fn.decorator_list[:16]:
            call = _dec_call(dec)
            if call is None or not isinstance(call.func, ast.Attribute):
                continue
            attr = call.func.attr
            recv = _recv_name(call.func)
            if recv is None or not _PY_RECV.match(recv):
                continue
            path = _first_str(call, "path")
            if path is None or not (path == "" or path.startswith("/")):
                continue
            if attr in _PY_VERBS:
                methods = [_PY_VERBS[attr]]
            elif attr in ("route", "api_route"):
                methods = _methods_kw(call) or ["GET"]
            else:
                continue
            for m in methods[:16]:
                _add_route(items, rel, m, path or "/", prefix_of.get(recv, ""))
    for c in calls:
        if isinstance(c.func, ast.Attribute) and c.func.attr in _PY_ADD_ROUTE:
            path = _const_str(c.args[0]) if c.args else _const_str(_kw(c, "path", "rule"))
            recv = _recv_name(c.func)
            if path is not None and path.startswith("/"):
                for m in (_methods_kw(c) or ["GET"])[:16]:
                    _add_route(items, rel, m, path, prefix_of.get(recv or "", ""))

    # configuration keys ---------------------------------------------------------------------------------------
    for sub in subs:
        v = sub.value
        key = _const_str(sub.slice)
        if key is None or not isinstance(sub.ctx, ast.Load):
            continue
        is_environ = (isinstance(v, ast.Attribute) and v.attr == "environ") or (isinstance(v, ast.Name) and v.id == "environ")
        if is_environ:
            _add_env(items, rel, key)
    for c in calls:
        f = c.func
        key = _const_str(c.args[0]) if c.args else None
        if key is None:
            continue
        if isinstance(f, ast.Attribute) and f.attr == "get" and (
                (isinstance(f.value, ast.Attribute) and f.value.attr == "environ")
                or (isinstance(f.value, ast.Name) and f.value.id in _PY_ENV_NAMES)):
            _add_env(items, rel, key)
        elif (isinstance(f, ast.Attribute) and f.attr == "getenv" and isinstance(f.value, ast.Name) and f.value.id == "os") \
                or (isinstance(f, ast.Name) and f.id == "getenv"):
            _add_env(items, rel, key)
    settings: set[str] = set()
    for _ in range(3):                                       # a settings class of the project may extend another one
        settings |= {c.name for c in classes
                     if any(_ast_base_name(b) == "BaseSettings" or _ast_base_name(b) in settings for b in c.bases)}
    for c in classes:
        if c.name in settings:
            for fname, env in _settings_fields(c):
                _add_env(items, rel, env, extra=fname)

    # public classes: a top-level class of a public module is a candidate; it becomes an item only once every file has been
    # read and it is known how many other files import it by name (``_finalize_classes``)
    parts = rel.split("/")
    stems = parts[:-1] + [parts[-1].rpartition(".")[0]]
    if not any(seg.startswith("_") and seg not in ("__init__", "__main__") for seg in stems):
        for st in tree.body:
            if isinstance(st, ast.ClassDef) and not st.name.startswith("_"):
                if len(acc.py_class_candidates) >= MAX_IMPORT_NAMES:
                    acc.classes_over = True
                else:
                    acc.py_class_candidates.append((st.name, rel))
    for imp in imports:
        for alias in imp.names[:500]:
            got = acc.imported_by.get(alias.name)
            if got is None:
                if alias.name == "*":
                    continue
                if len(acc.imported_by) >= MAX_IMPORT_NAMES:
                    acc.classes_over = True
                    continue
                got = acc.imported_by[alias.name] = set()
            if len(got) <= CLASS_MIN_IMPORTERS:        # one more than needed: the defining file may be one of them
                got.add(rel)

    _py_commands(rel, funcs, calls, assigns, items, prog_literals, click=click)


def _cli_path(expr: ast.expr, paths: dict[str, tuple[str, ...]], depth: int = 0) -> tuple[str, ...] | None:
    """The command path an expression denotes when it is a parser or a sub-parsers object of a known path."""
    if depth > 8:
        return None
    if isinstance(expr, ast.Name):
        return paths.get(expr.id)
    if isinstance(expr, ast.Call):
        name = _call_name(expr.func)
        if isinstance(expr.func, ast.Attribute) and name == "add_subparsers":
            return _cli_path(expr.func.value, paths, depth + 1)
        if isinstance(expr.func, ast.Attribute) and name == "add_parser":
            base = _cli_path(expr.func.value, paths, depth + 1)
            cmd = _first_str(expr, "name")
            return base + (cmd,) if base is not None and cmd else None
        if name is not None and _PARSER_FACTORY.search(name):
            return ()
    return None


def _py_commands(rel: str, funcs: list[ast.FunctionDef | ast.AsyncFunctionDef], calls: list[ast.Call],
                 assigns: list[ast.Assign], items: Items, prog_literals: list[tuple[str, str]], *, click: bool) -> None:
    """argparse sub-commands (with their nesting), a local helper that wraps ``add_parser``, and click/typer commands."""
    helpers: dict[str, tuple[int, str]] = {}                  # helper name -> (index of the name parameter, parser it adds to)
    for fn in funcs:
        if (fn.end_lineno or fn.lineno) - fn.lineno > _HELPER_MAX_LINES:
            continue
        params = [a.arg for a in fn.args.args]
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_parser"
                    and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in params
                    and isinstance(node.func.value, ast.Name)):
                helpers[fn.name] = (params.index(node.args[0].id), node.func.value.id)
                break
    paths: dict[str, tuple[str, ...]] = {}
    events: list[tuple[int, int, int, ast.AST]] = []
    for a in assigns:
        events.append((a.lineno, a.col_offset, 1, a))
    for c in calls:
        events.append((c.lineno, c.col_offset, 0, c))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    found_cli = False
    for _ln, _col, _order, node in events:
        if isinstance(node, ast.Assign):
            got = _cli_path(node.value, paths)
            if got is None and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) \
                    and node.value.func.id in helpers and node.value.args:
                idx, recv = helpers[node.value.func.id]
                cmd = _const_str(node.value.args[idx]) if idx < len(node.value.args) else None
                got = paths.get(recv, ()) + (cmd,) if cmd else None
            if got is not None:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        paths[t.id] = got
            continue
        call = node
        assert isinstance(call, ast.Call)
        name = _call_name(call.func)
        if name is not None and _PARSER_FACTORY.search(name):
            found_cli = True
            prog = _const_str(_kw(call, "prog"))
            if prog and len(prog) <= 80 and len(prog_literals) < 50:
                prog_literals.append((prog, rel))
        if isinstance(call.func, ast.Attribute) and name == "add_parser":
            cmd = _first_str(call, "name")
            if cmd:
                base = _cli_path(call.func.value, paths)
                if base is None and isinstance(call.func.value, ast.Name):
                    base = ()                               # a parameter: the commands of a function that is given the parser
                if base is not None:
                    words = base + (cmd,)
                    items.add("cli", f"{' '.join(words)}@{rel}", rel, path=" ".join(words))
                    found_cli = True
        elif isinstance(call.func, ast.Name) and call.func.id in helpers and call.args:
            idx, recv = helpers[call.func.id]
            cmd = _const_str(call.args[idx]) if idx < len(call.args) else None
            if cmd:
                words = paths.get(recv, ()) + (cmd,)
                items.add("cli", f"{' '.join(words)}@{rel}", rel, path=" ".join(words))
                found_cli = True
    # click and typer: ``@group.command()``, ``@click.command(name="x")``, ``@app.command("x")``; only in a file that imports one
    for fn in funcs if click else ():
        for dec in fn.decorator_list[:16]:
            target = dec.func if isinstance(dec, ast.Call) else dec
            if not (isinstance(target, ast.Attribute) and target.attr == "command"):
                continue
            cmd = (_first_str(dec, "name") if isinstance(dec, ast.Call) else None) or fn.name.replace("_", "-")
            items.add("cli", f"{cmd}@{rel}", rel, path=cmd)
            found_cli = True
    if found_cli:
        items.cli_files.add(rel)


# ── Express, Spring, Go and the other languages, by regular expression ────────────────────────────────────────
_JS_ROUTE_ITEM = re.compile(
    r"\b(?:app|router|server|fastify|[A-Za-z_$][\w$]{0,40}[Rr]outer|[A-Za-z_$][\w$]{0,40}[Aa]pp)"
    r"\.(get|post|put|delete|patch|head|options|all)\([ \t]*[\"'`](/[^\"'`\n$]{0,200})[\"'`]")
_JS_USE_PREFIX = re.compile(r"\.use\([ \t]*[\"'`](/[^\"'`\n$]{0,200})[\"'`][ \t]*,")
_JS_ENV = re.compile(
    r"\bprocess\.env\.([A-Za-z_][A-Za-z0-9_]{2,63})\b|\bprocess\.env\[[ \t]*[\"']([A-Za-z_][A-Za-z0-9_]{2,63})[\"'][ \t]*\]"
    r"|\bimport\.meta\.env\.([A-Za-z_][A-Za-z0-9_]{2,63})\b")
_JAVA_ENV = re.compile(r"\bSystem\.getenv\([ \t]*\"([A-Za-z_][A-Za-z0-9_]{2,63})\"[ \t]*\)")
_GO_ENV = re.compile(r"\bos\.(?:Getenv|LookupEnv)\([ \t]*\"([A-Za-z_][A-Za-z0-9_]{2,63})\"[ \t]*\)")
_GO_VERB_ROUTE = re.compile(
    r"\.(Get|Post|Put|Delete|Patch|Head|Options|GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\([ \t]*\"(/[^\"\\\n]{0,200})\"")
_GO_HANDLE = re.compile(
    r"\b(?:Handle|HandleFunc)\([ \t]*\"(?:(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)[ \t]+)?(/[^\"\\\n]{0,200})\"([^\n]{0,200})")
_GO_METHODS = re.compile(r"\.Methods\([ \t]*\"([A-Z]{3,7})\"")
_GO_PREFIX = re.compile(r"\.(?:Group|Route|Mount|PathPrefix)\([ \t]*\"(/[^\"\\\n]{0,200})\"")
_SPRING_MAPPING = re.compile(r"^[ \t]*@(Get|Post|Put|Delete|Patch|Request)Mapping\b(?:[ \t]*\(([^()]{0,400})\))?", re.M)
_OPEN_PAREN = re.compile(r"[ \t]*\(")
_SPRING_PATH_FIRST = re.compile(r"[ \t\r\n]*(?:(?:value|path)[ \t]*=[ \t]*)?(\{[^}]{0,400}\}|\"[^\"]{0,200}\")")
_SPRING_PATH_NAMED = re.compile(r"\b(?:value|path)[ \t]*=[ \t]*(\{[^}]{0,400}\}|\"[^\"]{0,200}\")")
_SPRING_LITERAL = re.compile(r"\"([^\"]{0,200})\"")
_SPRING_REQUEST_METHOD = re.compile(r"RequestMethod\.([A-Z]{3,7})")
_CLASS_AFTER = re.compile(
    r"(?:[ \t\r\n]*@[\w.]{1,60}(?:[ \t]*\([^()]{0,300}\))?){0,8}[ \t\r\n]*"
    r"(?:(?:public|protected|private|static|final|abstract|sealed|open|data)[ \t]+)*(?:class|interface|object)\b")
_HTTP_UPPER = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"})


def _spring_items(rel: str, text: str, items: Items) -> None:
    prefix = ""
    for m in _SPRING_MAPPING.finditer(text):
        kind, args = m.group(1), m.group(2) or ""
        if m.group(2) is None and _OPEN_PAREN.match(text, m.end(), m.end() + 20):
            continue                          # arguments that hold a parenthesis are not read: the path would be a guess
        pm = _SPRING_PATH_FIRST.match(args) or _SPRING_PATH_NAMED.search(args)
        paths = _SPRING_LITERAL.findall(pm.group(1)) if pm else []
        if kind == "Request" and _CLASS_AFTER.match(text, m.end(), min(len(text), m.end() + 600)):
            if paths:
                prefix = paths[0]
            continue
        if kind == "Request":
            methods = _SPRING_REQUEST_METHOD.findall(args) or ["ANY"]
        else:
            methods = [kind.upper()]
        for mth in methods[:8]:
            for p in (paths or [""])[:8]:
                _add_route(items, rel, mth, "/" + p.lstrip("/") if p else "/", prefix)


def _go_items(rel: str, text: str, items: Items) -> None:
    for m in _GO_VERB_ROUTE.finditer(text):
        _add_route(items, rel, m.group(1).upper(), m.group(2))
    for m in _GO_HANDLE.finditer(text):
        method = m.group(1)
        if not method:
            mm = _GO_METHODS.search(m.group(3))
            method = mm.group(1) if mm and mm.group(1) in _HTTP_UPPER else "ANY"
        _add_route(items, rel, method, m.group(2))
    for m in _GO_PREFIX.finditer(text):
        items.add_prefix(m.group(1))
    for m in _GO_ENV.finditer(text):
        _add_env(items, rel, m.group(1))


def _js_items(rel: str, text: str, items: Items) -> None:
    for m in _JS_ROUTE_ITEM.finditer(text):
        verb = m.group(1)
        _add_route(items, rel, "ANY" if verb == "all" else verb.upper(), m.group(2))
    for m in _JS_USE_PREFIX.finditer(text):
        items.add_prefix(m.group(1))
    for m in _JS_ENV.finditer(text):
        _add_env(items, rel, m.group(1) or m.group(2) or m.group(3))


def _java_items(rel: str, text: str, items: Items) -> None:
    _spring_items(rel, text, items)
    for m in _JAVA_ENV.finditer(text):
        _add_env(items, rel, m.group(1))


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
    items: Items = field(default_factory=Items)
    loc: dict[str, int] = field(default_factory=dict)          # top-level directory -> lines of code
    loc_over: bool = False                                     # more code to count than the limit allows
    loc_skipped_large: int = 0
    py_class_candidates: list[tuple[str, str]] = field(default_factory=list)    # (name, file) of a public top-level class
    imported_by: dict[str, set[str]] = field(default_factory=dict)         # imported name -> files (at most MIN + 1 of them)
    classes_over: bool = False                                             # more candidates or imported names than are kept
    prog_literals: list[tuple[str, str]] = field(default_factory=list)     # (prog= string, file) of an ArgumentParser
    console_scripts: dict[str, str] = field(default_factory=dict)          # script name -> "module:function" of a pyproject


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
    return (base.startswith("test_") or base.endswith(("_test.py", "_test.go")) or base == "conftest.py" or ".test." in base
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
    tree = _py_parse(text)
    if tree is None:
        if "class" in text:
            acc.py_unparsed += 1
        return
    _py_items(rel, tree, acc, click=bool(_PY_CLICK_IMPORT.search(text)))
    if "class" not in text:
        return
    for node in ast.walk(tree):                        # iterative: a deep tree cannot overflow the stack here
        if not isinstance(node, ast.ClassDef):
            continue
        bases = tuple(b for b in (_ast_base_name(e) for e in node.bases) if b)
        _record(acc, acc.py_classes, _Cls(node.name, bases, bases, _py_body_has_member(node.body)))
        if _STATUS_NAME.search(node.name) and bases:
            acc.py_enum_candidates.append((node.name, list(bases), _py_enum_members(node.body)))


def _request_mapping_is_route(text: str, match_start: int) -> bool:
    """``@RequestMapping`` on a class (or interface) is a prefix, not a route; anywhere else it is one.

    One bounded regular expression: the annotation's arguments (no parenthesis inside them, at most 400 characters), then up
    to eight more annotations, then the class head. A scan that walked the parentheses of each annotation was quadratic on a
    file of ``@RequestMapping(`` that never close (4.5 s for 50,000 lines); an annotation whose arguments hold a parenthesis
    is now read as having arguments it did not close, and its target is read from there."""
    m = _SPRING_MAPPING.match(text, match_start)
    end = m.end() if m else match_start
    return _CLASS_AFTER.match(text, end, min(len(text), end + 600)) is None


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
    _java_items(rel, text, acc.items)
    acc.code_routes += len(_SPRING_ROUTE.findall(text))
    for m in _SPRING_REQUEST.finditer(text):
        if _request_mapping_is_route(text, m.start()):
            acc.code_routes += 1
    acc.orm_models += len(_ENTITY.findall(text))
    if rel.endswith(".java"):
        _brace_types(text, acc, acc.jvm_classes)


def _scan_js(rel: str, text: str, acc: _Acc) -> None:
    _js_items(rel, text, acc.items)
    acc.code_routes += len(_JS_ROUTE.findall(text))
    acc.orm_models += len(_ENTITY.findall(text))
    if "aws-cdk-lib" in text or "@aws-cdk/" in text:
        acc.cdk_stacks += len(_CDK_TS.findall(text))
    _brace_types(text, acc, acc.js_classes)


_YAML_SERVER_URL = re.compile(r"^[ \t]*-?[ \t]*url:[ \t]*[\"']?([^\s\"']{1,300})")
_YAML_BASE_PATH = re.compile(r"^basePath:[ \t]*[\"']?(/[^\s\"']{0,200})", re.M)
_URL_PATH = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]{0,20}://[^/\s]{0,200})?(/[^\s?#]{0,200})")


def _openapi_yaml_pairs(text: str) -> list[tuple[str, str]]:
    """(METHOD, path) of every operation of an OpenAPI YAML file, by indentation. Empty if it has no ``paths:`` block."""
    in_paths = False
    path_indent = -1
    method_indent: int | None = None
    current = ""
    pairs: list[tuple[str, str]] = []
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
            current = pm.group(2)
            continue
        if path_indent < 0 or indent <= path_indent:
            continue
        mm = _YAML_METHOD_KEY.match(line)
        if method_indent is None:
            method_indent = indent
        if mm and indent == method_indent:
            pairs.append((mm.group(0).strip().rstrip(":").strip().upper(), current))
    return pairs


def _openapi_yaml_operations(text: str) -> int:
    """Operations (path x method) of an OpenAPI YAML file. 0 if the file has no ``paths:`` block."""
    return len(_openapi_yaml_pairs(text))


def _openapi_json_pairs(obj: object) -> list[tuple[str, str]]:
    if not isinstance(obj, dict):
        return []
    paths = obj.get("paths")
    if not isinstance(paths, dict):
        return []
    pairs: list[tuple[str, str]] = []
    for path, item in paths.items():
        if isinstance(item, dict) and isinstance(path, str):
            pairs.extend((k.upper(), path) for k in item if isinstance(k, str) and k.lower() in _HTTP_METHODS)
    return pairs


def _openapi_json_operations(obj: object) -> int:
    return len(_openapi_json_pairs(obj))


def _openapi_prefixes_yaml(text: str, items: Items) -> None:
    """The base path of an OpenAPI file's ``servers`` (or Swagger ``basePath``): where the contract's paths are mounted."""
    for m in _YAML_BASE_PATH.finditer(text):
        items.add_prefix(m.group(1))
    in_servers = False
    for line in text.split("\n")[:2000]:
        if line.startswith("servers:"):
            in_servers = True
            continue
        if in_servers and line and not line[0].isspace():
            break
        if in_servers:
            um = _YAML_SERVER_URL.match(line)
            pm = _URL_PATH.match(um.group(1)) if um else None
            if pm:
                items.add_prefix(pm.group(1))


def _openapi_items(rel: str, pairs: list[tuple[str, str]], items: Items) -> None:
    for method, path in pairs:
        npath = norm_route_path(path)
        if npath is not None and items.add("route", f"{method} {npath}", rel, method=method, path=npath) is not None:
            items.route_keys.add(f"{method} {npath}")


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
            pairs = _openapi_json_pairs(obj)
            acc.openapi_ops += len(pairs)
            _openapi_items(rel, pairs, acc.items)
            servers = obj.get("servers")
            for srv in servers[:20] if isinstance(servers, list) else ():
                url = srv.get("url") if isinstance(srv, dict) else None
                pm = _URL_PATH.match(url) if isinstance(url, str) else None
                if pm:
                    acc.items.add_prefix(pm.group(1))
            if isinstance(obj.get("basePath"), str):
                acc.items.add_prefix(obj["basePath"])
    elif _OPENAPI_YAML_ROOT.search(text):
        pairs = _openapi_yaml_pairs(text)
        acc.openapi_ops += len(pairs)
        _openapi_items(rel, pairs, acc.items)
        _openapi_prefixes_yaml(text, acc.items)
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
    elif ext in _GO:
        _go_items(rel, text, acc.items)
    elif ext == "sql":
        acc.ddl_tables += len(_SQL_CREATE.findall(text))
    elif ext == "prisma":
        acc.orm_models += len(_PRISMA_MODEL.findall(text))
    elif ext in _YAML or ext == "json":
        _scan_manifest(rel, text, acc)
    elif rel.rsplit("/", 1)[-1] == "pyproject.toml":
        _scan_pyproject(text, acc)


def _scan_pyproject(text: str, acc: _Acc) -> None:
    """The console scripts of a ``pyproject.toml`` (``[project.scripts]``, ``[tool.poetry.scripts]``): the name a command line
    starts with, and the module that defines it. A file that is not valid TOML gives none."""
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return
    tables: list[object] = []
    proj = doc.get("project")
    tables.append(proj.get("scripts") if isinstance(proj, dict) else None)
    tool = doc.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    tables.append(poetry.get("scripts") if isinstance(poetry, dict) else None)
    for table in tables:
        if isinstance(table, dict):
            for name, target in list(table.items())[:200]:
                if isinstance(name, str) and isinstance(target, str) and len(name) <= 80 and len(acc.console_scripts) < 200:
                    acc.console_scripts[name] = target.split(":", 1)[0].strip()


def _wants_read(rel: str) -> bool:
    ext = _ext(rel)
    if ext in _PY or ext in _JVM or ext in _JS or ext in _GO or ext in _YAML or ext in ("sql", "prisma"):
        return True
    base = rel.rsplit("/", 1)[-1]
    return (ext == "json" and (base == "package.json" or bool(_OPENAPI_JSON_NAME.match(base)))) or base == "pyproject.toml"


# ── the scan ─────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Scan:
    """What one pass over the source found: the counts B3 needs, the named items B1 and A4 need, the lines of code per
    top-level directory B2 needs. Items and directory names are kept in memory and never go into a result."""

    surface: Surface
    items: Items
    modules: dict[str, int]
    modules_over_limit: bool = False
    modules_skipped_large: int = 0


def scan(source: Listing, budget: Budget, exclude_prefix: str | None = None) -> Surface:
    """Count the signals of ``source``. Reads text files, never runs them. Raises OverLimit, BudgetExceeded."""
    return scan_all(source, budget, exclude_prefix).surface


def _top_dir(rel: str) -> str | None:
    """The top-level directory of a file that B2 weighs, or None (a file at the root, a hidden directory)."""
    if "/" not in rel:
        return None
    top = rel.split("/", 1)[0]
    return None if top.startswith(".") else top


def _loc(data: bytes) -> int:
    """Lines of code of a file: its non-blank lines."""
    return sum(1 for line in data.split(b"\n") if line.strip())


def scan_all(source: Listing, budget: Budget, exclude_prefix: str | None = None) -> Scan:
    """``scan`` plus the items and the lines of code per top-level directory. Raises OverLimit, BudgetExceeded."""
    acc = _Acc()
    todo: list[str] = []
    loc_only: list[str] = []
    total = 0
    loc_total = 0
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
        if _is_test_file(rel):
            continue
        size = source.files[rel]
        wants = _wants_read(rel)
        code = ext in CODE_EXTENSIONS and _top_dir(rel) is not None
        if not wants and not code:
            continue
        if size > MAX_FILE_BYTES:
            if wants:
                acc.skipped_large += 1
            else:
                acc.loc_skipped_large += 1
            continue
        if wants:
            total += size
            if total > MAX_TOTAL_BYTES:
                raise OverLimit
            todo.append(rel)
        elif not acc.loc_over:
            loc_total += size                   # code that is only weighed, in a language no item is read from
            if loc_total > MAX_TOTAL_BYTES:
                acc.loc_over = True             # B2 is not_measured; B3 and the items go on
                loc_only.clear()
            else:
                loc_only.append(rel)
    for rel in todo:
        budget.check()
        data = read_regular(source.root, rel, MAX_FILE_BYTES)
        if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
            continue
        acc.files_read += 1
        _scan_file(rel, data.decode("utf-8", errors="replace"), acc)
        top = _top_dir(rel)
        if top is not None and _ext(rel) in CODE_EXTENSIONS:
            acc.loc[top] = acc.loc.get(top, 0) + _loc(data)
    if not acc.loc_over:
        for rel in loc_only:
            budget.check()
            data = read_regular(source.root, rel, MAX_FILE_BYTES)
            if data is None or len(data) > MAX_FILE_BYTES or looks_binary(data):
                continue
            top = _top_dir(rel)
            if top is not None:
                acc.loc[top] = acc.loc.get(top, 0) + _loc(data)
    surface = _finish(acc)
    _finalize_classes(acc)
    _resolve_programs(acc)
    modules = {d: n for d, n in sorted(acc.loc.items()) if n > 0}
    return Scan(surface, acc.items, modules, acc.loc_over or len(modules) > MAX_ITEMS_PER_KIND, acc.loc_skipped_large)


def _finalize_classes(acc: _Acc) -> None:
    """The class items: the public top-level classes of Python that at least ``CLASS_MIN_IMPORTERS`` OTHER files of the
    system import by name. Matched by the simple name, so two classes of one name in two files are both taken when the name
    is imported often enough (a limit). A table of names or candidates that outgrew its limit makes the whole kind over."""
    items = acc.items
    if acc.classes_over:
        items.over.add("class")
        return
    for name, rel in acc.py_class_candidates:
        if len(acc.imported_by.get(name, set()) - {rel}) >= CLASS_MIN_IMPORTERS:
            it = items.add("class", f"{name}@{rel}", rel)
            if it is not None:
                it.names.add(name)


def _resolve_programs(acc: _Acc) -> None:
    """The ways a command line can name each command-line program: its file (name, path, dotted module), a ``prog=`` string,
    and the console scripts of a ``pyproject.toml`` whose module is one of the files."""
    items = acc.items
    progs = items.cli_programs

    def add(token: str, rel: str) -> None:
        if token:
            progs.setdefault(token, set()).add(rel)

    dotted: dict[str, str] = {}
    for rel in sorted(items.cli_files):
        base = rel.rsplit("/", 1)[-1]
        stem = rel[:-3] if rel.endswith(".py") else rel
        add(base, rel)
        add(rel, rel)
        if rel.endswith(".py"):
            mod = stem.replace("/", ".")
            if base == "__main__.py":
                mod = mod[: -len(".__main__")]
                add(f"{mod}.__main__", rel)
            if mod:
                add(mod, rel)
                dotted[mod] = rel
                parts = mod.split(".")
                for i in range(1, len(parts) - 1):         # a module run from a source root: ``pkg.cli`` for ``src/pkg/cli.py``
                    add(".".join(parts[i:]), rel)
    for prog, rel in acc.prog_literals:
        if rel in items.cli_files:
            add(prog, rel)
    for name, module in sorted(acc.console_scripts.items()):
        for mod, rel in dotted.items():
            if mod == module or mod.endswith("." + module):
                add(name, rel)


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
