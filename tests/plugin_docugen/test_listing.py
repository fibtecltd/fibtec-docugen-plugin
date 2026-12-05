"""The listing: what the manifest, the marketplace, the launcher and the lock file promise.

Plain reads of files in this repository, no network. They hold the decisions that a person who
edits one file would not notice breaking in another: the version in three places, the launcher
exactly as the plugin directory asks for it, the key's path from the settings to the server, the
lock file against `pyproject.toml`, a wheel for every locked package on every platform the plugin
supports (the launcher runs with `--no-build`), the one entry in the marketplace, and that this
package can never write, print or log.
"""

from __future__ import annotations

import ast
import json
import re
import struct
import tomllib
from pathlib import Path

import pytest

import docugen_mcp

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "plugins" / "fibtec-docugen"
MANIFEST = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
PYPROJECT = tomllib.loads((PLUGIN / "pyproject.toml").read_text(encoding="utf-8"))
LOCK = tomllib.loads((PLUGIN / "uv.lock").read_text(encoding="utf-8"))
CI = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
PACKAGE_FILES = sorted((PLUGIN / "docugen_mcp").glob("*.py"))
# what the tools leave behind in a working tree (all ignored by git)
CACHES = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "build", "dist", ".venv"}

ROOT = "${CLAUDE_PLUGIN_ROOT}"
# the launcher as the plugin directory asks for it: the code that runs is the code in this folder,
# on the locked dependencies, with nothing built, nothing downloaded and no configuration read
LAUNCHER = [
    "run",
    "--directory",
    ROOT,
    "--project",
    ROOT,
    "--frozen",
    "--isolated",
    "--no-dev",
    "--no-build",
    "--no-config",
    "--no-python-downloads",
    f"{ROOT}/server.py",
]
# the platforms a customer can be on, for the wheel check (Python 3.11 to 3.13)
PLATFORMS = {
    "linux x86_64": r"(manylinux|musllinux).*x86_64",
    "linux aarch64": r"(manylinux|musllinux).*aarch64",
    "macOS arm64": r"macosx.*(arm64|universal2)",
    "macOS x86_64": r"macosx.*(x86_64|universal2)",
    "windows amd64": r"win_amd64",
}
PYTHONS = (11, 12, 13)
WINDOWS_ONLY = {"pywin32"}  # a dependency of mcp under `sys_platform == 'win32'`


def _package(name: str) -> dict:
    return next(p for p in LOCK["package"] if p["name"] == name)


# ── one version, the launcher, and the code that runs ──────────────────────────────────────────


def test_the_version_is_the_same_in_pyproject_the_manifest_and_the_code():
    assert PYPROJECT["project"]["version"] == MANIFEST["version"] == docugen_mcp.__version__
    assert _package("fibtec-docugen")["version"] == MANIFEST["version"]


def test_the_launcher_is_exactly_the_one_the_directory_asks_for():
    server = MANIFEST["mcpServers"]["docugen"]

    assert server["command"] == "uv"
    assert server["args"] == LAUNCHER
    assert set(server) == {"command", "args", "env"}


def test_the_launcher_starts_the_code_in_this_folder_and_nothing_else():
    tree = ast.parse((PLUGIN / "server.py").read_text(encoding="utf-8"))
    imports = [
        (node.module, [alias.name for alias in node.names])
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    ]

    assert imports == [("docugen_mcp.main", ["main"])]
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
    assert (PLUGIN / "docugen_mcp" / "main.py").is_file()


def test_the_project_is_a_bare_virtual_one_with_pinned_dependencies_and_nothing_to_build():
    assert "build-system" not in PYPROJECT  # nothing is built or installed: run in place
    assert "scripts" not in PYPROJECT["project"]
    assert PYPROJECT["project"]["requires-python"] == ">=3.11"
    assert sorted(PYPROJECT["project"]["dependencies"]) == [
        "anyio==4.16.0",
        "docugen-client>=0.1.0,<0.2",
        "httpx==0.29.0",
        "mcp==2.3.0",
    ]
    assert _package("fibtec-docugen")["source"] == {"virtual": "."}


def test_the_lock_file_agrees_with_pyproject():
    requires = {r["name"]: r for r in _package("fibtec-docugen")["metadata"]["requires-dist"]}

    assert LOCK["requires-python"] == PYPROJECT["project"]["requires-python"]
    assert set(requires) == {"anyio", "docugen-client", "httpx", "mcp"}
    assert requires["mcp"]["specifier"] == "==2.3.0"
    assert requires["anyio"]["specifier"] == "==4.16.0"
    assert requires["httpx"]["specifier"] == "==0.29.0"
    assert requires["docugen-client"]["specifier"] == ">=0.1.0,<0.2"
    assert _package("docugen-client")["version"].startswith("0.1.")
    constraints = PYPROJECT["tool"]["uv"]["constraint-dependencies"]
    assert constraints == ["cryptography<49"]  # the last with macOS Intel wheels
    assert _package("cryptography")["version"].split(".")[0] in {"46", "47", "48"}


