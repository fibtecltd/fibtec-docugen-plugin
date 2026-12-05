"""The plugin's entry point: starts the server in `docugen_mcp/`, which sits next to this file.

`plugin.json` runs it as `uv run --directory ${CLAUDE_PLUGIN_ROOT} --project ${CLAUDE_PLUGIN_ROOT}
--frozen --isolated --no-dev --no-build --no-config --no-python-downloads
${CLAUDE_PLUGIN_ROOT}/server.py`, so what runs is this repository's code on the dependencies locked
in `uv.lock`, with nothing downloaded from anywhere else. Python puts this file's folder first on
`sys.path`, which is how `docugen_mcp` is found: it is not installed.
"""

from docugen_mcp.main import main

if __name__ == "__main__":
    main()
