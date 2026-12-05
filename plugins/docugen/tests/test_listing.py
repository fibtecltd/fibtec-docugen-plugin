"""The listing and the release: what the manifest, the marketplace and the workflow promise.

Plain reads of files in this repository, no network. They hold the decisions that a person who
edits one file would not notice breaking in another: the version in three places, the exact pin,
the one entry in the marketplace, the key's path from the settings to the server, and that this
package can never write, print or log.
"""

from __future__ import annotations

import ast
import json
import re
import struct
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import docugen_mcp

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
MANIFEST = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
PYPROJECT = tomllib.loads((PLUGIN / "pyproject.toml").read_text(encoding="utf-8"))
PUBLISH = (REPO / ".github" / "workflows" / "docugen-mcp-publish.yml").read_text(encoding="utf-8")
CI = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
PACKAGE_FILES = sorted((PLUGIN / "docugen_mcp").glob("*.py"))
# what the tools leave behind in a working tree (all ignored by git)
CACHES = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "build", "dist"}


# ── one version, in three places, pinned exactly ───────────────────────────────────────────────


def test_the_version_is_the_same_in_pyproject_and_the_manifest_and_the_launcher_pins_it():
    version = PYPROJECT["project"]["version"]

    assert MANIFEST["version"] == version
    assert MANIFEST["mcpServers"]["docugen"]["args"] == [f"docugen-mcp=={version}"]
    assert MANIFEST["mcpServers"]["docugen"]["command"] == "uvx"


def test_the_installed_package_reports_the_version_it_was_built_with():
    try:
        installed = metadata.version("docugen-mcp")
    except metadata.PackageNotFoundError:
        pytest.skip("docugen-mcp is not installed here (a source tree)")
    assert installed == PYPROJECT["project"]["version"] == docugen_mcp.__version__


def test_the_dependencies_are_pinned_in_the_style_of_pyvar_mcp():
    dependencies = PYPROJECT["project"]["dependencies"]

    assert "mcp>=2.1.0,<3" in dependencies
    assert "docugen-client>=0.1.0,<0.2" in dependencies
    assert PYPROJECT["project"]["scripts"] == {"docugen-mcp": "docugen_mcp.main:main"}


def test_the_publish_workflow_is_the_tag_to_version_check_pyvar_has():
    assert 'tags:\n      - "docugen-mcp-v*"' in PUBLISH
    assert "id-token: write" in PUBLISH and "environment: pypi" in PUBLISH
    for check in (
        'removeprefix("docugen-mcp-v")',
        "plugins/docugen/pyproject.toml",
        "plugins/docugen/.claude-plugin/plugin.json",
        'manifest["mcpServers"]["docugen"]["args"]',
        "docugen-mcp=={version}",
    ):
        assert check in PUBLISH
    # it does not release before the library it needs is on PyPI
    assert "pip" in PUBLISH and "download" in PUBLISH and "docugen-client" in PUBLISH
    needed, build = "docugen-client that this release needs", "- name: Build\n"
    assert PUBLISH.index(needed) < PUBLISH.index(build)


def test_ci_runs_the_servers_tests_and_validates_the_listing_without_renaming_its_jobs():
    assert "name: Test the validators, the plugin and its script" in CI
    assert "name: claude plugin validate --strict" in CI
    assert "python -m pytest plugins/docugen/tests" in CI
    assert 'claude" plugin validate . --strict' in CI
    assert "plugin validate plugins/docugen --strict" in CI
    assert "plugin validate plugins/docugen-box --strict" in CI


# ── the manifest ───────────────────────────────────────────────────────────────────────────────


def test_the_manifest_has_the_listing_fields_the_owner_decided():
    assert MANIFEST["name"] == "docugen"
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
    option = MANIFEST["userConfig"]["docugen_api_key"]

    assert option["type"] == "string"
    assert option["sensitive"] is True and option["required"] is True
    assert "scope read only" in option["description"]
    assert "API keys page" in option["description"]
    assert MANIFEST["mcpServers"]["docugen"]["env"] == {
        "DOCUGEN_API_KEY": "${user_config.docugen_api_key}"
    }
    assert set(MANIFEST["userConfig"]) == {"docugen_api_key"}
    assert set(MANIFEST["mcpServers"]) == {"docugen"}


def test_the_icon_is_a_square_png_inside_the_plugin_named_by_a_path():
    assert MANIFEST["icon"] == "./.claude-plugin/icon.png"
    data = (PLUGIN / ".claude-plugin" / "icon.png").read_bytes()

    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height and 512 <= width <= 2048
    assert len(data) < 2_000_000


def test_the_licence_is_the_repositorys():
    assert (PLUGIN / "LICENSE").read_bytes() == (REPO / "LICENSE").read_bytes()


def test_the_plugin_folder_holds_the_plugin_and_nothing_else():
    here = {
        p.name
        for p in PLUGIN.iterdir()
        if p.name not in CACHES and not p.name.endswith(".egg-info")
    }

    assert here == {
        ".claude-plugin",
        "LICENSE",
        "README.md",
        "docugen_mcp",
        "pyproject.toml",
        "tests",
    }
    inside = sorted(p.name for p in (PLUGIN / ".claude-plugin").iterdir())
    assert inside == ["icon.png", "plugin.json"]


# ── the marketplace, and the box staying out of it ─────────────────────────────────────────────


def test_the_marketplace_lists_the_customer_plugin_and_only_it():
    marketplace = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text("utf-8"))

    assert marketplace["name"] == "fibtec-docugen"
    assert [(p["name"], p["source"]) for p in marketplace["plugins"]] == [
        ("docugen", "./plugins/docugen")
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
    for path in PLUGIN.rglob("*"):
        if not path.is_file() or path.suffix == ".png" or CACHES & set(path.parts):
            continue
        if any(part.endswith(".egg-info") for part in path.parts):
            continue
        scanned += 1
        assert not shape.search(path.read_text(encoding="utf-8")), path.name
    assert scanned >= 12
    for workflow in (REPO / ".github" / "workflows").glob("*.yml"):
        assert not shape.search(workflow.read_text(encoding="utf-8")), workflow.name
