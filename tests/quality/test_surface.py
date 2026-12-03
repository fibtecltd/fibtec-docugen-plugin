"""B3's signals: counts of what the source holds, read as text. Each signal is tested where it is present and where a
look-alike must not count, on the three fixture repositories and on small trees, and under hostile input."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from docugen.quality import surface as S
from docugen.quality.fs import Budget, OverLimit, list_tree
from docugen.quality.surface import Surface, required_diagrams
from tests.quality.util import REPO, write_tree

FIXTURES = REPO / "tests" / "fixtures" / "repos"


def scan_dir(root: Path, exclude: str | None = None) -> Surface:
    b = Budget()
    return S.scan(list_tree(str(root), b), b, exclude)


def scan(tmp_path: Path, files: dict[str, str]) -> Surface:
    return scan_dir(write_tree(tmp_path / "src", files))


def only(s: Surface, **expected: int) -> None:
    """Every signal not named is 0."""
    got = s.signals()
    want = {k: 0 for k in got} | expected
    assert got == want


# ── the three fixture repositories ───────────────────────────────────────────────────────────────────────────
def test_python_fixture() -> None:
    s = scan_dir(FIXTURES / "python")
    # the three models inherit from ``Base(DeclarativeBase)``, whose body is a docstring: a marker, so no class diagram
    only(s, packages=1, routes=2, routes_code=2, routes_openapi=2, orm_models=3, ddl_tables=3, dockerfiles=1,
         compose_files=1, terraform_files=1, inheriting_classes=0, status_enums=1)
    assert required_diagrams(s) == ("er", "deployment", "state")


def test_java_fixture() -> None:
    s = scan_dir(FIXTURES / "java")
    only(s, packages=1, routes=2, routes_code=2, inheriting_classes=1, status_enums=1)
    assert required_diagrams(s) == ("state",)


def test_typescript_fixture() -> None:
    s = scan_dir(FIXTURES / "typescript")
    only(s, routes=2, routes_code=2, inheriting_classes=1, status_enums=1)
    assert required_diagrams(s) == ("state",)


def test_a_surface_holds_only_integers_under_fixed_names() -> None:
    sig = scan_dir(FIXTURES / "python").signals()
    assert all(isinstance(v, int) and not isinstance(v, bool) for v in sig.values())
    assert list(sig) == ["packages", "routes", "routes_code", "routes_openapi", "cli_commands", "orm_models", "ddl_tables",
                         "dockerfiles", "compose_files", "terraform_files", "k8s_manifests", "cdk_stacks",
                         "inheriting_classes", "status_enums"]


def test_the_same_tree_gives_the_same_surface() -> None:
    assert scan_dir(FIXTURES / "python") == scan_dir(FIXTURES / "python")


# ── required diagrams: each threshold at its boundary ────────────────────────────────────────────────────────
@pytest.mark.parametrize("kw, expected", [
    ({}, ()),
    ({"packages": 1}, ()),
    ({"packages": 2}, ("component",)),
    ({"routes": 2}, ()),
    ({"routes": 3}, ("sequence",)),
    ({"cli_commands": 1}, ("sequence",)),
    ({"orm_models": 1}, ("er",)),
    ({"ddl_tables": 1}, ("er",)),
    ({"dockerfiles": 1}, ("deployment",)),
    ({"compose_files": 1}, ("deployment",)),
    ({"terraform_files": 1}, ("deployment",)),
    ({"k8s_manifests": 1}, ("deployment",)),
    ({"cdk_stacks": 1}, ("deployment",)),
    ({"inheriting_classes": 2}, ()),
    ({"inheriting_classes": 3}, ("class",)),
    ({"status_enums": 1}, ("state",)),
    ({"packages": 5, "routes": 9, "orm_models": 2, "dockerfiles": 1, "inheriting_classes": 4, "status_enums": 2},
     ("component", "sequence", "er", "deployment", "class", "state")),
])
def test_required_diagrams(kw: dict[str, int], expected: tuple[str, ...]) -> None:
    assert required_diagrams(Surface(**kw)) == expected


def test_activity_and_use_case_are_never_required() -> None:
    everything = Surface(packages=9, routes=9, cli_commands=9, orm_models=9, ddl_tables=9, dockerfiles=9, inheriting_classes=9,
                         status_enums=9)
    assert set(required_diagrams(everything)) <= set(S.REQUIRABLE)
    assert "activity" not in S.REQUIRABLE and "use_case" not in S.REQUIRABLE


def test_routes_are_the_larger_of_code_and_contract_never_the_sum(tmp_path: Path) -> None:
    s = scan(tmp_path, {
        "api.py": '@app.get("/a")\ndef a(): ...\n@app.get("/b")\ndef b(): ...\n',
        "openapi.yaml": "openapi: 3.0.0\npaths:\n  /a:\n    get: {}\n  /b:\n    get: {}\n  /c:\n    post: {}\n"})
    assert (s.routes_code, s.routes_openapi, s.routes) == (2, 3, 3)
    t = scan(tmp_path / "two", {"api.py": "".join(f'@app.get("/r{i}")\ndef r{i}(): ...\n' for i in range(5)),
                                "openapi.yaml": "openapi: 3.0.0\npaths:\n  /a:\n    get: {}\n"})
    assert (t.routes_code, t.routes_openapi, t.routes) == (5, 1, 5)


# ── packages ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_python_packages_count_only_top_level_ones(tmp_path: Path) -> None:
    s = scan(tmp_path, {"alpha/__init__.py": "", "alpha/sub/__init__.py": "", "alpha/sub/deep/__init__.py": "",
                        "beta/__init__.py": "", "loose/mod.py": "x = 1\n", "__init__.py": ""})
    assert s.packages == 2


def test_python_namespace_gap_makes_the_inner_package_top_level(tmp_path: Path) -> None:
    assert scan(tmp_path, {"src/pkg/__init__.py": "", "src/pkg/inner/__init__.py": ""}).packages == 1


def test_packages_in_tests_docs_and_examples_are_not_the_system(tmp_path: Path) -> None:
    s = scan(tmp_path, {"app/__init__.py": "", "tests/helpers/__init__.py": "", "docs/conf/__init__.py": "",
                        "examples/demo/__init__.py": "", "vendor/lib/__init__.py": ""})
    assert s.packages == 1


def test_npm_workspaces_count_matching_directories_with_a_package_json(tmp_path: Path) -> None:
    s = scan(tmp_path, {"package.json": '{"workspaces": ["packages/*"]}', "packages/a/package.json": "{}",
                        "packages/b/package.json": "{}", "packages/notes/readme.txt": "x", "tools/c/package.json": "{}"})
    assert s.packages == 2
    t = scan(tmp_path / "obj", {"package.json": '{"workspaces": {"packages": ["apps/*", "libs/*"]}}',
                                "apps/web/package.json": "{}", "libs/ui/package.json": "{}"})
    assert t.packages == 2
    assert scan(tmp_path / "none", {"package.json": '{"name": "x"}', "a/package.json": "{}"}).packages == 0
    assert scan(tmp_path / "bad", {"package.json": "{not json", "a/package.json": "{}"}).packages == 0


def test_workspace_patterns_cannot_leave_the_tree(tmp_path: Path) -> None:
    s = scan(tmp_path, {"package.json": '{"workspaces": ["../*", "/etc/*", "!x/*"]}', "x/package.json": "{}"})
    assert s.packages == 0


def test_java_packages(tmp_path: Path) -> None:
    one = scan(tmp_path / "one", {"src/main/java/com/acme/app/A.java": "class A {}\n"})
    assert one.packages == 1
    many = scan(tmp_path / "many", {"src/main/java/com/acme/App.java": "class App {}\n",
                                    "src/main/java/com/acme/web/W.java": "class W {}\n",
                                    "src/main/java/com/acme/web/dto/D.java": "class D {}\n",
                                    "src/main/java/com/acme/data/R.java": "class R {}\n"})
    assert many.packages == 3                    # the base package, web, data (web/dto is inside web)
    modules = scan(tmp_path / "mod", {"a/src/main/java/x/A.java": "class A {}\n", "b/src/main/java/y/B.java": "class B {}\n"})
    assert modules.packages == 2
    assert scan(tmp_path / "test", {"src/test/java/x/ATest.java": "class ATest {}\n"}).packages == 0


def test_java_package_names_are_not_repository_directories(tmp_path: Path) -> None:
    """``com/example/docs`` is a package name, not a docs folder: the Maven source root ends the directory-name rule."""
    s = scan(tmp_path, {"src/main/java/com/example/docs/A.java": "public class A {}\n"})
    assert s.packages == 1 and s.files_read == 1


# ── routes ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_python_route_decorators(tmp_path: Path) -> None:
    src = (
        '@app.get("/a")\n@router.post("")\n@api_router.put(\'/c\')\n@bp.route("/d", methods=["GET"])\n'
        '@v1_router.delete(path="/e")\n@router.websocket("/ws")\n@app.api_route(f"/f")\n'
    )
    assert scan(tmp_path, {"m.py": src}).routes_code == 7


def test_python_look_alikes_are_not_routes(tmp_path: Path) -> None:
    src = ('@mock.patch("x")\n@pytest.mark.get("/x")\n@app.get(PATH)\n@app.get(path_for("x"))\n@router.get\n'
           '# @app.get("/commented")\nx = client.get("/x")\n@staticmethod\n@app.on_event("startup")\n')
    assert scan(tmp_path, {"m.py": src}).routes_code == 0


def test_express_routes(tmp_path: Path) -> None:
    src = ("app.get('/a', h);\nrouter.post(\"/b\", h);\nuserRouter.put(`/c`, h);\nserver.delete('/d', h);\n"
           "fastify.patch('/e', h);\nmyApp.head('/f', h);\n")
    assert scan(tmp_path, {"r.ts": src}).routes_code == 6


def test_express_look_alikes_are_not_routes(tmp_path: Path) -> None:
    src = "app.get('title');\naxios.get('/x');\napi.get('/client-call');\nrouter.use('/mount', r);\nconst x = map.get('/k');\n"
    assert scan(tmp_path, {"r.ts": src}).routes_code == 0


def test_spring_routes_and_the_class_level_request_mapping(tmp_path: Path) -> None:
    src = (
        "@RestController\n@RequestMapping(\"/v1\")\npublic class C {\n"
        "  @GetMapping(\"/a\") String a() { return \"\"; }\n  @PostMapping String b() { return \"\"; }\n"
        "  @RequestMapping(value = \"/m\",\n      method = RequestMethod.PUT)\n  public String c() { return \"\"; }\n"
        "  @DeleteMapping(\"/d\") void d() {}\n  @PatchMapping(\"/e\") void e() {}\n}\n"
        "@RequestMapping(\n   value = \"/multi\")\n@RestController\npublic class D {}\n"
    )
    assert scan(tmp_path, {"src/main/java/p/C.java": src}).routes_code == 5      # a, b, c, d, e; both class-level mappings are prefixes


def test_openapi_yaml_json_and_a_non_contract_yaml(tmp_path: Path) -> None:
    yaml = ("openapi: 3.0.3\ninfo:\n  title: t\npaths:\n  /a:\n    parameters: []\n    get:\n      summary: s\n    post: {}\n"
            "  '/b/{id}':\n    delete: {}\ncomponents:\n  schemas:\n    /notapath:\n      get: {}\n")
    s = scan(tmp_path, {"contract.yaml": yaml, "other.yaml": "name: x\npaths:\n  /a:\n    get: {}\n"})
    assert s.routes_openapi == 3                    # a get, a post, b delete; the yaml with no ``openapi:`` key is not a contract
    j = scan(tmp_path / "j", {"my-openapi.json": '{"openapi": "3.0.0", "paths": {"/a": {"get": {}, "post": {}, "parameters": []}}}',
                              "data.json": '{"paths": {"/a": {"get": {}}}}'})
    assert j.routes_openapi == 2


# ── command line ─────────────────────────────────────────────────────────────────────────────────────────────
def test_cli_commands(tmp_path: Path) -> None:
    argparse_src = ("sub = p.add_subparsers()\na = sub.add_parser('score')\nb = sub.add_parser(name)\n")
    assert scan(tmp_path / "a", {"cli.py": argparse_src}).cli_commands == 2
    click_src = "import click\n\n@click.group()\ndef g(): ...\n\n@click.command()\ndef one(): ...\n\n@g.command()\ndef two(): ...\n"
    assert scan(tmp_path / "c", {"cli.py": click_src}).cli_commands == 2
    typer_src = "import typer\napp = typer.Typer()\n\n@app.command()\ndef run(): ...\n"
    assert scan(tmp_path / "t", {"cli.py": typer_src}).cli_commands == 1


def test_a_command_decorator_without_click_or_typer_is_not_a_cli(tmp_path: Path) -> None:
    assert scan(tmp_path, {"bot.py": "@bot.command()\nasync def hi(ctx): ...\n"}).cli_commands == 0
    assert scan(tmp_path / "flags", {"main.py": "p = argparse.ArgumentParser()\np.add_argument('--x')\n"}).cli_commands == 0


# ── ORM models and DDL ───────────────────────────────────────────────────────────────────────────────────────
def test_orm_models(tmp_path: Path) -> None:
    sa = "class A(Base):\n    __tablename__ = 'a'\n\nclass B(Base):\n    __tablename__: str = 'b'\n"
    assert scan(tmp_path / "sa", {"m.py": sa}).orm_models == 2
    dj = "from django.db import models\n\nclass A(models.Model):\n    x = models.IntegerField()\n\nclass B(Model):\n    pass\n"
    assert scan(tmp_path / "dj", {"m.py": dj}).orm_models == 2
    assert scan(tmp_path / "nodj", {"m.py": "class A(models.Model):\n    pass\n"}).orm_models == 0     # not Django: the import is missing
    sm = "class Hero(SQLModel, table=True):\n    id: int\n\nclass Plain(SQLModel):\n    id: int\n"
    assert scan(tmp_path / "sm", {"m.py": sm}).orm_models == 1
    jpa = "@Entity\npublic class A {}\n\n@Entity(name = \"b\")\npublic class B {}\n"
    assert scan(tmp_path / "jpa", {"src/main/java/p/A.java": jpa}).orm_models == 2
    ts = "@Entity()\nexport class User {}\n"
    assert scan(tmp_path / "ts", {"u.ts": ts}).orm_models == 1
    prisma = "model User {\n  id Int @id\n}\n\nmodel Post {\n  id Int @id\n}\n\nenum Role {\n  A\n}\n"
    assert scan(tmp_path / "pr", {"schema.prisma": prisma}).orm_models == 2


def test_ddl_tables(tmp_path: Path) -> None:
    sql = ("CREATE TABLE a (id int);\ncreate table if not exists \"b\" (id int);\n  CREATE TEMPORARY TABLE c (id int);\n"
           "CREATE INDEX i ON a (id);\n-- create table commented (text, but a comment still says it)\nDROP TABLE a;\n"
           "CREATE OR REPLACE VIEW v AS SELECT 1;\n")
    s = scan(tmp_path, {"schema.sql": sql, "notes.txt": "create table x (id int)\n"})
    assert s.ddl_tables == 3                            # a, b, c: the index, the view and the .txt file are not tables


# ── deployment files ─────────────────────────────────────────────────────────────────────────────────────────
def test_deployment_files(tmp_path: Path) -> None:
    s = scan(tmp_path, {
        "Dockerfile": "FROM x\n", "worker/Dockerfile.prod": "FROM x\n", "api.Dockerfile": "FROM x\n", "Containerfile": "FROM x\n",
        "docker-compose.yml": "services: {}\n", "compose.yaml": "services: {}\n", "docker-compose.override.yml": "services: {}\n",
        "infra/main.tf": "", "infra/vars.tfvars": "", "k8s/app.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata: {}\n",
        "k8s/cfg.yaml": "apiVersion: v1\nkind: Kustomization\n", "ci.yml": "name: ci\non: push\n",
        "notes/Dockerfile.md": "x", })
    assert (s.dockerfiles, s.compose_files, s.terraform_files, s.k8s_manifests) == (5, 3, 1, 1)


def test_cdk_stacks(tmp_path: Path) -> None:
    py = ("from aws_cdk import Stack\n\nclass A(Stack):\n    pass\n\nclass B(cdk.Stack):\n    pass\n\nclass NotAStack(Base):\n    pass\n")
    assert scan(tmp_path / "py", {"s.py": py}).cdk_stacks == 2
    ts = "import { Stack } from 'aws-cdk-lib';\nexport class A extends Stack {}\nclass B extends cdk.Stack {}\n"
    assert scan(tmp_path / "ts", {"s.ts": ts}).cdk_stacks == 2
    assert scan(tmp_path / "no", {"s.py": "class A(Stack):\n    pass\n"}).cdk_stacks == 0        # no aws_cdk import: some other Stack


# ── inheritance inside the project ───────────────────────────────────────────────────────────────────────────
PY_REAL_BASE = ("class Base:\n    def run(self): ...\n\nclass A(Base):\n    pass\n\nclass B(A, Mixin):\n    pass\n\n"
                "class C(models.Base):\n    pass\n\nclass D(Exception):\n    pass\n\nclass E(Generic[T], metaclass=Meta):\n    pass\n\n"
                "class F(Base[int]):\n    pass\n\nclass G(\n    Base,\n):\n    pass\n\nclass Mixin:\n    x = 1\n")


def py_family(base_header: str, base_body: str, n: int = 3, subs: str = "") -> str:
    """A base class with the given body and ``n`` plain subclasses of it."""
    out = f"class Base{base_header}:\n    {base_body}\n\n"
    for i in range(n):
        out += f"class Sub{i}(Base):\n    pass\n\n"
    return out + subs


def test_python_inheritance_counts_classes_whose_base_is_a_project_class(tmp_path: Path) -> None:
    # A, C, F, G have the real base ``Base``; B has the real base ``Mixin`` (``A`` is only a marker: ``pass``); D has a builtin
    # base and E an external one
    assert scan(tmp_path, {"m.py": PY_REAL_BASE}).inheriting_classes == 5


def test_a_class_that_names_itself_as_base_does_not_count(tmp_path: Path) -> None:
    assert scan(tmp_path, {"m.py": "class A(A):\n    x = 1\n"}).inheriting_classes == 0


@pytest.mark.parametrize("body", ["pass", '"""A docstring."""', "...", '"""Doc."""\n    pass', "pass\n    ..."])
def test_a_marker_base_does_not_make_its_subclasses_count(tmp_path: Path, body: str) -> None:
    """``class Base(DeclarativeBase): pass`` is a marker: three models over it are not a class hierarchy."""
    s = scan(tmp_path, {"m.py": py_family("(DeclarativeBase)", body)})
    assert s.inheriting_classes == 0 and "class" not in required_diagrams(s)


@pytest.mark.parametrize("body", ["def m(self): ...", "async def m(self): ...", "x = 1", "x: int", "x: int = 1", "__slots__ = ()",
                                  '"""Doc."""\n    def m(self): ...'])
def test_a_base_with_a_member_makes_its_subclasses_count(tmp_path: Path, body: str) -> None:
    s = scan(tmp_path, {"m.py": py_family("(DeclarativeBase)", body)})
    assert s.inheriting_classes == 3 and "class" in required_diagrams(s)


def test_the_threshold_is_three_real_subclasses(tmp_path: Path) -> None:
    assert scan(tmp_path / "two", {"m.py": py_family("", "def m(self): ...", n=2)}).inheriting_classes == 2
    assert "class" not in required_diagrams(scan(tmp_path / "two2", {"m.py": py_family("", "def m(self): ...", n=2)}))
    assert "class" in required_diagrams(scan(tmp_path / "three", {"m.py": py_family("", "def m(self): ...", n=3)}))


def test_three_orm_models_over_an_empty_base_ask_for_an_er_diagram_not_a_class_diagram(tmp_path: Path) -> None:
    models = "".join(f"class M{i}(Base):\n    __tablename__ = 'm{i}'\n    id = 1\n\n" for i in range(3))
    empty = scan(tmp_path / "empty", {"m.py": 'class Base(DeclarativeBase):\n    """Declarative base."""\n\n' + models})
    assert (empty.orm_models, empty.inheriting_classes) == (3, 0) and required_diagrams(empty) == ("er",)
    real = scan(tmp_path / "real", {"m.py": "class Base(DeclarativeBase):\n    metadata = MetaData()\n\n" + models})
    assert (real.orm_models, real.inheriting_classes) == (3, 3) and required_diagrams(real) == ("er", "class")


def test_an_exception_hierarchy_of_five_classes_does_not_call_for_a_class_diagram(tmp_path: Path) -> None:
    src = ('class AppError(Exception):\n    """Base of the errors."""\n    def hint(self):\n        return 1\n\n'
           "class NotFound(AppError):\n    code = 404\n\nclass Denied(AppError):\n    pass\n\n"
           "class Timeout(NotFound):\n    pass\n\nclass Broken(Denied):\n    def hint(self): ...\n")
    s = scan(tmp_path, {"m.py": src})
    assert s.inheriting_classes == 0 and required_diagrams(s) == ()


@pytest.mark.parametrize("builtin", ["Exception", "BaseException", "ValueError", "RuntimeError", "OSError", "KeyError", "TimeoutError",
                                     "ExceptionGroup", "UserWarning", "DeprecationWarning", "StopIteration", "ZeroDivisionError"])
def test_a_chain_that_reaches_a_builtin_exception_is_an_exception_whatever_it_is_called(tmp_path: Path, builtin: str) -> None:
    s = scan(tmp_path, {"m.py": py_family(f"({builtin})", "def m(self): ...", n=4)})      # no name ends in Error
    assert s.inheriting_classes == 0


def test_the_builtin_list_is_written_out_not_imported() -> None:
    import builtins

    real = {n for n in dir(builtins) if isinstance(getattr(builtins, n), type) and issubclass(getattr(builtins, n), BaseException)}
    assert real - S._PY_BUILTIN_EXCEPTIONS <= {"_IncompleteInputError"} and not S._PY_BUILTIN_EXCEPTIONS - real - {"PythonFinalizationError"}


def test_a_chain_that_leaves_the_project_is_an_exception_only_by_its_class_name(tmp_path: Path) -> None:
    # ``ApiError`` extends an external class and ends in Error: an exception; so are the classes below it
    err = scan(tmp_path / "err", {"m.py": py_family("(requests.RequestException)", "def m(self): ...", n=3).replace("Base", "ApiError")})
    assert err.inheriting_classes == 0
    # the same shape with a name that does not end in Error/Exception/Warning is a design class (the documented limit)
    design = scan(tmp_path / "design", {"m.py": py_family("(requests.Session)", "def m(self): ...", n=3).replace("Base", "Retry")})
    assert design.inheriting_classes == 3
    # a project class whose chain leaves the project, named *Error, is excluded; its siblings are counted
    mixed = ("class Repo(ExternalBase):\n    def get(self): ...\n\nclass RepoError(Repo):\n    pass\n\nclass SqlRepo(Repo):\n    pass\n\n"
             "class MemRepo(Repo):\n    pass\n\nclass FileRepo(Repo):\n    pass\n")
    assert scan(tmp_path / "mixed", {"m.py": mixed}).inheriting_classes == 3


def test_a_subclass_named_like_an_error_over_a_real_base_in_the_project_is_still_counted(tmp_path: Path) -> None:
    """The name rule is only for chains that leave the project: ``ErrorBox(Base)`` with a project-only chain is a design class."""
    src = "class Base:\n    def m(self): ...\n\nclass FooError(Base):\n    pass\n\nclass B(Base):\n    pass\n\nclass C(Base):\n    pass\n"
    assert scan(tmp_path, {"m.py": src}).inheriting_classes == 3


def test_java_inheritance(tmp_path: Path) -> None:
    java = ("interface Shape { double area(); }\nabstract class Base implements Shape { int x; }\nclass A extends Base {}\n"
            "class B<T extends Shape> implements Shape {}\nclass C extends RuntimeException {}\n"
            "interface Sub extends Shape, Comparable<Shape> {}\nenum E implements Shape { X; public double area() { return 1; } }\n"
            "record R(int x) implements Shape {}\n")
    # Base, A, B, Sub, E, R; C is an exception, Shape has no base
    assert scan(tmp_path, {"src/main/java/p/A.java": java}).inheriting_classes == 6


def test_java_exceptions_are_not_a_hierarchy_to_draw(tmp_path: Path) -> None:
    java = ("class AppException extends RuntimeException { int code; }\nclass NotFound extends AppException {}\n"
            "class Denied extends AppException {}\nclass Gone extends NotFound {}\nclass Odd extends Error {}\n"
            "class Thrown extends Throwable {}\nclass Weird extends Odd {}\n")
    s = scan(tmp_path, {"src/main/java/p/E.java": java})
    assert s.inheriting_classes == 0 and required_diagrams(s) == ()
    # implementing a project interface does not make an exception a design class either
    assert scan(tmp_path / "i", {"src/main/java/p/I.java": "interface Coded { int code(); }\n" + java.replace("class Denied extends AppException {}", "class Denied extends AppException implements Coded {}")}).inheriting_classes == 0


def test_java_marker_bases_do_not_count_and_real_ones_do(tmp_path: Path) -> None:
    def family(base: str, subs: str) -> str:
        return base + "".join(f"class S{i} {subs} {{}}\n" for i in range(3))

    cases = [
        (family("interface Marker {}\n", "implements Marker"), 0),
        (family("abstract class Base {}\n", "extends Base"), 0),
        (family("abstract class Base { /* nothing here ; ( = : */ }\n", "extends Base"), 0),
        (family("interface Shape { double area(); }\n", "implements Shape"), 3),
        (family("abstract class Base { void run() {} }\n", "extends Base"), 3),
        (family("class Base { protected int x; }\n", "extends Base"), 3),
        (family("class Base { static final String S = \"a\"; }\n", "extends Base"), 3),
    ]
    for n, (text, want) in enumerate(cases):
        assert scan(tmp_path / f"c{n}", {"src/main/java/p/X.java": text}).inheriting_classes == want, text


def test_a_permits_list_names_subclasses_not_bases(tmp_path: Path) -> None:
    java = ("sealed interface Shape permits Circle, Square, Tri { double area(); }\nrecord Circle(int r) implements Shape {}\n"
            "record Square(int s) implements Shape {}\nrecord Tri(int b) implements Shape {}\n")
    assert scan(tmp_path, {"src/main/java/p/S.java": java}).inheriting_classes == 3       # the interface itself is not counted


def test_typescript_inheritance(tmp_path: Path) -> None:
    ts = ("export interface Auditable { createdAt: Date }\nexport abstract class Base { run(): void {} }\n"
          "export class A extends Base implements Auditable {}\nclass B extends Error {}\nclass C extends React.Component {}\n"
          "class D<T> extends Base<T> {}\n")
    assert scan(tmp_path, {"a.ts": ts}).inheriting_classes == 2                           # A and D; B is an exception, C external


def test_typescript_exceptions_are_not_a_hierarchy_to_draw(tmp_path: Path) -> None:
    ts = ("export class HttpError extends Error { status = 0 }\nexport class NotFound extends HttpError {}\n"
          "export class Denied extends HttpError {}\nclass Odd extends TypeError {}\nclass Weird extends Odd {}\n")
    s = scan(tmp_path, {"e.ts": ts})
    assert s.inheriting_classes == 0 and required_diagrams(s) == ()


def test_typescript_marker_bases_do_not_count_and_real_ones_do(tmp_path: Path) -> None:
    def family(base: str, subs: str) -> str:
        return base + "".join(f"class S{i} {subs} {{}}\n" for i in range(3))

    cases = [
        (family("export class Base {}\n", "extends Base"), 0),
        (family("export interface Marker {}\n", "implements Marker"), 0),
        (family("export class Base { // a: b; (c) = d\n}\n", "extends Base"), 0),
        (family("export class Base { run(): void {} }\n", "extends Base"), 3),
        (family("export class Base { x: number }\n", "extends Base"), 3),
        (family("export interface Auditable { createdAt: Date }\n", "implements Auditable"), 3),
        (family("export class Base { constructor(public id: number) {} }\n", "extends Base"), 3),
    ]
    for n, (text, want) in enumerate(cases):
        assert scan(tmp_path / f"c{n}", {"a.ts": text}).inheriting_classes == want, text


def test_a_python_file_that_does_not_parse_gives_no_class_signal_and_is_counted(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "src", {"ok.py": py_family("", "def m(self): ...", n=3), "bad.py": "class A(Base:\n    pass\n",
                                         "py2.py": "class A:\n    print 'x'\n", "deep.py": "class A: pass\nx = " + "(" * 5000})
    (root / "nul.py").write_bytes(b"class A: pass\n" + b"# pad\n" * 2000 + b"\x00\nclass B(A): pass\n")   # a NUL after the binary probe
    s = scan_dir(root)
    assert s.py_unparsed == 4 and s.inheriting_classes == 3


def test_over_the_class_limit_the_scan_raises_never_a_partial_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_CLASSES", 5)
    with pytest.raises(OverLimit):
        scan(tmp_path / "py", {"a.py": "".join(f"class C{i}: pass\n" for i in range(10))})
    with pytest.raises(OverLimit):
        scan(tmp_path / "ts", {"a.ts": "".join(f"class C{i} {{}}\n" for i in range(10))})
    assert scan(tmp_path / "ok", {"a.py": "".join(f"class C{i}: pass\n" for i in range(5))}).inheriting_classes == 0


# ── status enums ─────────────────────────────────────────────────────────────────────────────────────────────
def test_python_status_enums(tmp_path: Path) -> None:
    src = ('import enum\n\nclass JobStatus(enum.Enum):\n    """A docstring.\n    X = 1\n    """\n    A = "a"\n    B = "b"\n    C = "c"\n\n'
           'class TwoState(Enum):\n    A = 1\n    B = 2\n\nclass Color(Enum):\n    R = 1\n    G = 2\n    B = 3\n\n'
           'class RunPhase(str, Enum):\n    _ignore_ = 1\n    ONE = auto()\n    TWO = auto()\n    THREE = auto()\n    def m(self): ...\n\n'
           'class LoadState(Base):\n    A = 1\n    B = 2\n    C = 3\n\nclass StrictState(IntEnum):\n    A = 1\n    B = 2\n    C = 3\n    D = 4\n')
    assert scan(tmp_path, {"e.py": src}).status_enums == 3          # JobStatus, RunPhase, StrictState; two members, a different name, a non-enum base: no


def test_a_project_enum_base_makes_its_subclasses_enums(tmp_path: Path) -> None:
    src = "class MyEnum(Enum):\n    pass\n\nclass StepState(MyEnum):\n    A = 1\n    B = 2\n    C = 3\n"
    assert scan(tmp_path, {"e.py": src}).status_enums == 1


def test_java_and_typescript_status_enums(tmp_path: Path) -> None:
    java = ("public enum OrderStatus { NEW, PAID, SHIPPED }\nenum Pair { A, B }\nenum TaskState {\n  TODO(1),\n  DOING(2),\n"
            "  DONE(3);\n  private final int n;\n  TaskState(int n) { this.n = n; }\n}\nenum ShortState { A, B }\n")
    assert scan(tmp_path / "j", {"src/main/java/p/E.java": java}).status_enums == 2
    ts = ('export enum JobStatus {\n  Queued = "q",\n  Running = "r",\n  Done = "d", // done\n}\nenum Dir { Up, Down, Left }\n'
          'const enum WidgetState { A, B, C }\nenum Short { A }\n')
    assert scan(tmp_path / "t", {"e.ts": ts}).status_enums == 2


def test_a_union_of_string_literals_is_not_an_enum(tmp_path: Path) -> None:
    assert scan(tmp_path, {"t.ts": "type JobStatus = 'a' | 'b' | 'c';\n"}).status_enums == 0


# ── what is skipped, and the limits ──────────────────────────────────────────────────────────────────────────
def test_tests_docs_and_build_directories_are_not_scanned(tmp_path: Path) -> None:
    body = '@app.get("/x")\ndef f(): ...\n'
    s = scan(tmp_path, {"tests/test_a.py": body, "docs/a.py": body, "examples/a.py": body, "build/a.py": body,
                        "vendor/a.py": body, "pkg/test_b.py": body, "pkg/conftest.py": body, "ui/a.spec.ts": "app.get('/x', h);\n"})
    assert s.routes_code == 0 and s.files_read == 0
    assert scan(tmp_path / "real", {"pkg/a.py": body}).routes_code == 1


def test_the_documents_inside_the_source_are_not_read(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "src", {"app.py": "", "site/gen/api.py": '@app.get("/x")\ndef f(): ...\n'})
    assert scan_dir(root).routes_code == 1
    assert scan_dir(root, "site/gen").routes_code == 0


def test_a_file_over_the_size_cap_is_skipped_and_counted(tmp_path: Path) -> None:
    big = "# pad\n" * ((S.MAX_FILE_BYTES // 6) + 10) + '@app.get("/x")\ndef f(): ...\n'
    s = scan(tmp_path, {"big.py": big, "ok.py": '@app.get("/y")\ndef g(): ...\n'})
    assert s.routes_code == 1 and s.skipped_large == 1


def test_over_the_total_limit_the_scan_raises_never_a_partial_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_TOTAL_BYTES", 100)
    root = write_tree(tmp_path / "src", {"a.py": "x = 1\n" * 30, "b.py": "y = 2\n" * 30})
    with pytest.raises(OverLimit):
        scan_dir(root)


def test_a_binary_file_with_a_source_name_is_ignored(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "src", {"a.py": ""})
    (root / "bad.py").write_bytes(b'\x00@app.get("/x")\n')
    assert scan_dir(root).routes_code == 0


def test_the_budget_stops_a_scan(tmp_path: Path) -> None:
    from docugen.quality.fs import BudgetExceeded

    root = write_tree(tmp_path / "src", {"a.py": "x = 1\n", "b.py": "y = 2\n"})
    clock = iter([0.0, 0.0, 99.0, 99.0, 99.0, 99.0])
    with pytest.raises(BudgetExceeded):
        S.scan(list_tree(str(root), Budget(1e9)), Budget(1.0, clock=lambda: next(clock)))


# ── hostile files finish fast and never crash ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name, text", [
    ("a.py", "\n" * 900_000),                                    # a whitespace bomb: ``^\s*`` would be quadratic
    ("a.py", " " * 900_000 + "\n"),
    ("a.sql", "\n" * 900_000),
    ("a.py", "class A(" * 100_000),                              # unclosed parentheses
    ("a.py", "class A(B):" * 50_000),
    ("a.java", "class A extends " * 60_000),                     # no brace to end the header
    ("a.java", "@RequestMapping(" * 60_000),
    ("a.ts", "class A<" * 100_000),
    ("a.ts", "enum E {" + "A," * 400_000),
    ("a.py", "class FooState(Enum):\n" + "    A = 1\n" * 100_000),
    ("openapi.yaml", "openapi: 3\npaths:\n" + "  /a:\n    get: {}\n" * 50_000),
    ("package.json", '{"workspaces": [' + '"a/*",' * 30_000 + '"b"]}'),
    ("package.json", "[" * 100_000),
    ("a.py", "@app.get(" + '"' * 500_000),
])
def test_hostile_files_finish_fast(tmp_path: Path, name: str, text: str) -> None:
    root = write_tree(tmp_path / "src", {name: text[: S.MAX_FILE_BYTES - 1]})
    t0 = time.monotonic()
    s = scan_dir(root)
    assert time.monotonic() - t0 < 10
    assert isinstance(s.signals()["routes"], int)


def test_a_large_single_enum_header_is_counted_not_hung(tmp_path: Path) -> None:
    src = "enum BigState {" + ",".join(f"V{i}" for i in range(50_000)) + "}\n"
    assert scan(tmp_path, {"e.ts": src[: S.MAX_FILE_BYTES - 1]}).status_enums == 1


# ── hostile Python: the parser is run in a child process, so a crash would show as a return code, not end the run ──────
HOSTILE_PYTHON = r'''
import sys, time
from docugen.quality import surface as S
LIM = S.MAX_FILE_BYTES - 1
cases = {
 "paren nest": "x = " + "(" * 100_000 + "1" + ")" * 100_000, "bracket nest": "x = " + "[" * 400_000, "binop chain": "x = 1" + "+1" * 300_000,
 "unary minus": "x = " + "-" * 500_000 + "1", "not chain": "x = " + "not " * 200_000 + "y", "attr chain": "x = " + "a." * 300_000 + "b",
 "call chain": "x = f" + "()" * 300_000, "subscript chain": "class A(B" + "[0]" * 200_000 + "): pass",
 "many bases": "class A(" + "B," * 300_000 + "): pass", "decorators": "@a\n" * 300_000 + "class A: pass",
 "lambda nest": "x = " + "lambda: " * 100_000 + "1", "dict nest": "x = " + "{1:" * 100_000, "fstring nest": "x = " + "f'{" * 20_000,
 "indent nest": "".join(" " * i + "if 1:\n" for i in range(150)) + " " * 150 + "pass\n",
 "class many": "class A(Base): pass\n" * 40_000, "class chain": "".join("class C%d(C%d): pass\n" % (i, i - 1) for i in range(1, 30_000)),
 "await": "x = " + "await " * 200_000 + "y", "walrus": "x = " + "(a := " * 100_000, "comprehension": "x = " + "[a for a in " * 50_000,
 "backslash": "x = 1 \\\n" * 100_000, "string": "x = '" + "a" * 900_000, "star": "x = " + "*" * 400_000,
}
worst = 0.0
for name, text in cases.items():
    acc = S._Acc()
    t = time.monotonic()
    S._scan_python("a.py", "class A: pass\n" + text[:LIM], acc)
    worst = max(worst, time.monotonic() - t)
print("ok", round(worst, 2))
'''


def test_hostile_python_never_crashes_the_parser_and_is_fast() -> None:
    import os
    import subprocess
    import sys

    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(REPO)}
    r = subprocess.run([sys.executable, "-P", "-c", HOSTILE_PYTHON], capture_output=True, text=True, env=env, check=False, timeout=120)
    assert r.returncode == 0 and r.stdout.startswith("ok"), (r.returncode, r.stderr[-300:])
    assert float(r.stdout.split()[1]) < 10.0


def test_a_java_hierarchy_rooted_at_throwable_is_not_a_design_hierarchy(tmp_path: Path) -> None:
    # the root extends Throwable directly (its name does not end in Exception or Error), has a body, and has three subclasses
    java = ("class Failure extends Throwable { int code; }\nclass A extends Failure {}\nclass B extends Failure {}\n"
            "class C extends Failure {}\n")
    s = scan(tmp_path, {"src/main/java/p/F.java": java})
    assert s.inheriting_classes == 0 and required_diagrams(s) == ()
    # the same shape rooted at a plain base with a body is a hierarchy to draw
    assert scan(tmp_path / "plain", {"src/main/java/p/F.java": java.replace("extends Throwable", "")}).inheriting_classes == 3
