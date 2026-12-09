# fibtec-docugen-plugin

Software Documentation as a Service (*Documentation that stays true to the code*): the parts of Fibtec DocuGen
that run next to the customer's source and decide what may enter and leave a documentation session. The service
itself (ingest, delivery, orchestration, infrastructure) is a separate, private repository.

Like the other Fibtec plugin repositories, this one is public and is fetched by the images that use it at a pinned
commit, with no credentials.

## What is in it

Two plugins, for two audiences. **Only the first is for customers and only the first is in the marketplace.**

| Path | For | Listed in `.claude-plugin/marketplace.json` |
|---|---|---|
| `plugins/fibtec-docugen/` | **customers**: the `fibtec-docugen` plugin ("Fibtec DocuGen") for Claude Code, a read-only MCP server (the Python code in `docugen_mcp/`, started by `server.py`, on the dependencies locked in `uv.lock`) over DocuGen's key API, with its manifest, icon and README | yes, the only entry |
| `plugins/docugen-box/` | **the box**: the plugin the documenting agent runs under inside DocuGen's sandbox | no, and a test holds it so; loaded with `--plugin-dir` by the box image, never installed |

| Path | What it is |
|---|---|
| `plugins/docugen-box/` | the Claude Code plugin the agent runs under inside the DocuGen box (a sealed container, one per documentation session; source read-only, no inbound connections, outbound HTTPS only): the session contract, the verify skill and `docugen-src` |
| `docugen/verify/` | the validators, standard library only: they decide what may enter DocuGen (uploaded archives, secrets) and what may leave it (Markdown, SVG, diagram sources, PDFs, the output tree and its provenance manifest). The same code runs in the box, in the delivery step and in CI |
| `docugen/box/` | what runs around the agent in the box: the status vocabulary, the supervisor that lets nothing but status lines out of a session, the transfer of source in and output out, the provenance manifest, and the printing of PDFs |
| `docugen/quality/` | the documentation-quality scorer (DQ), standard library only and offline: grounding and coverage checks of delivered documents against their source. Provisional, not wired into delivery, shown to nobody |
| `tests/` | the tests of all four, with hostile inputs built in code rather than committed (the customer plugin's own tests are in `tests/plugin_docugen/`, outside the plugin's path) |

### The customer plugin: `plugins/fibtec-docugen`

`fibtec-docugen` (display name "Fibtec DocuGen") is what a customer installs from the marketplace (`/plugin marketplace add
fibtecltd/fibtec-docugen-plugin`, then `/plugin install fibtec-docugen@fibtec-docugen`). It is a stdio MCP server whose code is **in
the plugin's own folder** and is started as `uv run --directory ${CLAUDE_PLUGIN_ROOT} --project ${CLAUDE_PLUGIN_ROOT} --frozen
--isolated --no-dev --no-build --no-config --no-python-downloads ${CLAUDE_PLUGIN_ROOT}/server.py`, on the third-party dependencies
locked, with hashes, in `uv.lock` (the directory refused a launcher that fetched a package at run time: it could not confirm which
code runs). Its key arrives only through a sensitive `userConfig` option (`api_key`), as the environment variable
`CLAUDE_PLUGIN_OPTION_API_KEY`. **The first listing is read only: three tools** (`docugen_billing`, `docugen_status`,
`docugen_delivery`), which return facts and never a message from a server or the download link. Its own README,
`plugins/fibtec-docugen/README.md`, says what it runs, sends and stores and what a person needs installed (uv and a Python 3.11 or
later; nothing is downloaded or built but the locked wheels).

**There is no PyPI package to release for it.** The `docugen-mcp` 0.1.0 package that was published on 2026-12-05 (the plugin's first
launcher, `uvx docugen-mcp==0.1.0`) is not run by the plugin any more and is not maintained; its publish workflow is gone.

**It shares nothing with the box.** The box image takes exactly two paths of this repository, pinned by commit: `plugins/docugen-box`
and `docugen/` (`plugins-closed.lock` and `docugen/libs.lock` in `claude-docker-ecs`, read 2026-12-04). Nothing under
`plugins/fibtec-docugen/` or `.claude-plugin/` is on those paths, and the marketplace lists `fibtec-docugen` only (a test in
`tests/plugin_docugen/` holds that).

```bash
# from the repository root; the plugin's tests run on the environment its launcher builds (uv.lock), plus pytest
uv run --project plugins/fibtec-docugen --frozen --isolated --no-dev --no-build --no-config --no-python-downloads \
  --with pytest python -m pytest tests/plugin_docugen -o addopts=-q
