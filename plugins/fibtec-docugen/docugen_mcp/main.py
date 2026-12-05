"""docugen_mcp.main -- the MCP server: three read-only tools over DocuGen's key API.

Reasoning:
- Same shape as pyvar-mcp: `mcp.server.lowlevel.Server` with `on_list_tools` and `on_call_tool`,
  over stdio, a tool call run in a worker thread (`anyio.to_thread`) so a slow answer from
  DocuGen never blocks the protocol loop. A failure is a normal tool result (`isError`), not a
  raised exception that would look like this server is broken.
- The three tools are `docugen_billing`, `docugen_status` and `docugen_delivery`, all marked
  read-only. None takes a key, an address, a path or a URL: the key comes from the environment
  (config.py), the only free text is a session id, and that is checked to be a lower-case
  hyphenated UUID before any request is made (and is not echoed when it is not).
- Standard output carries MCP frames and nothing else: nothing here prints, and the one library
  that logs requests (httpx) is held to warnings. No value is ever logged.
- No key is needed to start the server or to list its tools; a call without one says what to do.
"""

from __future__ import annotations

import logging
from typing import Any

import anyio
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from docugen_mcp import __version__, tools
from docugen_mcp.config import Settings
from docugen_mcp.render import SESSION_ID

SERVER_NAME = "docugen-mcp"

INSTRUCTIONS = (
    "Read-only access to Fibtec's DocuGen: the organisation's credit, the status of "
    "documentation sessions and the facts of a finished delivery. These tools cannot upload, "
    "start, spend, delete or download anything; the documents are fetched in the DocuGen "
    "portal or with the docugen command. Session ids come from docugen_status."
)

BAD_SESSION_ID = (
    "session_id must be a session id as docugen_status lists them: a lower-case hyphenated "
    "UUID. Call docugen_status with no arguments to list the sessions."
)
NO_ARGUMENTS = "That tool takes no arguments."
UNKNOWN_ARGUMENTS = "That tool does not take those arguments."
UNKNOWN_TOOL = (
    "There is no such tool. The tools are docugen_billing, docugen_status and docugen_delivery."
)

_READ_ONLY = types.ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

_SESSION_ID_PROPERTY: dict[str, Any] = {
    "type": "string",
    "description": "A session id: a lower-case hyphenated UUID, as docugen_status lists them.",
}


def tool_list() -> list[types.Tool]:
    return [
        types.Tool(
            name="docugen_billing",
            title="DocuGen credit",
            description=(
                "Shows the DocuGen organisation's credit balance and whether pricing is on. "
                "Use it first to check that the plugin is set up: it needs a key with the "
                "read scope. Read-only and free."
            ),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            annotations=_READ_ONLY,
        ),
        types.Tool(
            name="docugen_status",
            title="DocuGen session status",
            description=(
                "Shows the status of one DocuGen documentation session (given its id), or, "
                "with no id, lists the ten newest sessions with their status. Facts only: "
                "status, counts, sizes, dates and the price charged, never document content. "
                "Needs a key with the read scope. Read-only and free."
            ),
            input_schema={
                "type": "object",
                "properties": {"session_id": _SESSION_ID_PROPERTY},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY,
        ),
        types.Tool(
            name="docugen_delivery",
            title="DocuGen delivery facts",
            description=(
                "Shows the facts of a finished DocuGen session's delivery: status, how many "
                "documents and PDFs, the size of the result, whether it is complete and when "
                "it expires. It never asks for or returns a download link or any content: the "
                "files are fetched in the DocuGen portal or with `docugen fetch`. Needs a key "
                "with the read scope. Read-only and free."
            ),
            input_schema={
                "type": "object",
                "properties": {"session_id": _SESSION_ID_PROPERTY},
                "required": ["session_id"],
                "additionalProperties": False,
            },
            annotations=_READ_ONLY,
        ),
    ]


def _error(text: str) -> tools.Reply:
    return tools.Reply(text, is_error=True)


def _parse_session_id(value: object) -> str | None:
    """`value` as a session id (lower-cased, trimmed), or None when it is not one."""
    if not isinstance(value, str):
        return None
    candidate = value.strip().lower()
    return candidate if SESSION_ID.fullmatch(candidate) else None


def run_tool(settings: Settings, name: str, arguments: dict[str, Any]) -> tools.Reply:
    """Check a call's arguments, then run it. Blocking: it makes the HTTP request.

    Nothing the model sent is echoed in a refusal, and a bad argument costs no request.
    """
    if name == "docugen_billing":
        return _error(NO_ARGUMENTS) if arguments else tools.billing(settings)
    if name not in ("docugen_status", "docugen_delivery"):
        return _error(UNKNOWN_TOOL)
    if set(arguments) - {"session_id"}:
        return _error(UNKNOWN_ARGUMENTS)

    given = arguments.get("session_id")
    if name == "docugen_delivery":
        session_id = _parse_session_id(given)
        return (
            _error(BAD_SESSION_ID) if session_id is None else tools.delivery(settings, session_id)
        )
    if given is None or (isinstance(given, str) and not given.strip()):
        return tools.status(settings, None)  # no id: the newest sessions
    session_id = _parse_session_id(given)
    return _error(BAD_SESSION_ID) if session_id is None else tools.status(settings, session_id)


def build_server(settings: Settings | None = None) -> Server:
    settings = Settings.from_env() if settings is None else settings

    async def handle_list_tools(
        ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tool_list())

    async def handle_call_tool(
        ctx: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        reply = await anyio.to_thread.run_sync(
            run_tool, settings, params.name, dict(params.arguments or {})
        )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=reply.text)],
            is_error=reply.is_error,
        )

    return Server(
        SERVER_NAME,
        version=__version__,
        instructions=INSTRUCTIONS,
        on_list_tools=handle_list_tools,
        on_call_tool=handle_call_tool,
    )


async def _amain() -> None:
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    # httpx writes one INFO line per request; hold it (and httpcore) to warnings so that nothing
    # about a request is logged even if something configures logging in this process.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        anyio.run(_amain)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
