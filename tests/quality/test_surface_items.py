"""The ITEMS of the surface (slice 2b): routes, command-line commands, configuration keys, public classes and the lines of
code of each top-level directory, kept in memory by ``surface.scan_all``. Each kind is tested where it is present, where a
look-alike must not count, on the three fixture repositories and on small trees, and under hostile input."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from docugen.quality import surface as S
from docugen.quality.fs import Budget, list_tree
from docugen.quality.surface import Items, Scan, norm_route_path
from tests.quality.util import MACHINE_FACTOR, REPO, write_tree

FIXTURES = REPO / "tests" / "fixtures" / "repos"


def scan_all(root: Path, exclude: str | None = None) -> Scan:
    b = Budget()
    return S.scan_all(list_tree(str(root), b), b, exclude)


def items_of(tmp_path: Path, files: dict[str, str]) -> Items:
    return scan_all(write_tree(tmp_path / "src", files)).items


def keys(items: Items, kind: str) -> list[str]:
    return sorted(items.by_kind[kind])


def files_of(items: Items, kind: str, key: str) -> list[str]:
    return sorted(items.by_kind[kind][key].files)


# ── the path spelling: {id}, :id and <id> are one placeholder ────────────────────────────────────────────────
@pytest.mark.parametrize("written, normal", [
    ("/sessions/{id}", "/sessions/{}"), ("/sessions/{session_id}/start", "/sessions/{}/start"),
    ("/sessions/:id", "/sessions/{}"), ("/sessions/:id?", "/sessions/{}"), ("/sessions/<id>", "/sessions/{}"),
    ("/sessions/<int:id>", "/sessions/{}"), ("/files/*rest", "/files/{}"), ("/proxy/{proxy+}", "/proxy/{}"),
    ("/users/{id:[0-9]+}", "/users/{}"), ("/v1/items/", "/v1/items"), ("//v1//items", "/v1/items"),
    ("/items?limit=3", "/items"), ("/items#top", "/items"), ("/", "/"), ("", "/"), ("/user-{id}/x", "/user-{}/x"),
    ("/items:batchGet", "/items:batchGet"),                       # a colon inside a segment is part of the name
])
def test_a_route_path_has_one_spelling(written: str, normal: str) -> None:
    assert norm_route_path(written) == normal


def test_a_path_written_in_a_document_may_use_capitals_for_a_placeholder() -> None:
    assert norm_route_path("/sessions/SESSION_ID/start", caps_are_placeholders=True) == "/sessions/{}/start"
    assert norm_route_path("/sessions/SESSION_ID/start") == "/sessions/SESSION_ID/start"      # in source it is a name


def test_a_path_with_too_many_segments_has_no_spelling() -> None:
    assert norm_route_path("/" + "/".join("a" * 70)) is None


# ── the three fixture repositories ───────────────────────────────────────────────────────────────────────────
def test_python_fixture_items() -> None:
    sc = scan_all(FIXTURES / "python")
    assert keys(sc.items, "route") == ["GET /v1/sessions/{}", "POST /v1/sessions"]
    # the decorator and the contract define the same route: one item with two defining files
    assert files_of(sc.items, "route", "POST /v1/sessions") == ["app/api.py", "openapi.yaml"]
    # the router's own prefix is applied, and the route is also known by the path before it
    assert sc.items.by_kind["route"]["POST /v1/sessions"].names == {"/sessions"}
    # six public classes, none imported by name from three other files: no class item
    assert keys(sc.items, "class") == []
    assert keys(sc.items, "cli") == [] and keys(sc.items, "config") == [] and not sc.items.over
    assert sc.modules == {"app": 66}


def test_java_fixture_items() -> None:
    sc = scan_all(FIXTURES / "java")
    assert keys(sc.items, "route") == ["GET /v1/sessions/{}", "POST /v1/sessions"]
    assert files_of(sc.items, "route", "GET /v1/sessions/{}") == ["src/main/java/com/example/docs/SessionController.java"]
    assert keys(sc.items, "class") == []                      # Java classes are not items, whatever imports them
    assert list(sc.modules) == ["src"]


def test_typescript_fixture_items() -> None:
    sc = scan_all(FIXTURES / "typescript")
    assert keys(sc.items, "route") == ["GET /v1/sessions/{}", "POST /v1/sessions"]
    assert keys(sc.items, "class") == []                      # nor are TypeScript classes
    assert list(sc.modules) == ["src"]


def test_the_items_never_change_the_counts_of_b3() -> None:
    """Items are an addition: the counts B3 reads are what they were (the three tests of test_surface.py say which)."""
    assert S.scan(list_tree(str(FIXTURES / "python"), Budget()), Budget()) == scan_all(FIXTURES / "python").surface


def test_the_same_tree_gives_the_same_items() -> None:
    a, b = scan_all(FIXTURES / "python"), scan_all(FIXTURES / "python")
    assert {k: list(v) for k, v in a.items.by_kind.items()} == {k: list(v) for k, v in b.items.by_kind.items()}


# ── routes ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_python_routes_with_their_methods_and_prefixes(tmp_path: Path) -> None:
    src = (
        'router = APIRouter(prefix="/v1")\nbp = Blueprint("b", __name__, url_prefix="/b")\n\n'
        '@app.get("/a")\ndef a(): ...\n@router.post("")\ndef b(): ...\n@router.put(\'/c/{cid}\')\ndef c(): ...\n'
        '@bp.route("/d", methods=["GET", "post"])\ndef d(): ...\n@bp.route("/e")\ndef e(): ...\n'
        '@v1_router.delete(path="/f/<int:fid>")\ndef f(): ...\n@app.websocket("/ws")\ndef g(): ...\n'
        '@app.api_route("/h", methods=("PATCH",))\ndef h(): ...\n'
    )
    got = keys(items_of(tmp_path, {"m.py": src}), "route")
    assert got == ["DELETE /f/{}", "GET /a", "GET /b/d", "GET /b/e", "PATCH /h", "POST /b/d", "POST /v1", "PUT /v1/c/{}", "WS /ws"]


def test_python_registration_calls_are_routes(tmp_path: Path) -> None:
    src = ('app.add_api_route("/a", h, methods=["POST"])\napp.add_url_rule("/b", view_func=h)\napp.add_route("/c", h)\n'
           'app.add_api_route(PATH, h)\napp.add_url_rule("not-a-path", h)\n')
    assert keys(items_of(tmp_path, {"m.py": src}), "route") == ["GET /b", "GET /c", "POST /a"]


def test_a_prefix_given_where_the_router_is_included_is_kept_for_matching_not_applied(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"main.py": 'app.include_router(users.router, prefix="/api/users")\n'
                                        'app.register_blueprint(bp, url_prefix="/shop")\n',
                             "users.py": '@router.get("/{uid}")\ndef u(): ...\n'})
    assert keys(it, "route") == ["GET /{}"] and it.route_prefixes == {"/api/users", "/shop"}


def test_python_route_look_alikes_are_not_items(tmp_path: Path) -> None:
    src = ('@mock.patch("x")\n@pytest.mark.get("/x")\n@app.get(PATH)\n@app.get(path_for("x"))\n@router.get\n'
           '# @app.get("/commented")\nx = client.get("/x")\n@staticmethod\n@app.on_event("startup")\n@app.get("relative")\n'
           '@app.get(f"/{x}")\n@cache.get("/cached")\n')
    assert keys(items_of(tmp_path, {"m.py": src}), "route") == []


def test_express_routes(tmp_path: Path) -> None:
    src = ("app.get('/a/:id', h);\nrouter.post(\"/b\", h);\nuserRouter.put(`/c`, h);\nserver.delete('/d', h);\n"
           "fastify.patch('/e', h);\nmyApp.head('/f', h);\napp.all('/g', h);\napp.use('/api', router);\n")
    it = items_of(tmp_path, {"r.ts": src})
    assert keys(it, "route") == ["ANY /g", "DELETE /d", "GET /a/{}", "HEAD /f", "PATCH /e", "POST /b", "PUT /c"]
    assert it.route_prefixes == {"/api"}


def test_express_look_alikes_are_not_items(tmp_path: Path) -> None:
    src = ("app.get('title');\naxios.get('/x');\napi.get('/client-call');\nrouter.use('/mount', r);\nconst x = map.get('/k');\n"
           "app.get(`/${id}`);\n")
    assert keys(items_of(tmp_path, {"r.ts": src}), "route") == []


def test_spring_routes_use_the_class_level_prefix_and_the_request_method(tmp_path: Path) -> None:
    src = (
        "@RestController\n@RequestMapping(\"/v1\")\npublic class C {\n"
        "  @GetMapping(\"/a/{id}\") String a() { return \"\"; }\n  @PostMapping String b() { return \"\"; }\n"
        "  @RequestMapping(value = \"/m\",\n      method = RequestMethod.PUT)\n  public String c() { return \"\"; }\n"
        "  @DeleteMapping(path = {\"/d\", \"/d2\"}) void d() {}\n  @PatchMapping(\"e\") void e() {}\n"
        "  @RequestMapping(\"/any\") void f() {}\n}\n"
    )
    assert keys(items_of(tmp_path, {"src/main/java/p/C.java": src}), "route") == [
        "ANY /v1/any", "DELETE /v1/d", "DELETE /v1/d2", "GET /v1/a/{}", "PATCH /v1/e", "POST /v1", "PUT /v1/m"]


def test_a_spring_annotation_whose_arguments_hold_a_parenthesis_is_skipped_not_guessed(tmp_path: Path) -> None:
    src = ('public class C {\n  @GetMapping(value = "/a", produces = MediaType.of("x"))\n  void a() {}\n'
           '  @GetMapping(value = "/b", produces = "x")\n  void b() {}\n  @PostMapping\n  void c() {}\n}\n')
    assert keys(items_of(tmp_path, {"src/main/java/p/C.java": src}), "route") == ["GET /b", "POST /"]


def test_spring_look_alikes_are_not_items(tmp_path: Path) -> None:
    src = "// @GetMapping(\"/commented\")\nclass X {\n  String s = \"@GetMapping(\\\"/in-a-string\\\")\";\n  @Mapping(\"/x\") void a() {}\n}\n"
    assert keys(items_of(tmp_path, {"src/main/java/p/X.java": src}), "route") == []


def test_go_routes(tmp_path: Path) -> None:
    src = ('mux.HandleFunc("/a", h)\nhttp.HandleFunc("GET /b/{id}", h)\nr.Get("/c", h)\ne.POST("/d", h)\n'
           'r.HandleFunc("/e", h).Methods("PUT")\nrouter.Group("/api")\nhttp.Handle("/static/", fs)\n'
           'fmt.Println("/not-a-route")\nx.Getenv("/nope")\n')
    it = items_of(tmp_path, {"main.go": src, "main_test.go": 'r.Get("/only-in-a-test", h)\n'})
    assert keys(it, "route") == ["ANY /a", "ANY /static", "GET /b/{}", "GET /c", "POST /d", "PUT /e"]
    assert it.route_prefixes == {"/api"}


def test_openapi_paths_and_operations_are_exact(tmp_path: Path) -> None:
    yaml = ("openapi: 3.0.3\nservers:\n  - url: https://api.example.com/v2\npaths:\n  /a:\n    parameters: []\n    get:\n      summary: s\n"
            "    post: {}\n  '/b/{id}':\n    delete: {}\ncomponents:\n  schemas:\n    /notapath:\n      get: {}\n")
    it = items_of(tmp_path, {"contract.yaml": yaml, "other.yaml": "name: x\npaths:\n  /a:\n    get: {}\n"})
    assert keys(it, "route") == ["DELETE /b/{}", "GET /a", "POST /a"] and it.route_prefixes == {"/v2"}
    j = items_of(tmp_path / "j", {"my-openapi.json": '{"openapi": "3.0.0", "servers": [{"url": "/base"}], "paths": '
                                                     '{"/a": {"get": {}, "post": {}, "parameters": []}}}',
                                  "data.json": '{"paths": {"/a": {"get": {}}}}'})
    assert keys(j, "route") == ["GET /a", "POST /a"] and j.route_prefixes == {"/base"}


def test_items_in_tests_docs_examples_and_vendored_code_are_not_the_system(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"app/api.py": '@app.get("/real")\ndef a(): ...\n', "tests/test_api.py": '@app.get("/t")\ndef a(): ...\n',
                             "app/test_x.py": '@app.get("/u")\ndef a(): ...\n', "docs/conf.py": '@app.get("/d")\ndef a(): ...\n',
                             "vendor/lib.py": '@app.get("/v")\ndef a(): ...\n', "examples/e.py": '@app.get("/e")\ndef a(): ...\n'})
    assert keys(it, "route") == ["GET /real"]


# ── command line ─────────────────────────────────────────────────────────────────────────────────────────────
def test_argparse_commands_and_their_nesting(tmp_path: Path) -> None:
    src = (
        "import argparse\nparser = argparse.ArgumentParser(prog='tool')\nsub = parser.add_subparsers(dest='cmd')\n"
        "sub.add_parser('start', help='x')\nstatus = sub.add_parser('status')\n"
        "groups = sub.add_parser('credit').add_subparsers(dest='sub')\n"
        "groups.add_parser('show')\ngrant = groups.add_parser('grant')\n"
        "sub.add_parser(name)\nsub.add_parser()\n"
    )
    it = items_of(tmp_path, {"scripts/tool.py": src})
    assert keys(it, "cli") == ["credit grant@scripts/tool.py", "credit show@scripts/tool.py", "credit@scripts/tool.py",
                               "start@scripts/tool.py", "status@scripts/tool.py"]
    assert [it.by_kind["cli"][k].path for k in ("credit@scripts/tool.py", "credit grant@scripts/tool.py")] == ["credit", "credit grant"]
    assert it.cli_files == {"scripts/tool.py"}


def test_a_helper_that_wraps_add_parser_gives_the_names_it_is_called_with(tmp_path: Path) -> None:
    src = ("def build():\n    parser = _Parser(prog='docugen')\n    sub = parser.add_subparsers(dest='command')\n\n"
           "    def add(name, help_text):\n        return sub.add_parser(name, help=help_text)\n\n"
           "    p = add('preview', 'one')\n    add('quote', 'two')\n    add(some_name, 'three')\n    return parser\n")
    it = items_of(tmp_path, {"cli.py": src})
    assert keys(it, "cli") == ["preview@cli.py", "quote@cli.py"]
    assert it.cli_programs["docugen"] == {"cli.py"} and it.cli_programs["cli.py"] == {"cli.py"}


def test_click_and_typer_commands(tmp_path: Path) -> None:
    click_src = ("import click\n\n@click.group()\ndef g(): ...\n\n@click.command()\ndef one(): ...\n\n@g.command('renamed')\ndef two(): ...\n\n"
                 "@g.command(name='third')\ndef x(): ...\n\n@g.command()\ndef create_user(): ...\n")
    assert keys(items_of(tmp_path / "c", {"cli.py": click_src}), "cli") == [
        "create-user@cli.py", "one@cli.py", "renamed@cli.py", "third@cli.py"]
    typer_src = "import typer\napp = typer.Typer()\n\n@app.command()\ndef run(): ...\n"
    assert keys(items_of(tmp_path / "t", {"cli.py": typer_src}), "cli") == ["run@cli.py"]


def test_console_scripts_of_a_pyproject_name_the_program(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"pyproject.toml": '[project.scripts]\ntool = "pkg.cli:main"\n[tool.poetry.scripts]\nother = "pkg.cli:main"\n',
                             "src/pkg/__init__.py": "", "src/pkg/cli.py": "p = ArgumentParser()\ns = p.add_subparsers()\ns.add_parser('go')\n"})
    assert it.cli_programs["tool"] == {"src/pkg/cli.py"} and it.cli_programs["other"] == {"src/pkg/cli.py"}
    assert it.cli_programs["pkg.cli"] == {"src/pkg/cli.py"}                # run from the source root
    bad = items_of(tmp_path / "bad", {"pyproject.toml": "[project.scripts\n", "cli.py": "s.add_parser('go')\n"})
    assert "tool" not in bad.cli_programs


def test_a_module_main_is_run_by_its_package_name(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"pkg/__init__.py": "", "pkg/__main__.py": "s = p.add_subparsers()\ns.add_parser('score')\n"})
    assert it.cli_programs["pkg"] == {"pkg/__main__.py"} and it.cli_programs["pkg.__main__"] == {"pkg/__main__.py"}


def test_command_look_alikes_are_not_items(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"bot.py": "@bot.command()\nasync def hi(ctx): ...\n",              # no click or typer
                             "flags.py": "p = argparse.ArgumentParser()\np.add_argument('--x')\n"})
    assert keys(it, "cli") == []


# ── configuration keys ───────────────────────────────────────────────────────────────────────────────────────
def test_python_environment_reads(tmp_path: Path) -> None:
    src = ('import os\nfrom os import environ, getenv\na = os.environ["ALPHA_KEY"]\nb = os.environ.get("BETA_KEY", "x")\n'
           'c = os.getenv("GAMMA_KEY")\nd = environ["DELTA_KEY"]\ne = environ.get("EPSILON_KEY")\nf = getenv("ZETA_KEY")\n'
           'def g(env=None):\n    env = os.environ if env is None else env\n    return env.get("ETA_KEY"), environment.get("THETA_KEY")\n')
    assert keys(items_of(tmp_path, {"m.py": src}), "config") == [
        "ALPHA_KEY", "BETA_KEY", "DELTA_KEY", "EPSILON_KEY", "ETA_KEY", "GAMMA_KEY", "THETA_KEY", "ZETA_KEY"]


def test_python_environment_look_alikes_are_not_items(tmp_path: Path) -> None:
    src = ('os.environ["WRITTEN_KEY"] = "x"\nos.environ[NAME]\nos.getenv(NAME)\nos.environ.get(f"{p}_KEY")\nd = {}\nd.get("DICT_KEY")\n'
           'settings.get("OTHER_KEY")\nos.environ["AB"]\nos.environ.get("PATH")\nos.environ.get("HOME")\n')
    it = items_of(tmp_path, {"m.py": src})
    assert keys(it, "config") == [] and it.system_env_skipped == 2           # PATH and HOME are every process's, and counted


def test_pydantic_settings_fields_are_keys_with_their_prefix_and_alias(tmp_path: Path) -> None:
    src = ('from pydantic_settings import BaseSettings, SettingsConfigDict\n\nclass Settings(BaseSettings):\n'
           '    model_config = SettingsConfigDict(env_prefix="APP_")\n    database_url: str\n    debug: bool = False\n'
           '    token: str = Field(alias="API_TOKEN")\n    _private: int = 1\n    cache: ClassVar[int] = 3\n\n'
           'class Child(Settings):\n    extra_flag: bool = False\n\nclass NotSettings:\n    field: int = 1\n')
    it = items_of(tmp_path, {"config.py": src})
    assert keys(it, "config") == ["API_TOKEN", "APP_DATABASE_URL", "APP_DEBUG", "APP_EXTRA_FLAG"] or \
        keys(it, "config") == ["API_TOKEN", "APP_DATABASE_URL", "APP_DEBUG", "EXTRA_FLAG"]
    assert it.by_kind["config"]["APP_DATABASE_URL"].names == {"APP_DATABASE_URL", "database_url"}


def test_pydantic_v1_inner_config_prefix(tmp_path: Path) -> None:
    src = 'class S(BaseSettings):\n    host: str\n\n    class Config:\n        env_prefix = "SVC_"\n'
    assert keys(items_of(tmp_path, {"c.py": src}), "config") == ["SVC_HOST"]


def test_javascript_java_and_go_environment_reads(tmp_path: Path) -> None:
    it = items_of(tmp_path, {
        "a.ts": 'const a = process.env.TS_ONE; const b = process.env["TS_TWO"]; const c = import.meta.env.VITE_THREE;\n'
                'const n = process.env.NODE_ENV; const x = process.env[name];\n',
        "src/main/java/p/C.java": 'class C { String s = System.getenv("JAVA_ONE"); String t = System.getenv(name); }\n',
        "m.go": 'func f() { os.Getenv("GO_ONE"); os.LookupEnv("GO_TWO"); os.Getenv(name) }\n'})
    assert keys(it, "config") == ["GO_ONE", "GO_TWO", "JAVA_ONE", "TS_ONE", "TS_TWO", "VITE_THREE"]
    assert it.system_env_skipped == 1


def test_a_key_read_in_two_files_is_one_item_with_two_files(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"a.py": 'import os\nos.environ["SHARED_KEY"]\n', "b.py": 'import os\nos.getenv("SHARED_KEY")\n'})
    assert files_of(it, "config", "SHARED_KEY") == ["a.py", "b.py"]


# ── public classes: Python only, and only those imported by name from three other files ─────────────────────
def used(name: str, n: int = S.CLASS_MIN_IMPORTERS, prefix: str = "use") -> dict[str, str]:
    """``n`` files that each import ``name`` from some module."""
    return {f"{prefix}{i}.py": f"from m import {name}\n" for i in range(n)}


def test_the_threshold_is_three_other_files() -> None:
    assert S.CLASS_MIN_IMPORTERS == 3


def test_a_class_is_an_item_only_when_three_other_files_import_it_by_name(tmp_path: Path) -> None:
    src = {"m.py": "class Popular: ...\nclass Rare: ...\nclass Alone: ...\n"}
    it = items_of(tmp_path, src | used("Popular", 3) | used("Rare", 2, "r") | {"x.py": "import m\nm.Alone()\n"})
    assert keys(it, "class") == ["Popular@m.py"] and it.by_kind["class"]["Popular@m.py"].names == {"Popular"}
    assert files_of(it, "class", "Popular@m.py") == ["m.py"]


def test_the_defining_file_and_the_same_file_twice_do_not_count(tmp_path: Path) -> None:
    src = {"m.py": "from m import Popular\nclass Popular: ...\n", "a.py": "from m import Popular\nfrom m import Popular\n",
           "b.py": "def f():\n    from m import Popular\n"}
    assert keys(items_of(tmp_path / "a", src), "class") == []          # a.py and b.py are two importers; m.py is the definition
    assert keys(items_of(tmp_path / "b", src | {"c.py": "from m import Popular\n"}), "class") == ["Popular@m.py"]


def test_only_a_from_import_by_name_counts(tmp_path: Path) -> None:
    src = {"m.py": "class Popular: ...\n"}
    not_counted = {"a.py": "import m\nm.Popular()\n", "b.py": "from m import *\n", "c.py": "import m.Popular\n",
                   "d.py": "from m import Popular as Alias\n"}
    it = items_of(tmp_path / "a", src | not_counted)
    assert keys(it, "class") == []                                     # d.py imports it: one importer, and the others none
    relative = {"pkg/m.py": "class Popular: ...\n", "pkg/a.py": "from .m import Popular\n", "pkg/b.py": "from . import Popular\n",
                "pkg/sub/c.py": "from ..m import Popular as P\n"}
    assert keys(items_of(tmp_path / "b", relative), "class") == ["Popular@pkg/m.py"]


def test_importers_in_tests_docs_and_examples_do_not_count(tmp_path: Path) -> None:
    src = {"m.py": "class Popular: ...\n", "tests/test_a.py": "from m import Popular\n", "app/test_b.py": "from m import Popular\n",
           "docs/conf.py": "from m import Popular\n", "examples/e.py": "from m import Popular\n", "a.py": "from m import Popular\n"}
    assert keys(items_of(tmp_path, src), "class") == []
    assert keys(items_of(tmp_path / "ok", src | used("Popular", 2)), "class") == ["Popular@m.py"]     # a.py and two more are three


def test_python_public_top_level_classes_only(tmp_path: Path) -> None:
    names = ["Public", "_Private", "Outer", "Inner", "Local", "Hidden", "Exported", "Under"]
    users: dict[str, str] = {}
    for n in names:
        users |= used(n, 3, f"u_{n}_")
    it = items_of(tmp_path, {
        "pkg/models.py": "class Public: ...\n\nclass _Private: ...\n\nclass Outer:\n    class Inner: ...\n\ndef f():\n    class Local: ...\n",
        "pkg/_internal.py": "class Hidden: ...\n", "pkg/__init__.py": "class Exported: ...\n", "_top/mod.py": "class Under: ...\n"} | users)
    assert sorted(k.split("@")[0] for k in it.by_kind["class"]) == ["Exported", "Outer", "Public"]


def test_exceptions_are_classes_too(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"m.py": "class ApiError(Exception): ...\n"} | used("ApiError"))
    assert keys(it, "class") == ["ApiError@m.py"]


def test_two_classes_of_one_name_are_both_taken_when_the_name_is_imported_often_enough(tmp_path: Path) -> None:
    """Matched by the simple name: the module an import names is not resolved (a limit, stated in the README)."""
    it = items_of(tmp_path, {"a.py": "class Config: ...\n", "b.py": "class Config: ...\n"} | used("Config"))
    assert keys(it, "class") == ["Config@a.py", "Config@b.py"]


def test_java_typescript_javascript_and_go_classes_are_not_items(tmp_path: Path) -> None:
    it = items_of(tmp_path, {
        "a.ts": "export class A {}\nexport default class B {}\nexport abstract class C {}\n", "b.js": "export class D {}\n",
        "src/main/java/p/J.java": "public class J {}\npublic abstract class K {}\n", "m.go": "type T struct {}\n",
        "use1.ts": "import { A, B, C, D } from './a';\n", "use2.ts": "import { A, B, C, D } from './a';\n",
        "use3.ts": "import { A, B, C, D } from './a';\n", "src/main/java/p/U.java": "import p.J;\nimport p.K;\n"})
    assert keys(it, "class") == []


def test_a_table_of_imported_names_that_outgrows_its_limit_makes_the_class_kind_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_IMPORT_NAMES", 50)
    it = items_of(tmp_path / "a", {"m.py": "class Popular: ...\n", "u.py": "".join(f"from x import n{i}\n" for i in range(60))})
    assert "class" in it.over
    candidates = items_of(tmp_path / "b", {"m.py": "".join(f"class C{i}: ...\n" for i in range(60))})
    assert "class" in candidates.over
    assert "class" not in items_of(tmp_path / "c", {"m.py": "class Popular: ...\n", "u.py": "from x import a\n"}).over


# ── lines of code per top-level directory ────────────────────────────────────────────────────────────────────
def test_lines_of_code_per_top_level_directory_count_non_blank_lines_of_code_files(tmp_path: Path) -> None:
    sc = scan_all(write_tree(tmp_path / "src", {
        "api/a.py": "x = 1\n\n\ny = 2\n", "api/deep/b.py": "z = 3\n", "api/README.md": "# not code\n" * 10,
        "web/app.ts": "const a = 1;\nconst b = 2;\n", "ops/run.go": "package main\n\nfunc main() {}\n", "ops/deploy.sh": "echo hi\n",
        "main.py": "root = 1\n", ".hidden/x.py": "h = 1\n", "data/table.csv": "a,b\n1,2\n", "lib/mod.rb": "puts 1\n"}))
    assert sc.modules == {"api": 3, "lib": 1, "ops": 3, "web": 2}


def test_tests_fixtures_vendored_and_build_directories_are_not_modules(tmp_path: Path) -> None:
    sc = scan_all(write_tree(tmp_path / "src", {
        "app/a.py": "x = 1\n", "tests/t.py": "x = 1\n", "fixtures/f.py": "x = 1\n", "vendor/v.py": "x = 1\n", "build/b.py": "x = 1\n",
        "dist/d.py": "x = 1\n", "node_modules/n/i.js": "x = 1\n", "examples/e.py": "x = 1\n", "app/test_a.py": "x = 1\ny = 2\n",
        "app/a_test.go": "package a\n"}))
    assert sc.modules == {"app": 1}


def test_the_documents_directory_inside_the_source_is_not_a_module(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "src", {"app/a.py": "x = 1\n", "generated-docs/gen.py": "x = 1\ny = 2\n"})
    assert scan_all(root, "generated-docs").modules == {"app": 1}
    assert scan_all(root).modules == {"app": 1, "generated-docs": 2}


def test_a_source_with_only_root_files_has_no_module(tmp_path: Path) -> None:
    assert scan_all(write_tree(tmp_path / "src", {"main.py": "x = 1\n", "setup.py": "y = 1\n"})).modules == {}


def test_code_over_the_limit_makes_the_modules_over_limit_and_leaves_the_rest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(S, "MAX_TOTAL_BYTES", 100)
    root = write_tree(tmp_path / "src", {"a/x.rb": "puts 1\n" * 10, "b/y.rb": "puts 1\n" * 10, "c/z.py": "k = 1\n"})
    sc = scan_all(root)
    assert sc.modules_over_limit and sc.items.count("route") == 0                  # the scan itself went on


# ── limits: at most 500 items of a kind, and then the kind is over, not cut ──────────────────────────────────
def test_a_kind_over_the_limit_is_marked_and_holds_no_more_than_the_limit(tmp_path: Path) -> None:
    n = S.MAX_ITEMS_PER_KIND + 20
    it = items_of(tmp_path, {"m.py": "".join(f'@app.get("/r{i}")\ndef r{i}(): ...\n' for i in range(n))
                             + "".join(f'os.environ["KEY_{i}"]\n' for i in range(5))})
    assert it.over == {"route"} and it.count("route") == S.MAX_ITEMS_PER_KIND and it.count("config") == 5


def test_exactly_the_limit_is_not_over(tmp_path: Path) -> None:
    it = items_of(tmp_path, {"m.py": "".join(f'@app.get("/r{i}")\ndef r{i}(): ...\n' for i in range(S.MAX_ITEMS_PER_KIND))})
    assert not it.over and it.count("route") == S.MAX_ITEMS_PER_KIND


def test_a_file_that_does_not_parse_gives_no_python_item(tmp_path: Path) -> None:
    sc = scan_all(write_tree(tmp_path / "src", {"old.py": 'print "py2"\n@app.get("/x")\nclass A: ...\n',
                                                "ok.py": '@app.get("/y")\ndef y(): ...\n'}))
    assert keys(sc.items, "route") == ["GET /y"] and sc.surface.py_unparsed == 1


# ── hostile input ────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name, files", [
    ("a NUL byte", {"m.py": '@app.get("/x")\n\x00\ndef f(): ...\n'}),
    ("a huge decorator line", {"m.py": "@app.get(\"/" + "a" * 900_000 + "\")\ndef f(): ...\n"}),
    ("deeply nested parentheses", {"m.py": "x = " + "(" * 5000 + "1" + ")" * 5000 + "\n@app.get('/x')\ndef f(): ...\n"}),
    ("deeply nested lists", {"m.py": "x = " + "[" * 100_000 + "]" * 100_000 + "\n"}),
    ("odd decorators", {"m.py": "@(lambda f: f)\n@app.get(*args)\n@app.get(**kw)\n@a.b.c.d.e.get('/q')\n@app.get('/' 'x')\n"
                                "@app\n@app.get()\n@x[0].get('/z')\ndef f(): ...\n"}),
    ("a spring annotation that never closes", {"src/main/java/p/C.java": "@GetMapping(" * 60000 + "\n"}),
    ("many request mappings with no class", {"src/main/java/p/C.java": "@RequestMapping(\n" * 50000}),
    ("a go string that never closes", {"m.go": 'r.Get("/' + "a" * 500_000 + "\n"}),
    ("an express path that never closes", {"r.ts": "app.get('/" + "a" * 500_000 + "\n"}),
    ("binary-looking python", {"m.py": "\x00\x01\x02" * 1000}),
    ("an openapi file of one huge key", {"o.yaml": "openapi: 3.0.0\npaths:\n  /" + "a" * 900_000 + ":\n    get: {}\n"}),
])
def test_hostile_source_is_scanned_fast_and_never_raises(tmp_path: Path, name: str, files: dict[str, str]) -> None:
    root = write_tree(tmp_path / "src", files)
    start = time.monotonic()
    scan_all(root)
    assert time.monotonic() - start < 3.0 * MACHINE_FACTOR, name


def test_a_prefix_that_is_not_a_literal_is_remembered_as_unknown(tmp_path: Path) -> None:
    assert items_of(tmp_path / "a", {"m.py": 'app.include_router(r, prefix=settings.api_prefix)\n'}).prefix_unknown is True
    assert items_of(tmp_path / "b", {"m.py": 'router = APIRouter(prefix=PREFIX)\n'}).prefix_unknown is True
    assert items_of(tmp_path / "c", {"m.py": 'app.include_router(r, prefix="/v1")\nrouter = APIRouter(prefix="/x")\n'}).prefix_unknown is False
    assert items_of(tmp_path / "d", {"m.py": 'app.include_router(r)\nrouter = APIRouter()\n'}).prefix_unknown is False
