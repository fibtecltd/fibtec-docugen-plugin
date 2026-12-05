"""docugen-mcp: a read-only MCP server for Fibtec's DocuGen."""

from importlib import metadata

try:
    __version__ = metadata.version("docugen-mcp")
except metadata.PackageNotFoundError:  # a source tree that was never installed
    __version__ = "dev"
