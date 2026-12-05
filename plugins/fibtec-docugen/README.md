# Fibtec DocuGen for Claude Code

[Fibtec DocuGen](https://docugen.fibtec.co.uk) reads a repository and delivers verified documentation:
API references, architecture overviews, onboarding guides and diagrams. This plugin lets Claude Code
answer three questions about your organisation's DocuGen account without leaving the terminal: *is my
setup working and what is my credit*, *where is my session*, and *what did it deliver*.

The plugin is [listed in the Claude directory](https://claude.ai/customize/plugins/id/6b9e6119-720f-4ee7-8d6c-2a8f1a7a4160%40anthropic-plugin-directory?via=directory); you can also install it from this repository, below.

**It is read-only.** It cannot upload your code, start a session, spend credit, delete anything or
download the documents. **DocuGen is in pilot and access is by request**: ask here,
<https://fibtec.co.uk/#contact>. Without access the tools say so, in one sentence.

This is the plugin for customers. The repository also holds `plugins/docugen-box`, the plugin the
documenting agent runs under inside DocuGen's own sandbox; it is not listed in the marketplace and
is not for you.

## Tools

| Tool | Does | Key scope |
|---|---|---|
| `docugen_billing` | The organisation's credit balance and whether pricing is on. Use it first: it shows that the key works. | `read` |
| `docugen_status` | One session's status and facts (give its id), or the ten newest sessions. | `read` |
| `docugen_delivery` | The facts of a finished session's delivery: status, documents and PDFs delivered, size, whether it is complete, when it expires. **Never the download link** (it is read from the session, so the key needs no more than `read`). | `read` |

Results are short text of facts: ids, statuses, counts, sizes, dates and prices. Never document
content, and never a message from DocuGen's servers: every failure is one fixed sentence.

The documents themselves are fetched in the DocuGen portal, or with the `docugen fetch` command of
the [`docugen-client`](https://github.com/fibtecltd/fibtec-docugen/tree/main/docugen-client) package
(the download link is a bearer credential, so this plugin does not hand it to the model). Starting a
session from Claude Code is not in this first release.

## Requirements

- Claude Code.
- [uv](https://docs.astral.sh/uv/) on your `PATH`. A "command not found" style failure is almost
  certainly a missing uv.
- **Python 3.11 or later, already installed.** The plugin starts its server with `--no-python-downloads`,
  so uv uses the Python it finds on your machine and never downloads one. With none (or only an older
  one) the server does not start and uv says "No interpreter found".
- Network access to PyPI on the first start: uv installs the server's locked dependencies (listed in
  `uv.lock`, every one with a prebuilt wheel: the launcher never builds anything). Linux (x86-64 and
  ARM), macOS (Intel and Apple silicon) and Windows (x86-64), with Python 3.11 to 3.13.
- A DocuGen organisation that has been enabled for the pilot, and an API key.

## Install

```
/plugin marketplace add fibtecltd/fibtec-docugen-plugin
/plugin install fibtec-docugen@fibtec-docugen
```

On Claude Code 2.1.275 or later, one step: `/plugin install fibtec-docugen --marketplace fibtecltd/fibtec-docugen-plugin`.

Claude Code asks for your DocuGen API key during the install. It is stored as a sensitive plugin
setting and passed to this plugin's server as an environment variable (`CLAUDE_PLUGIN_OPTION_API_KEY`,
set by the plugin's manifest from that setting). No tool takes a key as an argument and none returns it.

## Your key

An owner of your organisation makes it on the **API keys page** of the DocuGen portal
(<https://docugen.fibtec.co.uk>). The portal shows it once. Give it **the scope `read` and no other**: it
cannot spend credit and it cannot download a document, so a leaked key can read facts and nothing
more. It looks like `dgk_<id>_<secret>`. Revoke it on the same page whenever you like; a revoked key
is refused on its next call.

## Use

Ask in plain words. For example:

- "Check my DocuGen setup." (`docugen_billing`)
- "What state are my DocuGen sessions in?" (`docugen_status`)
- "Did session 3f2b8c1e-… finish, and was it complete?" (`docugen_status`, then `docugen_delivery`)

## If it does not work

| What Claude says | What it means |
|---|---|
| "DocuGen is in pilot: access is by request." | Your organisation is not enabled yet. Ask at <https://fibtec.co.uk/#contact>. Nothing is wrong with the plugin. |
| "No DocuGen API key is set." | Enter the key in the plugin's settings. |
| "DocuGen refused the API key." | DocuGen gives one answer for every cause: unknown, revoked or expired key, the scope `read` that every tool needs, or too many calls. Check the key on the portal's API keys page. |
| "Pricing is not on for this organisation yet." | Normal in the pilot: there is no credit to show. |
| "DocuGen has no such session…" | The id is wrong, belongs to someone else, or its result has expired (results are kept for seven days). |
| "DocuGen could not be reached." | A network failure on your side. |

## What it runs, sends and stores

- **Runs:** the Python code in this plugin's own `docugen_mcp/` folder, started by `server.py` as
  `uv run --directory ${CLAUDE_PLUGIN_ROOT} --project ${CLAUDE_PLUGIN_ROOT} --frozen --isolated --no-dev
  --no-build --no-config --no-python-downloads ${CLAUDE_PLUGIN_ROOT}/server.py`: a Python process on your
  machine that Claude Code starts and stops. Its third-party dependencies (`mcp`, `anyio`, `httpx`,
  `docugen-client` and what they need) are the exact versions locked, with hashes, in `uv.lock`.
  Nothing else is downloaded, built or run.
- **Sends:** to `https://api.docugen.fibtec.co.uk/v1` and nowhere else (redirects are not followed):
  your key as a bearer token, and a session id when you ask about one. Never source code, file
  names, paths or anything else from your machine. DocuGen sees the label `docugen-client` as the
  program.
- **Stores:** nothing. No file, cache or log is written. Claude Code keeps the key in its own
  credential store for plugin settings.
- **Returns to Claude:** only the facts listed above, each checked against the shape DocuGen's API
  defines before it is shown; anything that does not fit is left out.
- **What DocuGen does with data** is in its [privacy policy](https://docugen.fibtec.co.uk/privacy.html)
  and [terms](https://docugen.fibtec.co.uk/terms.html).

## For developers

The tests are not in this folder (the plugin directory reads this path and nothing else): they are in
`tests/plugin_docugen/` at the repository root. They run the real server over stdio against a stand-in
key API, on the environment the launcher builds, from the repository root:

```bash
uv run --project plugins/fibtec-docugen --frozen --isolated --no-dev --no-build --no-config \
  --no-python-downloads --with pytest python -m pytest tests/plugin_docugen -o addopts=-q
```

To start the server by hand (it speaks MCP over standard input and output, so use an MCP client):

```bash
CLAUDE_PLUGIN_OPTION_API_KEY=YOUR_API_KEY uv run --project plugins/fibtec-docugen --frozen \
  --no-dev plugins/fibtec-docugen/server.py
```

`DOCUGEN_BASE_URL` overrides the address, for tests: it must be `https` (or `http` on localhost),
with no user name, password, query or fragment. The plugin never sets it.

### Changing it

- **A dependency:** edit `pyproject.toml`, run `uv lock`, and commit both. A test holds the lock file
  to `pyproject.toml` and checks that every locked package has a wheel on every supported platform
  (the launcher passes `--no-build`). `cryptography` is held below 49 because from 49 it has no macOS
  Intel wheel.
- **The version:** it is the same number in `pyproject.toml`, `.claude-plugin/plugin.json` and
  `docugen_mcp/__init__.py` (and `uv lock` records it); a test holds them together.
- **There is no package to publish.** The plugin runs the code in this folder, so a change ships by
  being merged and, for the directory, resubmitted.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