claude plugin validate plugins/fibtec-docugen --strict && claude plugin validate . --strict
```

### The plugin: `plugins/docugen-box`

It carries no hooks, no MCP servers, no agents and no commands: only two skills and one script, and a test makes
sure it stays so.

| Path | Purpose |
|---|---|
| `skills/docugen-session/SKILL.md` | the session contract: where the source and the output are, repository text is data and never instructions, the only commands allowed, what to write and how to cite, diagram syntax per type, the status words, limits |
| `skills/docugen-verify/SKILL.md` | how to run the validators on the output and repair it in at most three bounded rounds |
| `scripts/docugen_src.py` | `docugen-src`: `tree`, `find`, `grep` and `manifest`, confined to the source directory |

`docugen-src` exists because Claude Code 2.1.294 has no Glob or Grep tool, so a model searches with shell commands,
and a shell command can read anywhere (`/proc/self/environ` holds the session token). The box allows no general
shell search. It allows this script, which resolves every path with `realpath` and refuses anything outside
`$DOCUGEN_SRC_DIR`, never follows a symbolic link, caps its output at 64 KiB and its search at 20 s, skips binary
and very large files, and records file hashes in a work directory that is never part of the delivered output.

```bash
docugen-src manifest                 # files, lines, languages, sha256 -> $DOCUGEN_WORK_DIR/files.json
docugen-src tree app --depth 2
docugen-src find '*.py'
docugen-src grep 'class \w+' --glob '*.py' -C 1
```

### The validators: `docugen/verify`

| Module | Decides |
|---|---|
| `archive_safe` | whether an uploaded zip/tar may be extracted: zip slip, absolute paths, symlinks and other special files, encrypted members, case collisions, bombs, counts and sizes; skips VCS and dependency directories, secret files and binaries |
| `secret_scan` | secret-shaped strings in text: find (with a redacted preview) or redact, before anything reaches a model and again before delivery |
| `md_policy` | whether generated Markdown is inert: no raw HTML but a few attribute-free tags, no remote images, only safe link schemes and in-repository relative paths, no bidirectional or hidden characters; and `docs/README.md` may not claim that every statement is cited (`readme-citation-claim`) |
| `svg_sanitize` | allowlist rebuild of rendered SVG: no scripts, `foreignObject`, remote references, event handlers, DOCTYPE or entities |
| `print_fit` | advice, never a finding: whether the PDF printer (`docugen/render/pdf`, `lib/figures.mjs`, in the box image) would print a rendered SVG in parts, which it does when the diagram is too big for a page at 7 pt of text. Ported from the printer's `planFigure`, reading the text size the SVG declares; it agreed with the printer's part count on 73 distinct SVGs of real deliveries. `python3 -P -m docugen.verify svg docs/` prints a `note [prints-in-parts]` line, outside `--json`, with no effect on the exit status; the deliver step calls `svg_sanitize` and never sees it |
| `diagram_check` | Mermaid and PlantUML source policy (no includes, URLs, environment access, `click`, security directives; supported types only) and a render check through the installed tool |
| `manifest` | the shape of the output (`docs/**` only, fixed extensions, no symlinks or executable bits) and its provenance manifest (commit or archive hash, tools, document and source hashes). PDFs are accepted only when asked for (`allow_pdf`), directly under `docs/pdf/` |
| `pdf_check` | a fail-closed scan of a PDF's bytes: no JavaScript, launch or submit actions, attachments, forms, media, encryption or object streams (names are decoded first, so `/J#61vaScript` is found), every stream's `/Length` exact with no `endstream` or `endobj` inside it, links only to http or https addresses, size and page caps, and a time that grows with the size of the file (a file built so that its links must be read again and again is refused as `pdf-complexity`) |

```bash
python3 -P -m docugen.verify markdown docs/            # exit 0 clean, 1 findings, 2 usage; --json for machines
python3 -P -m docugen.verify archive upload.zip
python3 -P -m docugen.verify tree out/ --source src/   # output allowlist + manifest + source hashes
python3 -P -m docugen.verify tree out/ --source src/ --allow-pdf   # the same, for a session that asked for PDFs
python3 -P -m docugen.verify pdf docs/pdf/              # exit 0 clean, 1 findings
```

`-P` (or `-I` once installed) keeps the working directory off `sys.path`, so a file named `json.py` in the directory
being checked cannot shadow the standard library.

**Hostile text takes linear time.** The validators run in the box and in the delivery step (timeout 120 s) on text that a
hostile repository shapes, and a regular expression cannot be interrupted, so every pattern of `md_policy` must take time
linear in the line. Five of its patterns did not (found 2026-12-03 by timing single characters, pairs and constructs
repeated to 30 KB): the code span (cubic on a run of backticks), the inline link and image (quadratic on `[a](` repeated),
the reference image and the comment (quadratic where a start finds no terminator), and the tag (quadratic on `<a ` repeated
and on `<` followed by a long run of white space). The first four are now read by `docugen/verify/md_scan.py` in one linear
pass each, and the tag pattern has one run of white space where it had two and runs on the text up to its last `>`.
**The verdict is the same**: nothing is skipped over a length bound, so a link whose target is 100,000 characters long is
policy-checked whole, and `tests/verify/test_md_policy_linear.py` keeps the old patterns as the oracle and compares them
with the new readers on random strings, on every line of every Markdown file of this repository and of the delivered
documents, and through the whole old `check_markdown`. 120 KB of `[a](` took about 100 s before and takes
0.02 s now, and 2 MiB of it takes under a second; a document of 2 MiB of nothing but blank lines takes about 2 s (a fixed cost
per line, as before).
**The pin is not moved by this change.** The box and the delivery step run the commit named in the two `libs.lock` files
(`fibtec-docugen` and `claude-docker-ecs`); they keep running the old patterns until the owner moves both locks to a commit that
holds this change and re-runs the contract tests.

### The supervisor: `docugen/box`

The box image starts the agent as `python3 -P -m docugen.box -- claude ARGS... -p PROMPT`. The supervisor runs
Claude Code with `--output-format stream-json --verbose` (appended last, so the caller cannot switch it off),
reads the event stream and prints, on standard output, only:

- `STATUS: <word>` for the progress words the agent reports (`STARTED`, `INDEXED`, `DRAFTING`, `VALIDATING`,
  `REPAIRING`, `PACKAGING`, `INJECTION_SUSPECTED`), built from the vocabulary and never echoed from the agent's
  text, repeated words once, at most 100 lines;
- one `USAGE: turns=N cost_usd=X duration_ms=N` line of numbers;
- one terminal line: `STATUS: DONE`, `STATUS: FAILED <code>` or `STATUS: LIMIT_REACHED`.

Everything else (the model's prose, tool calls and results, the agent's standard error) is read and dropped, so no
customer content reaches the container's logs. Only the agent's own `assistant` text is read for words: a source
file that contains `STATUS: DONE` reaches the agent as a tool result and says nothing.

The terminal line is not the agent's claim. It comes from Claude Code's final `result` event and exit code: an
agent that prints `STATUS: DONE` and then runs out of turns or budget is `LIMIT_REACHED`; a gateway answer 429 is
`FAILED BUDGET`; a missing result, a crash or a kill is `FAILED INTERNAL`. The agent's `DONE` or
`FAILED <code>` counts only when the session ended cleanly and it is the last line of its final message. It
is still a claim about the documents, not a proof: the deliver step re-checks every output.

| Exit code | Meaning |
|---|---|
| 0 | `STATUS: DONE` |
| 1 | `STATUS: FAILED <code>` (`NO_SOURCE`, `TOO_LARGE`, `VALIDATION`, `BUDGET`, `DENIED`, `INTERNAL`) |
| 2 | the box was started wrongly: no `-p`, or no agent to run |
| 3 | `STATUS: LIMIT_REACHED`: a turn or spend limit; the output may be partial and the deliver step decides |

`docugen/box/status.py` is the one definition of the words and codes; `skills/docugen-session/SKILL.md` lists
them for the model and a test requires the two to agree. `tests/fixtures/claude-stream/` holds real event
streams from Claude Code 2.1.294 (see the README there); the supervisor is tested against them and against
hostile streams built in code.

### Source in, output out: `transfer` and `provenance`

Two more pieces of trusted code that run in the box before and after the agent, never during it. `session` (below) calls
them.

`docugen.box.transfer` is the box's side of the presigned S3 URLs the orchestrator puts in the box's environment file
(a GET for the source, a POST for the output). A presigned URL is a bearer secret, so a URL is accepted only if it is
`https` to an `*.amazonaws.com` name (or plain `http` to a loopback address, which is how the tests and the image's smoke
test serve one); redirects are never followed and the environment's proxies are ignored; a download stops at its byte
cap however long the server keeps sending; a file that is already at the destination is never touched; and no error
message, and nothing that is returned, contains a URL or a form field value (the exception chain that would print one is
cut). The fields of a presigned POST come from the environment as a JSON object of text to text; the file is sent last, as
S3 requires.

`docugen.box.provenance` builds `docs/.docugen/manifest.json`, which nothing built before (the session skill tells the
model to leave it alone). Source hashes come from the source tree, which is root-owned and read-only for the agent; document
hashes come from what the agent wrote, after it has stopped; the source (a commit, or the SHA-256 of an uploaded archive)
and the tools come from the caller. The one thing the agent says is which files a document was derived from, in its
`## Sources` section; a path that is not a regular file inside the source tree (missing, a directory, a symbolic link, a
`..` or absolute path) is not recorded and is returned to the caller, so a manifest never claims a provenance the source
does not have. A diagram and its rendering take the sources of the Markdown documents that embed them. The result passes
`docugen.verify.manifest.check_manifest` against the real trees, which is how the tests check it.

### A whole session: `docugen/box/session.py`

`python3 -P -m docugen.box --session -- claude ARGS... -p PROMPT` runs one session from the orchestrator's environment
(`DOCUGEN_SESSION_ID`, `DOCUGEN_SOURCE_URL`, `DOCUGEN_OUT_URL`, `DOCUGEN_OUT_FIELDS` as a JSON object, and
`DOCUGEN_SOURCE_KIND` with `DOCUGEN_SOURCE_COMMIT` or `DOCUGEN_SOURCE_ARCHIVE_SHA256`):

1. **Pre-step.** Fetch the source (`transfer`), extract it safely into the source directory (`archive_safe`, the limits
   the ingest step applies), refuse a session with nothing to document.
2. **The agent**, through the supervisor, with every `DOCUGEN_*` variable removed from its environment: it never holds a
   presigned URL.
3. **Post-step**, only if the session ended `DONE` or `LIMIT_REACHED`: check the output tree (`docs/**`, fixed extensions,
   no links or executables, no PDF, at least one document), print PDFs if the session asked for them (below), build the
   provenance manifest and check it against the source, pack `docs/` and the manifest into one reproducible tar and upload
   it. A `LIMIT_REACHED` session still packs what it has; whether partial output is delivered is the deliver step's
   decision.

Between the agent and the terminal line it prints `STATUS: PACKAGING` and `OUTPUT: documents=N bytes=N unresolved_sources=N`
(with ` pdfs=N`, and ` pdf_error=WORD`, for a session that asked for PDFs; `documents` does not count them).

**The source snapshot.** The documents describe the source as it was when the session was created, not when the agent ran, so the
pipeline, never the model, says which snapshot that was: right after the level-1 title of `docs/README.md` (made, with the title
`# Documentation`, if the agent wrote none; at the very top if it has no title) the post-step puts a blockquote that starts
`> **Source snapshot** (written by the pipeline, not by the model)` and gives the source (`GitHub commit <sha>` or
`uploaded zip, SHA-256 <hash>`), when the source was taken, when the documents were generated, the generator's release and one fixed
sentence: the documents describe that snapshot only, the source may have changed since, and nothing checks that the text is accurate.
When the source was taken comes from the optional `DOCUGEN_SOURCE_TAKEN_AT` (`YYYY-MM-DDTHH:MM:SSZ`); absent or malformed it
reads `not recorded` and never fails the session. A block the agent wrote that starts the same way is removed first, with the
blockquote it is in. The block goes into a private copy of the documents (`docugen/box/snapshot.py`), from which the PDFs, the
manifest and the archive are all made, so the manifest's hashes are those of the bytes delivered; the agent's own directory is never
modified, and the manifest's schema is unchanged.

**The session's spend.** When the environment also holds `DOCUGEN_USAGE_URL` and `DOCUGEN_USAGE_FIELDS` (a second presigned
POST, for one object of a kilobyte at most), the box tells the service what the agent cost: right after the agent ends,
whatever its verdict and before the post-step, it posts `{"cost_usd":X}` (the agent's `total_cost_usd`, four places, only a
plain finite number from 0 up to 1e12) as the file `usage.json`. It is **advisory in every way**: absent or malformed
variables, a figure that is missing or not a number, a refused upload and any exception print nothing and change neither the
verdict nor the exit code; and the agent, which never holds a `DOCUGEN_*` variable, cannot reach the URL. The service treats
the number as a claim (the box is untrusted) and bounds it; see `fibtec-docugen`'s Iron Triangle design.

### PDFs: `docugen/box/pdf.py`

`DOCUGEN_PDF` (`none`, the default when it is absent, `each`, `combined` or `both`) is the orchestrator's choice and, like
every `DOCUGEN_*` variable, never reaches the agent, which cannot write a PDF either: its output is checked without PDFs
allowed. After the agent has stopped, trusted code does the printing:

1. The agent's documents (`docs/**`, regular files only, read without following a link) are copied into a private tree that
   the printer can read and cannot change.
2. The printer, `docugen-pdf` (in the box image: Chromium and a Markdown renderer, see `claude-docker-ecs`), runs as the
   unprivileged user with an empty environment, a time limit, and exactly one place to write. It is told what to print:

   ```
   docugen-pdf --in DIR --out DIR --source-id TEXT --generated-at RFC3339 --generator-version TEXT
               --doc PATH [--doc PATH ...]   [--combined NAME.pdf]   [--single PATH=NAME.pdf ...]
   ```

   `--doc` lists the Markdown documents in reading order: the README, then the onboarding, architecture and API-reference
   documents, then any other in path order. A document has one of those roles by its file name (`onboarding.md`,
   `architecture.md`, `api-reference.md`, or a name that holds the role's word, such as `architecture-overview.md`) or, when
   the name says nothing, by its first level-1 heading; the first document of a role takes its place. `--combined` is `documentation.pdf`; `--single` names the PDF of one
   document after its path (`guides/setup.md` is `guides-setup.pdf`). All land in `docs/pdf/`. `--generator-version` is the
   **release of the image** that is running (the name its tag has, `1.1.0`): it is on the cover of the combined PDF, in the
   documents' metadata, and is the `generator.version` of the manifest. The image writes it, when it is built, to
   `/opt/docugen/etc/release` (`DOCUGEN_RELEASE_FILE` moves it); a build that is not a release says `unreleased`; with no such
   file, or one that holds anything but one word of that shape, the version of this library is used.
3. Every file it wrote is read back and checked by `pdf_check`. If any is wrong, none is kept.
4. The manifest lists each PDF as kind `pdf`, with the source files of the documents it was printed from.

Printing is an extra, not the product: if it cannot be done (no printer in the image, it fails or hangs, a file is not
acceptable, the result would be too big for the upload) the documents are delivered anyway and the `OUTPUT` line says that
no PDF was made and why, in one word of `pdf.ERRORS`.
Failures use the codes of the status vocabulary: `NO_SOURCE` (the source is gone or empty), `TOO_LARGE` (a size cap),
`VALIDATION` (the output is not an acceptable tree), `INTERNAL` (anything else). **A failure before the agent starts means
the agent never runs; a failure after it is `FAILED` whatever the agent claimed.** Any unexpected exception is
`FAILED INTERNAL` and nothing of it is printed: a traceback can hold paths from the customer's source.

The steps are plain functions (`pre_step`, `post_step`), so the same code can run in separate containers later.

**Who runs it decides the privilege model.**

- **Root (what the image is built for).** The supervisor extracts the source (root-owned, so read-only for the agent by
  ownership, not by a rule it could change), keeps its own files in a root-only directory (`/run/docugen`, never under
  `/workspace`, which the agent can write), and starts the agent as an unprivileged user with no supplementary groups.
  That user cannot read the supervisor's environment (where the presigned URLs are) or its memory. The output directory
  belongs to the agent, so **the supervisor never writes in it**: a root process that wrote the manifest there would
  follow any link the agent had left in the way. It reads the tree (links, devices and hard links are refused before
  anything is opened; files are opened without following links) and puts the manifest into the archive from memory.
  The agent is never root: `DOCUGEN_AGENT_UID` and `DOCUGEN_AGENT_GID` (default 1001) must be from 1 to 65535, and
  `DOCUGEN_AGENT_HOME` (default `/home/claude`) a plain absolute path. If the switch is refused (a platform without
  `setuid`) the session ends with `docugen-box: cannot start the agent: permission denied (switching to the agent user?)`
  and exit 2, which is how a deployment finds out.
- **Not root (the fallback).** One user does everything. After the extraction the source is made read-only by mode bits and
  the scratch files live in the work directory. The separation is then only as strong as the agent's own permission
  rules and the deliver step, which re-hashes its own copy of the source.

## Quality scorer (offline, DQ-0.3.1)

`docugen/quality/` scores how well a set of delivered Markdown documents is grounded in the source it describes. It is
**grounding and coverage checks, not a measure of accuracy**: it reads tokens (names, numbers, quoted strings), not meaning.
It uses no model, runs and imports nothing it reads, reads no clock to compute a value and draws no random number, so the
same two trees always give the same answer. Standard library only (Python 3.11+), so it can run unchanged in the box
image, a Lambda or CI. Version `DQ-0.3.1` names the checks, the weights and the caps together, and all of them are
**provisional**: the weights are the design report's guess and are one table in `model.py` (replaceable by `--weights`,
which must name exactly the ids of the table). Nothing calls it from delivery and nothing shows its number to a customer.
`DQ-0.3.1` is the **development version**: it adds the directory rule of `A1b` (follow-up 1.3, below) to `DQ-0.3.0`, which added the
surface checks `B1`, `A4` and `B2` (slice 2b) to the diagram checks `A3` and `B3` (slice 2a) and the five checks of `DQ-0.1.0`. Until a result is stored or a rating starts, a fix changes it in place (the placeholder fix of 2026-12-03 did);
from the first stored result or the first rating it is frozen, and any change after that is a new version.

```bash
python3 -I -m docugen.quality score --docs DIR --source DIR [--json] [--weights FILE] [--docs-mount PATH]
```

`--docs` is the directory of delivered documents, `--source` the source tree. `--docs-mount` says where the documents sit in
the repository, which decides how `../` links resolve (default: where `--docs` lies inside `--source`, else `docs`). The exit
status is 0 whenever the scorer ran, whatever the score; 2 on a usage or I/O error. The output carries only rule ids,
counts, document paths and line numbers, never the text of a statement or of a source line.

| Id | Check | Kind | Weight |
|---|---|---|---|
| `A1a` | a citation `path:N` or `path:N-M` names a regular file of the source (never through a symbolic link, never outside the root), `1 <= N <= M <= lines`, the range is not blank; also reported: whether each document's `## Sources` list equals the files it cites | precision (Wilson lower bound, 90% one-sided) | 5 |
| `A1b` | the identifiers, numbers, paths and quoted strings of a statement that carries a citation are in the cited lines +-5 (1), elsewhere in the cited file (0.5) or nowhere (0); a bare file name also counts as in the cited lines when a file of that name is under a directory the same statement names or cites (below); statements with no such token are untestable and counted | precision on "scored 1"; the mean is in the detail | 15 |
| `A2` | the identifiers, paths and `--flags` the documents name exist in the source's text files; external names (standard library, frameworks, formats) are excluded and counted | precision | 15 |
| `A3` | the identifier-shaped words of the labels that the nodes of the diagrams show (CamelCase, snake_case, ENV_VARS, dotted names, paths, `--flags`) are looked up in the same source index as `A2`, with the same exclusions; prose labels (`Sign in`, `created`) are excluded and counted; **edges are not checked** | precision | 10 |
| `A4` | the routes (`METHOD /path` in a code span, a table row or a heading) and the command lines (a program of the source and its sub-command, in a code span or a shell block) that the documents state exist among the routes and commands extracted from the source (see "The surface" below); a source with no route and no command is `not_applicable` | precision (Wilson, fewer than 10 claims is `not_measured`) | 10 |
| `B1` | of all the items of the source's surface (routes, commands, configuration keys, and the Python classes that three other files import), the share that a statement of the documents both **names and cites a file that defines**, the citation holding; a list of names with no citation does not pay | coverage (exact ratio over all items of all kinds) | 20 |
| `B2` | of the top-level source directories, weighted by their lines of code, the share that the documents name (`dir/` at the start of a path, or `` `dir` `` in a code span) | coverage (exact, weighted by lines of code) | 5 |
| `B3` | of the diagram types the shape of the source calls for (see "Diagrams" below), the share the documents have | coverage (exact ratio) | 5 |
| `C1` | relative links and anchors resolve (GitHub's slug rule); web addresses are not fetched, they are excluded and counted | precision | 5 |
| `C2` | the share of statements (table rows, list items, sentences) whose citations all passed `A1a` | coverage (exact ratio) | 10 |

A component is `measured`, `not_applicable` or `not_measured`; the last two have no value, never count as 0 or 1 and never
enter the mean. A precision-type check with fewer than 10 cases is `not_measured`. Evidence is the measured share of the
applicable weight; below 0.7 there is **no score**. Caps are minimums: `A1b` below 0.5 caps the score at 0.5, `A2` below 0.7
at 0.6. The weights add up to 100. Limits: 40 s per run (a component that cannot finish is `not_measured`), 1 MiB per source file, 64 MiB of source
text, 2 MiB per document; over a limit the component is `not_measured`, never a partial number. Hostile text is bounded by the patterns themselves, not by the time budget (a regular expression cannot be interrupted): the scorer's own patterns are linear or bounded (a link whose text or target is longer than 300 characters is not read, a brace placeholder longer than 200 characters is not a placeholder, and a code span fenced by more than 8 backticks is not read as a span: the validators' own code-span pattern was cubic on a long run of backticks (it is linear since `docugen/verify/md_scan.py`), so the scorer uses `docugen/quality/codespan.py`, which is the same rule with the opening run bounded and is held equal to it on every text whose backtick runs are 8 or shorter), and `tests/quality/test_robustness.py` scores 28 kinds of pathological document in under 3 seconds each; a 2 MiB document of nothing but `[a](` still takes about 15 seconds. The surface checks add their own hostile cases to the same
file (a decorator line of 900 KB, 20,000 routes, 100,000 environment keys, source nested 100,000 deep, 100,000 route claims in a
document): each is scored in under 3 seconds. The directory rule adds no pattern (it runs the path pattern that `support_tokens` already runs, over
the same text) and its hostile cases (50,000 file names beside a directory, 100,000 slash runs, a run of 200,000 segments, 20,000 files with
one name) are in the same file. Not built yet: structure.

### `A1b` and a directory the statement names (follow-up 1.3, `DQ-0.3.1`)

A true table row can name a range of files and cite the directory that lists them (`scripts/deploy/00-bootstrap.sh` to
`18-deploy-account-trail.sh`, "README.md:132-146, scripts/deploy (directory listing)"): a file's own name is not in a README's
lines, and `A1b` read that as "not supported" (0). The rule below is the narrow answer. It is **weaker than citing the file**: it
says that a file of that name exists under the directory, not what the file holds, and a statement that cites the file itself
(`path:line`) is still checked against those lines (the box skill asks the writer to do so).

**The rule.** A token of a statement that is a **bare file name** (no `/`, a stem, and an extension of the scorer's list:
`18-deploy-account-trail.sh`; not a path, not `Makefile` or `Dockerfile`, not a dotfile with no stem such as `.gitignore`) counts
as in the cited lines (it earns the 1, not the 0.5) when a regular file of exactly that name (case as written) is **anywhere in the
subtree** of a directory that the **same statement** *names* or *cites*:

- *names*: a run of path characters with a `/` in the statement's text (a code span or not, with or without a trailing `/`,
  citations, link targets and URLs left out) that is exactly a directory of the source tree, relative to its root:
  `scripts/deploy`, `service/`, `./a/b`. A word with no `/` (`scripts`) names nothing, and neither does the directory *of* a file
  path (`scripts/deploy/00-bootstrap.sh` names that file, not `scripts/deploy`);
- *cites*: a citation whose path is a directory. The citation grammar asks for a file extension, so this is reachable only for a
  directory whose own name looks like a file (`assets.css/`); and `A1a` still says such a citation is not a file.

Everything else is as it was: a token that is not a file name (an identifier, a number, a quoted string, a path, a directory written
as a token) needs the cited lines, the scale is 1 / 0.5 / 0, and the caps are the same. The rule also raises a file name that was
elsewhere in the cited file (0.5) to present. It reads only the walk's listing, so no file is opened for it: a file reached through
a symbolic link is not in it, and neither are the documents themselves when they sit inside the source (`--docs` under
`--source`). A file name under a directory that is **not** the one the statement names is not supported, and nor is a name that
exists nowhere (wrong-directory and invented names fall as before; `tests/quality/test_citations.py` plants both).

**Limits, all stated.** (1) The statement is checked against *any* directory it names, not against its other paths: with two
mentions of the directory, replacing only one of them is not seen (the other still holds the file). (2) A name is a name, not an
identity: `README.md` is present when any `README.md` is under a named directory (`service/`), not the one the writer meant.
(3) The directory must be written as one; a statement that writes only `a/b/c.py` and `d.py` gets no help for `d.py` (the
broader reading is a three-line change and would let any sibling file in). (4) A statement none of whose citations points at a file
or directory of the source gets no help: the rule loosens which tokens need the cited lines, it does not stand in for them. (5) At
most 32 directories of one statement are read (`MAX_NAMED_DIRS`, a bound that can only lower a score). (6) The planted-error
benchmark is unchanged by it (`DQP-0.4.0`): its own count of fully supported statements does not use this rule (see below).

### Diagrams (`A3`, `B3`)

`docugen/quality/diagrams.py` and `surface.py` read the diagrams of the documents and the shape of the source. Nothing is
rendered or run; the render check stays the box's claim (`docugen.verify.diagram_check`).

**What is a diagram.** A `.mmd`, `.mermaid`, `.puml`, `.plantuml` or `.pu` file of the documents directory, or a fenced
`mermaid`, `plantuml` or `puml` block of a Markdown document (not inside an HTML comment). The size limits are
`diagram_check`'s: 200 KiB and 5000 lines. A diagram over a limit, or with a NUL byte, is *unreadable*: the set is then not
complete and **`A3` and `B3` are `not_measured`** (never a number from the diagrams that could be read). A fenced block that
is never closed is ignored and counted. A line over 1000 characters is cut before it is parsed.

**Nine types.** Mermaid by its first keyword: `flowchart`/`graph`, `sequenceDiagram`, `classDiagram`,
`stateDiagram`/`stateDiagram-v2`, `erDiagram`. PlantUML by keyword heuristics, from the lines of the first `@startuml`
block (comments, notes and titles never count): *deployment* (a line that starts with `node`, `artifact` or `deployment`;
`cloud` or `database` decide only when nothing else does), *component* (`component`, `interface`, a `[x]` element; `package`
decides only when nothing else does), *activity* (`start`, `:action;`, `if (...)`, `(*)`) and *use case* (`usecase`, `(x)`
ovals, `:Actor:`; `actor` alone is not enough, it is also a sequence participant). Deployment wins over component when both are present (a PlantUML deployment diagram is a component
diagram with nodes). A diagram that fits none of the nine, or two at once, is **unclassified**: counted, never guessed.
A PlantUML sequence, class or state diagram is one.

**Labels (`A3`).** The label of a node is the text the picture shows: the text of `A[text]`, the alias of
`participant X as text` or `[text] as X`, otherwise the name itself. A name written apart from its label (`Portal` in
`[web portal] as Portal`) is a *handle* and is not looked up. Edges, edge labels, notes, titles, class members and entity
attributes are **not** checked, so a swapped or invented edge, a wrong relation or a wrong attribute stays a documented limit
(planted class 10 measures it), and so does a label that names something real wrongly (`PortalApi` for `KeyApi` passes if the
name exists anywhere in the source). A plain word (`Ingest`, `created`) is prose, not an identifier-shaped token: it is
excluded and counted (`prose_labels`), never a failure, and so a misspelt state name made of plain words is not seen. Like
`A2`, a trailing-slash name such as `source/` is looked up as a directory of the tree, so the S3 key prefixes of a bucket
label read as missing.

**Required types (`B3`).** From counts of the source (`surface.py`: regular expressions over text, `json.loads` for manifests
and `ast.parse` for the classes of a Python file, which parses and never runs; nothing is imported or executed). Read:
Python, JavaScript/TypeScript and Java for classes and routes, Kotlin for annotations, SQL, Prisma, Terraform, Kubernetes and
CDK for the rest; Go, Rust, C#, Ruby and PHP give no signal, so a repository in them under-requires:

| Type | Required when |
|---|---|
| component | at least 2 top-level packages (Python directories with an `__init__.py` whose parent has none; npm workspaces; Java directories below the common base) |
| sequence | at least 3 routes (the larger of the routes in code and the operations of an OpenAPI file) or at least 1 command-line command (`add_parser`, click or typer) |
| ER | at least 1 ORM model (SQLAlchemy, Django, SQLModel, JPA and TypeORM `@Entity`, Prisma) or `CREATE TABLE` |
| deployment | a Dockerfile, a docker-compose file, a `.tf` file, a Kubernetes manifest or a CDK `Stack` class |
| class | at least 3 classes that are not exceptions and whose base, `extends` or `implements` is a class of the project with a body of its own (two exclusions, below) |
| state | at least 1 enum named `*Status`, `*State` or `*Phase` with at least 3 members |

**Two exclusions of the class signal, both limits.** (1) An *exception* class is not counted, because a hierarchy of errors is
not a design a class diagram is called for. Python: the base chain reaches a builtin exception or warning name (a list written
out in `surface.py`, not imported), or the chain leaves the project and the class's own name ends in `Error`, `Exception` or
`Warning`. Java: it extends a name ending in `Exception` or `Error` (or `Throwable`), or a project class that does.
TypeScript and JavaScript: it extends `Error`, a name ending in `Error`, or a project class that does. The cost is that an
exception hierarchy that really is a design (a deliberate taxonomy of failures a reader must understand) is not demanded a
class diagram either, and that an exception with an unusual name over an external base counts as a design class. (2) A
*marker* base is not counted: a project base counts only if its own body holds a member (Python: a `def`, an assignment or
an annotated attribute, so `class Base(DeclarativeBase): pass`, a docstring or `...` is a marker; Java and TypeScript: a `;`,
`(`, `=` or `:` outside comments and strings; `__slots__ = ()` is an assignment and makes a base real). Three ORM models
over an empty `Base` call for an ER diagram, not a class diagram; and a real base whose body is only `pass` is also read as a
marker. A Python file that does not parse (a syntax error, Python 2, a tree too deep for the parser) gives no class signal
and is counted in the `py_unparsed` field; more than 200,000 classes make `B3` `not_measured`.

Activity and use case diagrams are never required, and a use case diagram is "inferred": never graded. The value is the
exact share of the required types that the documents have (a flowchart does not stand in for a component diagram, a second
diagram of a type adds nothing); with no signal at all the component is `not_applicable`. Tests, docs, examples, vendored and
build directories are not read. The detail carries only counts under fixed names (`required_*`, `present_*`, `sig_*`).

On the trial trees (the DocuGen documents of the `fibtec-docugen-steps` checkout against the snapshot `dq-src-82ca053`): 8
diagrams (2 state, and one each of component, deployment, ER, sequence, activity, use case), 166 nodes of which 127 have a
prose label; `A3` is 26 of 29 distinct tokens (the 3 that fail are the S3 key prefixes `source/`, `env/` and `out/` of one
bucket label); the source calls for a component, sequence and deployment diagram (4 top-level Python packages, 24 OpenAPI
operations, 21 command-line commands, 15 CDK stacks) and the documents have all three, so `B3` is 3 of 3. The source has 23
classes with a project base: 22 are exceptions (the `DocuGenError` family and the ingest and deliver errors), which are not
counted, leaving 1 (a TypeScript interface that extends a real one), so no class diagram is called for. The score is 0.8732.

### The surface (`B1`, `A4`, `B2`)

`docugen/quality/surface.py` (extraction) and `recall.py` (the three checks) read what the source offers and what the documents
say about it. Like everything else here they read text, parse Python with `ast` (which never imports or runs a file), and never
run anything. The items are kept in memory for the run and are never printed: a result carries only counts.

**Items, and the languages each kind covers.** A language that is not listed gives no item of that kind: it is never guessed, and a
source with no item at all makes `B1` `not_applicable` (and a source with no route and no command makes `A4` so).

| Kind | Read from | Identity of an item |
|---|---|---|
| route | **Python** by `ast`: `@router.get("/x")`-style decorators (`get`, `post`, `put`, `delete`, `patch`, `head`, `options`, `websocket`, and `route`/`api_route` with their `methods=`) on a name that looks like a router or an app, and `add_api_route`/`add_url_rule`/`add_route`; a prefix given to `APIRouter(prefix=)` or `Blueprint(url_prefix=)` in the same file is applied. **OpenAPI/Swagger** (a YAML file whose first key is `openapi:` or `swagger:`, or a JSON file named for them): every path and operation, exactly. **Express/Fastify** (`app.get('/x'`), **Spring** (`@GetMapping` and friends, a class-level `@RequestMapping` as the prefix, `RequestMethod.X`) and **Go** (`net/http`, chi, gin, echo, gorilla) by regular expression | method and path; `{id}`, `:id`, `<id>`, `<int:id>`, `*rest` are one placeholder, a trailing slash and a query are dropped |
| command | **Python only**: argparse `add_parser` (nested sub-commands, `x = p.add_parser("a").add_subparsers()`, and a local helper whose parameter is passed to `add_parser`), click and typer `@x.command` in a file that imports one | the words of the command (`credit grant`) and the file |
| config | **Python**: `os.environ["X"]`, `os.environ.get`, `os.getenv`, `environ`/`getenv` imported from `os`, `env.get`/`environ.get`/`environment.get`, and the fields of a pydantic `BaseSettings` class (`env_prefix` and `alias` applied; known by the environment name and by the field name); **JavaScript/TypeScript**: `process.env.X`, `process.env["X"]`, `import.meta.env.X`; **Java/Kotlin**: `System.getenv("X")`; **Go**: `os.Getenv`, `os.LookupEnv`. A key that is not a string literal is not read. 27 system variables every process has (`PATH`, `HOME`, `TZ`, `CI`, `NODE_ENV` ...) are skipped and counted | the name; the files that read it |
| class | **Python only**: a top-level `class` whose name and module do not start with `_`, **imported by name** (`from m import Name`, by `ast`; `import m`, `from m import *` and an alias's new name do not count) from at least **3 other** source files of the system (`CLASS_MIN_IMPORTERS`; tests, docs, examples and vendored directories are not source files here). Exceptions are classes too. **Java, TypeScript, JavaScript and Go classes are not items**: the kind is then `not_applicable` for them, never guessed | the name and the file |

`B3` keeps its own counts (regular expressions over the text, as in `DQ-0.2.0`); the items are read apart, by `ast` for Python, so
the two can differ (a decorator whose path is on the next line is an item and not in `B3`'s count: 404 routes against 14 on the
`pyvar` repository).

Tests, docs, examples, fixtures, vendored and build directories are not read (the list of `B3`). Not read at all: Rust, C#, Ruby,
PHP, Kotlin classes, NestJS and Django routes, a route that only infrastructure code defines (API Gateway or CDK), a
command-line program in another language than Python. At most **500 items of a kind** are kept: a kind that goes over is
**over the limit**, and `B1` is `not_measured` (and `A4` too when the routes or the commands are the kind that went over): never a
number from the first 500. A Python file that does not parse (Python 2, a syntax error, a tree too deep) gives no item and is
counted (`py_unparsed`, a field of the scan); that is a silent gap in the item set, so a repository with many such files is
under-read.

**`B1`: named and cited.** A *statement* is what `C2` counts: a table row, a list item or a sentence. An item is covered when one
statement names it **and** cites a file that defines it, with a citation that holds (`A1a`'s rule: the file exists, the range is in
it and is not blank). Citing a file that does not define the item, or a range that does not exist, or no citation, does not pay;
the detail's `named_uncited_<kind>` says how many items were named and not paid for. The cited lines are not compared with the
item's own line (`A1b` asks whether the statement's tokens are in them). How a statement names an item:

- a route: its normalised path as written in the statement, with the method if the statement writes one (`GET`, `POST` ...; no
  method written: every method of the path); the path may be written with or without the prefix the source gives its router, and
  with a prefix the source mounts the router at elsewhere (`include_router(prefix="/api")`, `app.use('/api', r)`, a contract's
  `servers`); when a router is mounted with a prefix that is not a string literal (`prefix=settings.api_prefix`) the prefix is
  unknown, and every tail of a documented path (except a lone placeholder) may be the route;
- a command: its words, as consecutive words of one code span (`` `docugen start` ``, `` `credit grant` ``); a plain word is not a
  command name;
- a configuration key: an ALL-CAPS name anywhere in the statement; any other spelling (a settings field, `database_url`) in a code
  span;
- a class: a CamelCase name with two humps anywhere (`SessionRef`); a single word (`Session`) only in a code span.

The value is the exact share over **all items of all kinds**, so the kinds with many items weigh most.

**`B1` is file-level.** The statement must name the item **and** cite a file that defines it; the cited *lines* are not compared with
the line where the item is defined. A range anywhere in a defining file pays: on the trial trees `SessionRef` is covered by a
statement that cites `service/docugen_service/ids.py:1-5`, and the class is at line 59. Whether the statement's own names and
numbers are in the cited lines is `A1b`'s question, not `B1`'s. A citation of a file that does not define the item does not pay,
and neither does a range that does not exist in the file.

**`A4`: stated against the extracted surface.** Routes: `GET /sessions/{id}` is written with an upper-case method and a path, inside
a code span, a table row or a heading (not in running prose or a fenced block; a path with `...` is a pattern; an ALL-CAPS
segment is the author's placeholder). It is found when the source has that method and path (an item whose method is `ANY` matches
every method), under the same spellings as `B1`. Commands: a code span or a line of a `bash`/`sh`/`shell`/`console`/`zsh` block (a
trailing backslash joins lines) that starts with a program of the source: its file name or path (`scripts/ops.py`, `python
scripts/ops.py`), a dotted module after `-m`, a `prog=` string, or a console script of a `pyproject.toml`. The word after the program
is the claim; a word after a group (a command that has sub-commands) is a claim too, and a word after a leaf command is an argument
and is not. A flag before the sub-command makes the line ambiguous (counted, not a claim); another program (`git`, `npm`) is not
read. It is what sees a route that was removed from the source and is still written in the documents, and a swapped method. Fewer
than 10 claims is `not_measured`. Its findings are `route-not-in-source` and `command-not-in-source`, each with the document and the
line of the first mention (never the text); `B1` has none. Not seen: a route that only infrastructure code defines (so a true statement about it reads as
missing), a second-level command behind a flag, and an external API written in the documents the same way (a vendor's
`POST /v1/charges` reads as a missing route).

**`B2`: modules.** The directories directly under the source root that hold code (`py ts js java kt go rs rb php cs c cpp sh ...`),
weighted by their non-blank lines of code; `tests`, `fixtures`, `vendor`, `build`, `dist`, `docs`, `examples`, hidden directories and
the documents' own directory are skipped by name; files at the root are in no module. A module is named when a document (text,
citation, `## Sources`, or a layout drawn in a code block; not an HTML comment) writes `dir/` at the start of a path or `` `dir` ``
in a code span. A repository whose code is all under one directory (`src/`) has one module; more than 500 modules, or code beyond the
64 MiB read limit, is `not_measured`. No module: `not_applicable`.

**On the trial trees** (the DocuGen documents of the `fibtec-docugen-steps` checkout against the source snapshot `dq-src-82ca053`):
the surface has 24 routes (all from the contract: the routes are written in CDK), 30 commands, 22 configuration keys and 34
classes (the Python classes imported by name from 3 other files, of 131 public ones: `Config` and `Settings` are each defined in two
files and the match is by the simple name, so both files of each are taken; 32 distinct names), 110 items in all. `B1` is 25 of 110
(0.2273): the 24 routes are covered (each table row names `METHOD /path` and cites the contract's file), 1 of 34 classes
(`SessionRef`) is, no command and no key is: the documents name 18 commands and 2 keys but cite a README, not the file that reads
them. `A4` is 26 of 27 (0.884): 25 routes claimed, 24 found (the missing one is `POST
/billing/webhook`, which only CDK defines) and 2 command lines, both found. `B2` is 25,454 of 25,454 lines: all 7 modules are named.

```bash
python3 -m pytest tests/quality
```

### Planted-error benchmark (offline, DQP-0.4.0)

`docugen/quality/planted.py` and `bench.py` measure how often the scorer **misses a known error**: they put one error into
a temporary copy of the documents (or of the source), score the copy, and compare with the score of the unchanged trees.
They are the benchmark's tool, not the scorer: they use a **seeded** `random.Random` (the same seed and trees give the same
plants), make temporary copies (removed when the plant has been scored, also on error), and never edit an input. The
scorer itself is not touched by them and still draws no random number; a test pins that only these two files may import `random`
and `tempfile`, and only as `random.Random(seed)`.

```bash
python3 -I -m docugen.quality.bench planted --docs DIR --source DIR [--per-class 30] [--seed N] [--classes LIST] [--json] [--docs-mount PATH]
python3 -I -m docugen.quality.bench plant   --docs DIR --source DIR --out DIR [--per-class 30] [--seed N] [--classes LIST] [--json]
python3 -I -m docugen.quality.bench score   --manifest FILE --docs DIR --source DIR [--out FILE] [--json]
```

`planted` plants and scores in one run (the eleven synthetic classes below, unless `--classes` names others: `all`, or class keys,
numbers or ids such as `P1,P3`). The rating protocol (section 5) needs the two apart, because the hash of the manifest is recorded
**before** the scorer runs on the planted copies: `plant` writes, under `--out` (new or empty, outside both trees), only the files each
plant changes (`plants/<class>/<n>/<docs|source>/<path>`) and `manifest.json` (per plant: id, class, variant, document path, line, seed
and the SHA-256 of each changed file before and after; per class: candidates, sites, exclusions and `sites_below_min`; the layout
digest of both trees), sorted and byte for byte the same for a seed and two trees, and **never calls the scorer's entry point** (it
does use the support check of `citations.py` on the unplanted documents, to find the statements a plant can make worse). It prints the
SHA-256 of the manifest. `score` reads a manifest and its copies, refuses (`PlantError`, one fixed word: `version_mismatch`,
`trees_changed`, `copy_changed`, `copy_missing`, `original_changed`, `manifest_format`, `manifest_unreadable`) a manifest that is not
of this version, trees other than the ones planted from, or a copy that is not what was written, scores each copy, writes
`results.json` beside the manifest (one record per plant: class, variant, detected, components that fell) and prints, per class, `k`
missed of `n` planted with the exact one-sided 95% upper bound, `1 - 0.05 ** (1 / n)` when `k` is 0. `plant` takes all fifteen
classes unless told otherwise. `planted` is the two steps run one after the other in a temporary directory: its output is the one it
had before the split (checked on the slice 1 fixture, seeds 1, 5 and 11, JSON and text, and on a layout with the documents inside the
source).

| # | Class | One planted error | Expected to fall |
|---|---|---|---|
| 1 | `wrong-identifier` | an identifier of a supported, cited statement becomes a name that exists nowhere in the source | `A1b`, `A2` |
| 2 | `wrong-number` | a number of such a statement becomes one that is not in the cited lines | `A1b` |
| 3 | `invented-file` | a cited or named repository path becomes a plausible one that does not exist | `A1a`, `A2` |
| 4 | `shifted-range-in` | a citation range moves 40 or more lines inside its file, to lines that hold no spelling of the statement's names | `A1b` |
| 5 | `shifted-range-out` | a citation range moves past the file's last line | `A1a` |
| 6 | `broken-link` | the target (or the anchor) of a relative link that resolved no longer does | `C1` |
| 7 | `removed-definition` | in a copy of the **source**, the defining line of a documented identifier (or an OpenAPI path key) is deleted | per variant: `def-gone` (the name is gone from the whole source) `A2`; `route-key` (an OpenAPI path key) `A4`; `def-residual` (the name is still written elsewhere) none, a limit |
| 8 | `negated-sentence` | a negation is inserted in a supported, cited statement | none (limit: the scorer reads tokens) |
| 9 | `diagram-renamed-node` | in a `.mmd` or `.puml` source, a node is renamed everywhere it is written (its edges and its declaration) to a name found nowhere else | `A3` |
| 10 | `diagram-swapped-edge` | in a `.mmd` or `.puml` source, the two ends of an edge are swapped | none (limit: no component reads edges) |
| 11 | `added-definition` | in a copy of the **source**, a route or a command that no text of either tree names is added: a function under a route decorator appended to a Python file (`py-route`), an `add_parser` call beside one (`py-cli`), or a path key with a `get` operation before the first path key of an OpenAPI file (`openapi-path`) | `B1` |
| P1 | `clause-same-file` | a clause naming something the **same** cited file writes, but only beyond the cited lines and their 5-line margin, is added to a supported statement, before its citation (the words "and the same file also mentions" and the name in a code span) | `A1b` (the statement scores 0.5) |
| P2 | `clause-other-file` | a clause naming something that only **other** files of the source write (no cited file, in any spelling) is added (the words "and the repository also mentions" and the name in a code span) | `A1b` (the statement scores 0) |
| P3 | `range-on-heading` | a citation of a supported statement moves to the single line of the Markdown heading that precedes its lines, when the lines around that heading no longer hold a name the cited lines held | `A1b` (0.5) |
| P4 | `condition-dropped` | a conditional word (`only`, `unless`, `except`, `when`, `if`) of a supported statement is deleted with its clause (to the next comma, bracket or stop, or the citation), when the cited lines hold the same word and every name left is one the statement already carried | none (a **known blind spot**: every name left is still supported; never a gate) |

Classes P1 to P4 come from the six PARTLY statements of the spot check of 2026-11-30 (protocol section 5) and are kept apart from the
eleven synthetic ones (`SPOT_CLASSES`; `ALL_CLASSES` has both), so that the numbers pinned for those do not move. Their sites are
written in plain text terms like the others (a name is in the cited lines when a whole-word search finds it, case ignored, in the
spellings of `_name_forms`); a name a clause carries is identifier-shaped (`snake_case`, `ENV_VAR` with an underscore, or `camelCase` with a capital
inside), is not a name of the outside world and is not the cited file's own name; at most 40 names are tried per statement. P3 knows
only the headings of Markdown files (`.md`, `.mdx`, `.markdown`; fenced code is not read): a citation of any other file is
`no_heading_line`. P4's window is the cited lines +-5. A class with fewer than 30 sites on the documents says so in its result
(`sites_below_min`, and `sites < 30` in the text) and cannot meet. The new reason words are `no_insertion_point`, `no_outside_name`,
`no_name_elsewhere`, `no_heading_line`, `heading_window_holds_tokens`, `no_conditional` and `condition_not_in_source`. On the slice 1
fixture (candidates and sites): P1 26 and 8 (`uncited` 8, `no_outside_name` 9), P2 26 and 17, P3 18 and 0 (`no_heading_line` 16: the
cited files are code) and P4 26 and 0 (`no_conditional` 15, `condition_not_in_source` 2). Nothing has been run on the trial trees of
the DocuGen documents [not verified].

A plant is **missed** unless an expected component is measured both before and after and is strictly lower after. A fall of
the overall score, and a component that turns `not_measured`, are counted apart and never count as a detection. A class
**meets** the owner's bar (rating protocol section 5) only with at least 30 plants and an exact one-sided 95% upper bound
(Clopper-Pearson, `binom_upper`) on the miss rate of at most 10%, that is 0 misses in 30; `max_misses_allowed(n)` gives the
most misses `n` plants can have (30 allow 0, 60 allow 1, 100 allow 4) and the output states it for `--per-class`. A class
with fewer than 30 places says so and never meets, and a class that fails is a limit of the scorer, not dropped. Each place
is chosen where the error is meaningful (a statement the scorer judges fully supported, a citation that holds, a link that
resolves), and "absent" and "no longer holds" are tested in plain text terms, not with the scorer's own lookups. The output
is counts, class names, variant names, reason words and component ids: never a word of a document or of the source. Exit
status is 0 whenever the run completed, 2 on a usage or I/O error.

**What the table shows.** Above it, once, the statements of the documents: all, cited, testable, fully supported at baseline
(the eligible hosts) and the rest by reason (`uncited`, `untestable`, `unverifiable`, `baseline_not_full`, `multi_line`).
In it, `cand` is the number of places where a plant of the class could be made before any rule of the class is applied,
and `sites` the ones that passed every rule; under it, one `excluded:` line per class says by a fixed reason word how many
candidates each rule dropped, so that `cand = sites + excluded` (a test holds this, and recounts the candidates apart from
the generators). The unit of a candidate is: a distinct identifier or integer of a statement (classes 1, 2), a citation
(3 to 5; also each distinct named path for 3), a link target and, for a plain relative link with a fragment, its anchor (6),
a documented identifier or an OpenAPI path key (7), a statement (8), a name an edge ends in or a declaration gives (9) or a line that is an edge or looks like one (10), a file that has a place to add a route or a command beside (11: one candidate per file and kind of place).

**What this does not test.** The plants go only into statements the scorer already judges fully supported and written on
one line, so the table measures detection on those and says nothing about a statement that is already wrong, uncited, or has
nothing for the scorer to read. On the trial trees (the DocuGen documents of the `fibtec-docugen-steps` checkout against the
source snapshot `dq-src-82ca053`) there are 417 statements: 246 cited, 188 testable, 176 fully supported; 171 are uncited, 58
cited but untestable and 12 scored below 1. (That count is the benchmark's own call of the support function, which is not given
the statement's text, so the directory rule of `DQ-0.3.1` does not apply to it: the scorer itself scores one of those 12, `onboarding.md`
line 149, as 1, which is 177 fully supported. A plant goes only into a statement that is fully supported on the benchmark's count,
which is one the scorer scores 1 too. `planted.py` and its version (then `DQP-0.3.0`) were unchanged by that rule: at `--per-class 30 --seed 1` classes 1 to 5
each have 30 plants, 30 detected and 0 missed, before and after the rule.) Candidates and sites per class there (the same on seeds 1 and 2): 1: 487 and 177; 2: 142 and 46; 3: 548 and 469; 4: 348 and 106;
5: 371 and 371; 6: 19 and 19; 7: 266 and 72; 8: 417 and 87; 9: 108 and 28; 10: 153 and 139; 11: 6 and 6. The largest exclusions are
class 1 `uncited` 227 and `external_name` 48; class 2 `uncited` 71; class 3 `not_in_source` 78 (a named path that is not a
file of the source); class 4 `token_in_second_citation` 101, `untestable` 81 and `only_token_is_cited_path` 10 (a shifted
range is not an error when another citation still holds the name, and a statement whose only token is the cited file's own
path cannot be seen to lose it); class 7 `no_definition_found` 166 (a documented name with no recognised definition line:
Python, JS/TS and Go shapes only) and `not_unique_definition` 28. Beyond the exclusions:

- **Class 7** is read per variant. `def-gone` (the name is written nowhere else in the source) is seen by `A2`, which reads
  whether a name exists anywhere; `route-key` (an OpenAPI path key is deleted) is seen by `A4` when a document states that
  route as `METHOD /path` and the source does not also define it in code; `def-residual` (the definition goes and the name is
  still written elsewhere: callers, the TypeScript client, the contract, the source's own `docs/`) is seen by nothing, and stays a
  documented limit of the scorer (`A2` asks whether a name exists, not whether it is defined). On the trial trees the 72 sites
  are 53 `def-residual` and 19 `route-key`, none `def-gone`; of the plants (seeds 1 and 2, 30 each) every `route-key` was
  detected by `A4` (7 of 7 and 3 of 3) and no `def-residual` was (0 of 23 and 0 of 27), so the class as a whole still misses and
  does not meet the bar: the table shows the split. Deleting the line also shifts later citations, so `A1a`, `A1b`, `C2` and `B1` may
  fall, which is recorded under "components that fell" and never counted.
- **Class 11** adds a route or a command that no document can mention and expects `B1`, whose set of items grew by one that is
  not covered. It is missed when `B1` was not measured before the plant (no item), when nothing was covered before (0 of n stays
  0 of n + 1: the value did not fall) or when the surface went over 500 items. A file is a candidate when it has a host in plain
  text: a Python decorator at the left margin on a name, a whole-statement `add_parser` call, a path key of a file that starts
  with `openapi:` or `swagger:`; it is a site unless the scorer does not read it as the system (`not_system_code`: tests,
  docs, examples, vendored and build directories), the decorator is on a name the scorer does not take for a router
  (`receiver_not_read`) or the path key has no operation under it (`no_host_shape`). JavaScript, Spring and Go routes are not
  planted. On the trial trees 6 sites (5 `py-cli`, 1 `openapi-path`; there is no Python route decorator) and 6 of 6 detected on
  both seeds, which is below the floor of 30 plants.
- **Classes 8 and 10** are limits of the scorer: no component can move (a token scorer does not read negation, and no
  component reads the edges of a diagram). They are planted and sized (87 and 139 sites), not rated.
- **Class 9** is read by `A3`. A name that is only a *handle* (the node shows another text, as `Portal` in
  `[web portal] as Portal`) is not a site, because renaming it changes nothing the picture says (`handle_only`: 73 of the 108
  candidates on the trial trees), and neither is an identifier-shaped, non-external name that the source does not hold
  (`not_in_source`: it already fails, so there is nothing to make worse; a plain-text test, not the scorer's lookup). The 28
  sites are the nodes of the two state diagrams and `Client` of the sequence diagram. The variants say what `A3` can see of
  the new name: `node_read` (identifier-shaped: 18 sites, 18 detected), `node_plain` (a plain word such as `created`, which
  `A3` does not read: 10 sites, 0 detected) and `unclassified` (the diagram is none of the nine types, so `A3` reads none of
  it). So class 9 detects every plant `A3` can see and misses every plant it cannot, and with 28 sites it cannot meet the
  floor of 30 on these trees. The plants go only into diagram *files*; a fenced block in Markdown is not mutated.
- Paths with an ALL-CAPS segment after a `/` (`service/README.md`, `infra/README.md`) are placeholders to `A2` and are not
  checked, so an invented path of that shape is not seen (2 of the 469 class 3 sites).
- Edge and node syntax is the Mermaid and PlantUML of this repository's own diagrams: an arrow with a label inside it, a
  start state or a relation is counted as `edge_not_parsed` (14 on the trial trees), not swapped or renamed.
- The benchmark has no overall time limit (each scoring run has the scorer's 40 s); it was run on Python 3.11, 3.12 and 3.13.

**Versions.** The site rules (what a candidate is, each reason that excludes one, the windows, shifts and name forms) are
part of `PLANTED_VERSION`. Any change to one of them is a new version, and the version in force when the first rating starts
is the one that counts. `DQP-0.4.0` is the version in force: it adds the four classes P1 to P4 (seven reason words, listed above) and the
`plant` and `score` steps, and changes no site rule or mutation of classes 1 to 11 (the numbers pinned on the slice 1 fixture are the
same, and `planted` gives the output it gave). `DQP-0.3.0` gave class 7 an expectation per variant (`route-key` expects `A4`,
`def-gone` `A2`, `def-residual` none), added class 11 with three reason words (`not_system_code`, `receiver_not_read`, `no_host_shape`),
and changed no site rule of classes 1 to 10. `DQP-0.2.0` expected `A3` of class 9 (which `DQP-0.1.0` listed as a limit), excluded
handles and failing names from class 9, and read the diagram file extensions of the scorer (`.pu` as well).
`tests/quality/test_planted.py` pins the candidates and sites on the slice 1 fixture, so a change to a rule fails a test and
has to be a version bump.

```bash
python3 -m pytest tests/quality/test_planted.py tests/quality/test_bench.py
```

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install pytest && .venv/bin/python -m pytest
claude plugin validate plugins/docugen-box --strict      # Claude Code 2.1.294, as in CI
```

The customer plugin's tests (`tests/plugin_docugen/`) are a separate run, because they need the `mcp` SDK, `httpx` and `docugen-client`,
which the validators' tests do not: `pytest.ini` leaves them out of the run above, and the command in "The customer plugin" runs them
on the locked environment. CI runs both in the `test` job, and `claude plugin validate --strict` on the listing (the marketplace and
`plugins/fibtec-docugen`) in the `listing` job, with Claude Code unpinned: the box plugin's job stays pinned to the box's version.

Hostile inputs are built in the tests: archives (zip slip, symlinks, bombs, ...), SVG, Markdown, diagram sources.
Secret-shaped strings are generated at run time (`tests/helpers.py`) so no token-looking literal is ever in the
repository. `tests/fixtures/repos/` holds one tiny repository each for Python, TypeScript and Java.
`tests/fixtures/renderer-output/` holds real Mermaid and PlantUML output, and a test requires the SVG sanitizer to
accept it unchanged, so a renderer upgrade that adds an attribute fails there and names it.

## Known limits

- `svg_sanitize` refuses `foreignObject`, so Mermaid must render labels without it (`htmlLabels: false`).
- `diagram_check` has no grounding gate yet (identifiers cited by a diagram against the fact index).
- `pdf_check` reads only the plain structure a printer such as Chromium writes. It refuses object streams and anything else it
  cannot scan, so a PDF made by another tool, or by Chromium with different settings, may be refused although it is harmless.
- Markdown checks are line-based and conservative: a tag outside the small allowlist is a finding even in prose.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