def test_every_locked_package_comes_from_pypi_with_hashes():
    for package in LOCK["package"]:
        if package["name"] == "fibtec-docugen":
            continue
        assert package["source"] == {"registry": "https://pypi.org/simple"}, package["name"]
        for wheel in package.get("wheels", []):
            assert wheel["hash"].startswith("sha256:"), package["name"]


def test_every_locked_package_has_a_wheel_on_every_platform_because_the_launcher_never_builds():
    problems = []
    for package in LOCK["package"]:
        name = package["name"]
        if name == "fibtec-docugen":
            continue
        wheels = [w["url"].rsplit("/", 1)[-1] for w in package.get("wheels", [])]
        if not wheels:
            problems.append((name, "no wheel at all"))
        elif not any(w.endswith("-py3-none-any.whl") for w in wheels):
            windows = {"windows amd64": PLATFORMS["windows amd64"]}
            platforms = windows if name in WINDOWS_ONLY else PLATFORMS
            for minor in PYTHONS:
                for label, pattern in platforms.items():
                    if not any(re.search(pattern, w) and _runs_on(w, minor) for w in wheels):
                        problems.append((name, f"python 3.{minor}", label))
    assert problems == []


def _runs_on(wheel: str, minor: int) -> bool:
    """Is this wheel for CPython 3.`minor`: its own tag, or a stable-ABI one that starts at or
    below it?"""
    if f"-cp3{minor}-" in wheel:
        return True
    start = re.search(r"-cp3(\d+)-abi3-", wheel)
    return bool(start) and int(start.group(1)) <= minor


# ── the manifest ───────────────────────────────────────────────────────────────────────────────


def test_the_manifest_has_the_listing_fields_the_owner_decided():
    assert MANIFEST["name"] == "fibtec-docugen"
    assert MANIFEST["displayName"] == "Fibtec DocuGen"
    assert MANIFEST["author"]["name"] == "Fibtec Limited"
    assert MANIFEST["license"] == "Apache-2.0"
    assert MANIFEST["homepage"] == "https://docugen.fibtec.co.uk"
    assert MANIFEST["repository"] == "https://github.com/fibtecltd/fibtec-docugen-plugin"
    assert MANIFEST["documentationUrl"] == "https://docugen.fibtec.co.uk/api-docs.html"
    assert MANIFEST["supportUrl"] == "https://github.com/fibtecltd/fibtec-docugen-plugin/issues"
    assert MANIFEST["privacyPolicyUrl"] == "https://docugen.fibtec.co.uk/privacy.html"
    assert MANIFEST["termsOfServiceUrl"] == "https://docugen.fibtec.co.uk/terms.html"
    assert "access is by request" in MANIFEST["description"]


def test_the_key_reaches_the_server_only_through_a_sensitive_user_option():
    option = MANIFEST["userConfig"]["api_key"]

    assert option["type"] == "string"
    assert option["sensitive"] is True and option["required"] is True
    assert "scope read only" in option["description"]
    assert "API keys page" in option["description"]
    assert MANIFEST["mcpServers"]["docugen"]["env"] == {
        "CLAUDE_PLUGIN_OPTION_API_KEY": "${user_config.api_key}"
    }
    assert set(MANIFEST["userConfig"]) == {"api_key"}
    assert set(MANIFEST["mcpServers"]) == {"docugen"}


def test_the_old_key_variable_is_named_nowhere_in_the_plugin_or_the_readme():
    for path in [*PLUGIN.rglob("*"), REPO / "README.md"]:
        if not path.is_file() or path.suffix == ".png" or CACHES & set(path.parts):
            continue
        assert "DOCUGEN_API_KEY" not in path.read_text(encoding="utf-8"), path.name


def test_the_icon_is_a_square_png_inside_the_plugin_named_by_a_path():
    assert MANIFEST["icon"] == "./.claude-plugin/icon.png"
    data = (PLUGIN / ".claude-plugin" / "icon.png").read_bytes()

    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height and 512 <= width <= 2048
    assert len(data) < 2_000_000


def test_nothing_in_the_plugin_names_the_icon_except_the_manifest():
    for path in PLUGIN.rglob("*"):
        if not path.is_file() or path.suffix == ".png" or CACHES & set(path.parts):
            continue
        if path.name == "plugin.json":
            continue
        assert "icon.png" not in path.read_text(encoding="utf-8"), path.name


