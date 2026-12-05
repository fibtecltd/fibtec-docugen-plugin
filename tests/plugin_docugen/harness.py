"""tests/harness.py -- run the REAL server as a subprocess over stdio and talk to it.

Two ways, both against `python -m docugen_mcp` in a child process:
- `run`: the mcp client SDK (`ClientSession` over `stdio_client`), which is what Claude Code is.
- `raw_frames`: JSON-RPC lines written to the child's stdin and every line of its standard output
  read back, to prove that standard output carries MCP frames and nothing else.

The child's environment is built here, from nothing: a PATH, a throwaway HOME, the source tree
on PYTHONPATH, and the DOCUGEN_* variables the test names. Nothing of the test runner's own
environment (proxies, credentials) reaches it.

**The key never reaches a result or a log, and `run` checks it every time**: after each session
it fails the test, without printing either side, if the key is in any tool result, in the tool
list, or in what the child wrote to standard error.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "fibtec-docugen"


def child_env(extra: dict[str, str], home: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": home,
        "PYTHONPATH": str(PLUGIN_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    env.update(extra)
    return env


@dataclass
class Reply:
    text: str
    is_error: bool
    dump: str  # the whole result as JSON, for the leak check


@dataclass
class Session:
    tools: list[Any] = field(default_factory=list)
    replies: list[Reply] = field(default_factory=list)
    stderr: str = ""
    server_info: Any = None

    @property
    def only(self) -> Reply:
        assert len(self.replies) == 1
        return self.replies[0]


def assert_absent(secret: str | None, **places: str) -> None:
    """Fail, naming only the place and never the value, if `secret` is in any of the texts."""
    if not secret:
        return
    for place, text in places.items():
        if secret in text:
            raise AssertionError(f"a value that must not appear is in {place}")


async def _converse(
    env: dict[str, str], calls: Sequence[tuple[str, dict[str, Any]]], errlog: Any
) -> Session:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "docugen_mcp"], env=env, cwd=PLUGIN_DIR
    )
    out = Session()
    async with stdio_client(params, errlog=errlog) as (read, write):
        async with ClientSession(read, write) as client:
            init = await asyncio.wait_for(client.initialize(), timeout=30)
            out.server_info = init
            listing = await asyncio.wait_for(client.list_tools(), timeout=30)
            out.tools = list(listing.tools)
            for name, arguments in calls:
                result = await asyncio.wait_for(client.call_tool(name, arguments), timeout=60)
                texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
                out.replies.append(
                    Reply(
                        text="\n".join(texts),
                        is_error=bool(result.is_error),
                        dump=result.model_dump_json(),
                    )
                )
    return out


def run(
    calls: Sequence[tuple[str, dict[str, Any]]],
    *,
    key: str | None,
    base_url: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> Session:
    """Start the server with `key` (None: no key variable at all), make the calls, return all."""
    env: dict[str, str] = {}
    if key is not None:
        env["CLAUDE_PLUGIN_OPTION_API_KEY"] = key
    if base_url is not None:
        env["DOCUGEN_BASE_URL"] = base_url
    env.update(extra_env or {})
    with (
        tempfile.TemporaryDirectory() as home,
        tempfile.TemporaryFile("w+", encoding="utf-8") as err,
    ):
        session = asyncio.run(_converse(child_env(env, home), calls, err))
        err.seek(0)
        session.stderr = err.read()
    assert_absent(
        key,
        **{
            "the tool list": json.dumps([t.model_dump(mode="json") for t in session.tools]),
            "standard error": session.stderr,
            **{f"reply {i}": r.dump for i, r in enumerate(session.replies)},
        },
    )
    return session


def raw_frames(
    messages: Sequence[dict[str, Any]], *, key: str | None, base_url: str, expect_ids: set[int]
) -> tuple[list[str], str]:
    """Send JSON-RPC `messages`, wait for a reply to every id in `expect_ids`, close stdin and
    return (every line the child wrote to stdout, everything it wrote to stderr)."""
    env: dict[str, str] = {"DOCUGEN_BASE_URL": base_url}
    if key is not None:
        env["CLAUDE_PLUGIN_OPTION_API_KEY"] = key
    with tempfile.TemporaryDirectory() as home:
        child = subprocess.Popen(  # noqa: S603 -- our own interpreter and module
            [sys.executable, "-m", "docugen_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=child_env(env, home),
            cwd=PLUGIN_DIR,
        )
        watchdog = threading.Timer(60, child.kill)
        watchdog.start()
        try:
            assert child.stdin is not None and child.stdout is not None
            for message in messages:
                child.stdin.write(json.dumps(message) + "\n")
            child.stdin.flush()
            lines: list[str] = []
            waiting = set(expect_ids)
            while waiting:
                line = child.stdout.readline()
                if not line:
                    break
                lines.append(line)
                try:
                    waiting.discard(json.loads(line).get("id"))
                except (ValueError, AttributeError):
                    pass  # not a frame: the test's assertions on `lines` will say so
            child.stdin.close()
            lines.extend(child.stdout.readlines())  # whatever else it wrote before it ended
            child.wait(timeout=30)
            assert child.stderr is not None
            return lines, child.stderr.read()
        finally:
            watchdog.cancel()
            child.kill()
            child.wait()
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()
