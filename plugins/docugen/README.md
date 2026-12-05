# DocuGen for Claude Code (`docugen-mcp`)

[Fibtec DocuGen](https://docugen.fibtec.co.uk) reads a repository and delivers verified documentation:
API references, architecture overviews, onboarding guides and diagrams. This plugin lets Claude Code
answer three questions about your organisation's DocuGen account without leaving the terminal: *is my
setup working and what is my credit*, *where is my session*, and *what did it deliver*.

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

- Claude Code, and [uv](https://docs.astral.sh/uv/) on your `PATH`: the plugin starts its server with
  `uvx`, which downloads it from PyPI on first use. A "command not found" style failure is almost
  certainly a missing uv. No uv? `pip install docugen-mcp` and change the plugin's `mcpServers`
  command to `docugen-mcp` (with no `args`).
- A DocuGen organisation that has been enabled for the pilot, and an API key.

## Install

```
/plugin marketplace add fibtecltd/fibtec-docugen-plugin
/plugin install docugen@fibtec-docugen
```

On Claude Code 2.1.275 or later, one step: `/plugin install docugen --marketplace fibtecltd/fibtec-docugen-plugin`.

Claude Code asks for your DocuGen API key during the install. It is stored as a sensitive plugin
setting and passed to this plugin's server as an environment variable. No tool takes a key as an
argument and none returns it.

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

- **Runs:** `uvx docugen-mcp==0.1.0`, a Python process on your machine that Claude Code starts and
  stops. The version is pinned exactly.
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

`DOCUGEN_BASE_URL` overrides the address, for tests: it must be `https` (or `http` on localhost),
with no user name, password, query or fragment. The plugin never sets it.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install --no-deps "docugen-client @ git+https://github.com/fibtecltd/fibtec-docugen@main#subdirectory=docugen-client"
pip install "mcp>=2.1.0,<3" "anyio>=4.0" "httpx>=0.27.0" "pytest>=8" ruff
pip install --no-deps -e .
pytest tests            # the real server over stdio, against a stand-in key API
ruff check .
```

### Releasing

`docugen-mcp` is published to PyPI by `.github/workflows/docugen-mcp-publish.yml` when a
`docugen-mcp-v*` tag is pushed (Trusted Publishing; the PyPI project, with this repository,
workflow and the `pypi` environment registered as its publisher, is a one-time step that is the
owner's). The plugin starts the server with an exact pin, so a release changes three things
together: `version` in `pyproject.toml`, `version` in `.claude-plugin/plugin.json`, and the pin in
`mcpServers.docugen.args`. The workflow fails before building if the tag, those two versions and the
pin disagree.

**A release waits for `docugen-client` 0.1.0 on PyPI.** Today PyPI holds only a `0.0.1.dev0`
reservation of that name, and `docugen-mcp` depends on `docugen-client>=0.1.0,<0.2`: a published
`docugen-mcp` could not be installed, and PyPI never lets a version be uploaded again. The workflow
checks that a matching `docugen-client` is on PyPI before it builds. Until then the plugin is not
installable, and CI installs `docugen-client` from its repository instead. Tag the merge commit as
soon as it lands: until the tag's workflow has run, the pin names a version PyPI does not have.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