def test_the_licence_is_the_repositorys():
    assert (PLUGIN / "LICENSE").read_bytes() == (REPO / "LICENSE").read_bytes()


def test_the_plugin_folder_holds_the_plugin_and_nothing_else():
    here = {p.name for p in PLUGIN.iterdir() if p.name not in CACHES}

    assert here == {
        ".claude-plugin",
        "LICENSE",
        "README.md",
        "docugen_mcp",
        "pyproject.toml",
        "server.py",
        "uv.lock",
    }
    inside = sorted(p.name for p in (PLUGIN / ".claude-plugin").iterdir())
    assert inside == ["icon.png", "plugin.json"]
    # the tests live outside the plugin path (the directory reads that path and nothing else)
    assert (REPO / "tests" / "plugin_docugen" / "test_listing.py").is_file()


# ── CI, the marketplace, and the box staying out of it ─────────────────────────────────────────


def test_ci_runs_the_plugin_tests_on_the_locked_environment_without_renaming_its_jobs():
    assert "name: Test the validators, the plugin and its script" in CI
    assert "name: claude plugin validate --strict" in CI
    assert "tests/plugin_docugen" in CI
    assert "--frozen" in CI and "--no-build" in CI
    assert 'claude" plugin validate . --strict' in CI
    assert "plugin validate plugins/fibtec-docugen --strict" in CI
    assert "plugin validate plugins/docugen-box --strict" in CI


def test_there_is_no_pypi_release_of_this_plugin_to_make():
    # the plugin runs the code in this folder; the docugen-mcp package of 2026-12-05 is not run
    assert not (REPO / ".github" / "workflows" / "docugen-mcp-publish.yml").exists()
    assert "pypi" not in json.dumps(MANIFEST).lower()


def test_the_marketplace_lists_the_customer_plugin_and_only_it():
    marketplace = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text("utf-8"))

    assert marketplace["name"] == "fibtec-docugen"
    assert [(p["name"], p["source"]) for p in marketplace["plugins"]] == [
        ("fibtec-docugen", "./plugins/fibtec-docugen")
    ]
    assert "docugen-box" not in json.dumps(marketplace)
    assert (REPO / "plugins" / "docugen-box").is_dir()  # still there, and not listed


# ── what this package may never do ─────────────────────────────────────────────────────────────


def _calls(tree: ast.AST) -> list[str]:
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            names.append(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return names


def _imports(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
    return names


@pytest.mark.parametrize("path", PACKAGE_FILES, ids=lambda p: p.name)
def test_the_package_never_prints_logs_writes_a_file_or_starts_a_process(path):
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)

    assert not set(_calls(tree)) & {
        "print",
        "open",
        "write",
        "write_text",
        "write_bytes",
        "mkdir",
        "makedirs",
        "debug",
        "info",
        "warning",
        "error",
        "exception",
        "critical",
    }
    assert not any(
        name.split(".")[0] in {"subprocess", "shutil", "tempfile", "pickle", "socket", "requests"}
        or name == "urllib.request"
        for name in _imports(tree)
    )
    assert "sys.stdout" not in text and "sys.stderr" not in text


def test_the_only_calls_the_tools_make_to_the_client_are_three_reads():
    tree = ast.parse((PLUGIN / "docugen_mcp" / "tools.py").read_text(encoding="utf-8"))
    on_client = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "client"
    }

    # never get_delivery: that route needs the delivery scope, which can download the result
    assert on_client == {"billing", "get_session", "list_sessions"}


def test_the_download_object_is_never_read_by_the_renderer():
    tree = ast.parse((PLUGIN / "docugen_mcp" / "render.py").read_text(encoding="utf-8"))
    strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    # `download` appears in docstrings and in the sentence that says the link is withheld, but
    # never as a key that is looked up
    assert "download" not in strings and "url" not in strings


def test_no_key_shaped_string_is_committed_anywhere_in_the_plugin():
    shape = re.compile(r"dgk_[A-Za-z0-9_-]{16,}")
    scanned = 0
    for path in [*PLUGIN.rglob("*"), *(REPO / "tests" / "plugin_docugen").rglob("*")]:
        if not path.is_file() or path.suffix == ".png" or CACHES & set(path.parts):
            continue
        scanned += 1
        assert not shape.search(path.read_text(encoding="utf-8")), path.name
    assert scanned >= 12
    for workflow in (REPO / ".github" / "workflows").glob("*.yml"):
        assert not shape.search(workflow.read_text(encoding="utf-8")), workflow.name
