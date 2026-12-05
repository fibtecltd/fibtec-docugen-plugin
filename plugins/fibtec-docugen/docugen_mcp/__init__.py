"""docugen_mcp: the read-only MCP server of the Fibtec DocuGen plugin.

The code is shipped in the plugin itself and started by `server.py` (see the plugin's
`.claude-plugin/plugin.json`); it is not installed from anywhere at run time except its locked
third-party dependencies (`uv.lock`). The version is the plugin's: `pyproject.toml`, `plugin.json`
and this constant say the same number, and a test holds them to it.
"""

__version__ = "0.1.0"
