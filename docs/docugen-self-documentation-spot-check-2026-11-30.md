> **Public copy.** This is the report on DocuGen's own documents, as committed in Fibtec's private repository, with two kinds of change: internal limits and defaults (turn, budget, concurrency, timeouts, caps and sizes) are replaced by "(values removed)", and Appendix B, the numbered list of all 249 statements, is not published. The method, the 40 judgements, the totals and the limits of the review are unchanged.

# Spot check of `docs/docugen/` against its source

Reviewer: one AI reviewer (Claude Sonnet 5.5), read-only. Written 2026-11-30. Documents checked: `README.md`, `architecture.md`, `onboarding.md`, `api-reference.md` as they stand at `origin/main` (60cd845); the documents were committed as `2750421` (2026-11-24 19:52:32 UTC) and merged by PR #136.

## Summary

- **Source commit.** The cited lines fit `82ca053` (2026-11-24 17:28:45 UTC) and its parent `8d5e1dc` (17:01:29 UTC) equally and perfectly. They do **not** fit the tip of `main` at the time of the run (`c01f41c`, 18:22:56 UTC). The manifest hashes in `docs/docugen/.docugen/manifest.json` confirm this independently: all 36 source files it lists are byte-identical to git at `8d5e1dc`/`82ca053`, and 5 of them differ at `c01f41c`.
- **Mechanical check.** 371 citations (372 as delivered), 36 distinct files: every file exists and every line number is within the file at the source commit. 0 failures. (This check is weak on its own: the same 371 also pass at `c01f41c` and at today's `origin/main`.)
- **Semantic check, 40 statements.** 34 SUPPORTED, 6 PARTLY, 0 NOT SUPPORTED, 0 CANNOT JUDGE. All six PARTLY are minor: five are citation-scope problems (the claim is true, the cited lines show only part of it) and one is a slight overstatement by compression. No sampled statement was contradicted by its source.

## (a) The source commit and how it was chosen

**Chosen: `82ca053`** ("feat(portal): the Stop button, with a clear note about the refund", 2026-11-24 17:28:45 +0000), a commit reachable from `origin/main`. The check was made in a throwaway checkout of that commit.

**Equally good: `8d5e1dc`** ("Merge pull request #133 ... feat/stop-a-session", 2026-11-24 18:01:29 +0100 = 17:01:29 UTC). It is the parent of `82ca053`, and also has the same tree as its own second parent `c5b744d` (16:49:24 UTC). The three commits are byte-identical in all 36 files the documents cite (checked by blob id); `82ca053` differs from `8d5e1dc` only in `web-portal/src/pages/SessionDetail.tsx` and its test, `words.ts`, and two documents under `docs/`, none cited. The instruction was to use the later of two equally good adjacent commits, hence `82ca053`. `8d5e1dc` is the last commit on `main`'s own first-parent line that fits. Every result below is identical at either.

**How.** Commit times with a `+0100` offset were converted to UTC. 27 commits of `origin/main` have a commit date between 12:00 and 19:52 UTC. I took 23 citations from the three large documents (14 distinct files: `openapi`, `CLAUDE.md`, `README.md`, `api_stack.py`, `store.py`, `flow.py`, `api_key.py`, `settings.py`, `http.py`, `session_start.py`, `limits.py`, `web-portal/src/App.tsx`, `web-portal/package.json`, `docugen-client/README.md`) whose cited lines contain a distinctive string the sentence relies on, and tested each at every commit with a regular expression on the cited lines (the script is not part of this repository). Examples, with the document line that cites them:

| Document line | Cited | Must contain | Fits at 82ca053 |
|---|---|---|---|
| api-reference:65, :66 | openapi:1034-1104, 1105-1132 | `operationId: createApiKey`, `listApiKeys` | yes |
| onboarding:173, architecture:166 | openapi:1745 | `pack-500` in the pack enum | yes |
| api-reference:83 | openapi:1415-1417 | `SessionStatus` enum with `stopped` | yes |
| api-reference:52 | openapi:503-534 | `operationId: previewStop` | yes |
| api-reference:69 | api_stack.py:402-410 | the seven `key_route` calls ending in `billing` | yes |
| api-reference:30 | api_key.py:50 | `NEVER_FOR_KEYS` including `"/stop"` | yes |
| architecture:73 | store.py:399-400 | the stop path writing `STOPPED` | yes |
| architecture:151 | store.py:405, 460 | `CAPACITY#GLOBAL` and the `PAYMENT#` prefix | yes |
| architecture:69, api-reference:83 | store.py:31-33 | `STATUSES = (CREATED, ...` | yes |
| architecture:69, onboarding:130 | flow.py:246-247 | `store.transition(... expect=(store.QUOTED` ... | yes |
| api-reference:161 | session_start.py:1-4 | mentions stop | yes |
| onboarding:125, api-reference:3 | CLAUDE.md:176-178 | "hand-written" | yes |
| onboarding:138 (as delivered) | CLAUDE.md:144-152 | "CI deploys nothing" (section 3.6) | yes |
| onboarding:140 | README.md:32-35 | `claude-docker` | yes |
| architecture:89 | settings.py:137-138 | the two concurrency settings and their defaults (values removed) | yes |
| architecture:119 | settings.py:108-109 | the turn and budget defaults (values removed) | yes |
| architecture:103 | limits.py:9-11 | the box time limit (value removed) | yes |
| architecture:198 | App.tsx:118-148, package.json:18-23 | the eleven routes; `react-router` | yes |
| api-reference:34 | http.py:15 | the request body cap (value removed) | yes |
| api-reference:284 | docugen-client/README.md:99-111 | command table incl. `balance` | yes |

All 23 anchored citations are in the table (a row that names two ranges counts as two). Score per commit:

| Commit | UTC time | Anchored citations that fit (of 23) | Manifest hashes equal (of 36) | What fails |
|---|---|---|---|---|
| **82ca053** | 17:28:45 | **23** | **36** | nothing |
| **8d5e1dc** (mainline) | 17:01:29 | **23** | **36** | nothing |
| c5b744d | 16:49:24 | 23 | 36 | nothing (same tree as 8d5e1dc) |
| f9be870 (PR #133 first commit) | 15:59:51 | 19 | 34 | CLAUDE.md and openapi (contract and rules not yet updated) |
| **c01f41c** (tip of main at the run) | 18:22:56 | 18 | 31 | CLAUDE.md, api_key.py, store.py, api_stack.py, openapi differ (invoices commit 9781220) |
| 1116150, 18b7ac4, 9781220 | 17:21-18:18 | 18 | 31 | same five files |
| the other 19 commits of the window (2fef74c, 328b639 ... d605af0) | 12:02-16:49 | 13 | 26-27 | no stop feature yet: store.py, flow.py, status.py, http.py, session_start.py, api_key.py, api_stack.py, client README, openapi, CLAUDE.md differ |

What the cited lines hold at `c01f41c` instead (examples): `CLAUDE.md:176-178` is the end of section 3.7 ("tests, which run the box's own parsers ..."), because 5 lines were added above; `api_stack.py:402-410` begins in the middle of `key_route` and ends at `key_route(key_one, "GET", ...)`, so the seven-route list is cut off; `openapi:1745` is a GitHub `setup_action` property, not the pack enum; `openapi:1415-1417` is inside an `examples` block, not the `SessionStatus` enum; `openapi:1105-1132` is prose of the invoices/API-keys description. These shifts are exactly the 64+ lines the invoices PR added to the contract.

**Next-best candidates:** `f9be870` (19/23, a branch commit that only lacks the later contract edits) and, as a state `main` actually had, `c01f41c` (18/23). Nothing in the window fits better than `82ca053`/`8d5e1dc`.

**Independent corroboration.** `docs/docugen/.docugen/manifest.json` (generated_at 2026-11-24T19:47:18Z, source kind `zip`, generator `fibtec-docugen` 1.4.0) lists a sha256 for each source file each document used. Computing sha256 of the git blob for those 36 paths gives 36/36 equal at `82ca053`, `8d5e1dc` and `c5b744d`, 31/36 at `c01f41c` and 26-27/36 earlier. The 36 files are exactly the 36 files the documents cite by line (no more, no fewer).

**Consequence.** The run read a zip, not GitHub, and the zip held the repository as of `82ca053` (17:28:45 UTC). By the time the documents were generated (19:47:18 UTC) `main` had moved on: its tip `c01f41c` was committed at 18:22:56 UTC, 1 h 24 min before generation. PR #134 (invoices on the Billing page) and PR #135 (Stop button UI) were already merged on `main`. The documents therefore describe 24 contract operations; the contract at `c01f41c` has 26 (`listInvoices`, `getInvoiceLinks` added). This is not an error of the documents against the source they read; it is a difference between what they read and what was on `main`.

## (b) Mechanical results (at `82ca053`)

Citation form: `path:N` or `path:N-M`. No list forms (`path:N,M`) and no unmatched `name:digits` occur in the four documents. The extraction script is not part of this repository.

| | api-reference | onboarding | architecture | README | Total |
|---|---|---|---|---|---|
| Citations found | 127 | 92 | 148 | 4 | **371** |
| Distinct files cited | 11 | 20 | 34 | 2 | **36** |
| File exists at the commit | 127 | 92 | 148 | 4 | **371** (36 of 36 files) |
| Line numbers within the file | 127 | 92 | 148 | 4 | **371** |
| Failures | 0 | 0 | 0 | 0 | **0** |

- Shape: 66 single-line citations, 305 ranges; 328 distinct (file, range) pairs; median range 7 lines, longest 243; 18 ranges over 50 lines, 5 over 100. No cited range is blank-only; 3 ranges start or end on a blank line.
- **Failures: none.** There is therefore no list of failing citations.
- Excluded because they are not `path:N` file citations: `api/docugen_portal/session_api/handlers (directory listing)` (onboarding L48) and `scripts/deploy (directory listing)` (onboarding L149) (both directories exist at the commit), URLs, and the unlined "Sources" lists at the end of each document. Each document's "Sources" list equals the set of files it cites by line, except that `onboarding.md` lists `docugen-client/README.md` without citing it by line.
- **`onboarding.md` differs between the delivered commit and `origin/main`.** One line (L138) was edited in a later commit, `734be3f` (2026-11-25, authored as "Claude", the same commit that rewrote `CLAUDE.md` section 3.6): the delivered text cited `CLAUDE.md:144-152`, now `CLAUDE.md §3.6` (no line numbers). I took the `origin/main` version as instructed: 371 citations. As delivered there are 372; the extra one (`CLAUDE.md:144-152`) is in bounds and correct at `82ca053` (section 3.6, lines 144-152).
- **The bounds test cannot tell commits apart.** The same 371 pass at `8d5e1dc`, `c01f41c` and today's `origin/main`; exactly 7 of the 27 commits pass it (`82ca053`, `8d5e1dc`, `c5b744d` and the four with the invoices change); the other 20 (all without the stop feature) fail it with 3 to 11 citations out of bounds, mostly `openapi:1646-1851`, `http.py:129-151` and `CLAUDE.md:245-257`. The content check in (a) is what pins the commit, and (d) is what shows the lines say what the sentences say.

## (c) Method of the sample

**Statement definition.** In each document, skipping headings, fenced code and image lines, a unit is a table row, a list item (kept whole, not split) or a sentence of a paragraph (split at `. ` before a capital letter, backtick, `*`, `(` or `[`). A unit is a *citation-bearing statement* if it contains at least one `path:N[-M]` citation and, with citations, path-like tokens and punctuation removed, still has at least 4 alphabetic words (this removes "Sources: ..." lines and bare lead-ins such as "Behaviour (...):" and "Rules (...):"). Numbering is in file order, **starting at 0**, because the draw is over `range(len(statements))`.

| Document | Statements | Of which rows / list items / sentences |
|---|---|---|
| api-reference | 85 | 24 / 7 / 54 |
| onboarding | 71 | 32 / 21 / 18 |
| architecture | 90 | 27 / 22 / 41 |
| README | 3 | 0 / 2 / 1 |
| **Total** | **249** | |

**Draw.** For each document `random.Random(20261130).sample(range(n), 10)` (a fresh generator per document), numbers in the order the generator returned them:

- api-reference (n=85): `[17, 74, 7, 42, 44, 38, 11, 21, 39, 0]`
- onboarding (n=71): `[17, 7, 42, 44, 38, 11, 21, 39, 56, 0]`
- architecture (n=90): `[17, 74, 7, 42, 44, 38, 11, 84, 81, 86]`
- README (n=3) has fewer than 10: all taken, `[0, 1, 2]`.

**Shortfall: 7.** Taken from the other documents in the order api-reference, onboarding, architecture, README, one at a time (round robin), skipping a document with nothing left: api-reference 3, onboarding 2, architecture 2, README 0 (all its statements were already taken). Within each document, in that order, `rng2.sample(sorted(not-yet-drawn indices), quota)` with one shared `rng2 = random.Random(20261131)`: api-reference `[64, 71, 83]`, onboarding `[16, 43]`, architecture `[23, 28]`. (Reading "in the order" as "fill api-reference first" instead would put all 7 in api-reference; I took the round-robin reading and did not try the other.) Final sample: api-reference 13, onboarding 12, architecture 12, README 3 = 40. The script is in Appendix A and the complete numbered statement list in Appendix B, so the draw can be repeated exactly.

**Two omissions in my own definition, found after the draw and not acted on.** The 4-word threshold excluded two terse claims that arguably are statements: `onboarding` L99 "Node 20 or later (web-portal/package.json:7-9)" and `api-reference` L227 `Response 200: {"keys": [ApiKey, ...]} (openapi:1109-1113, ...)`. With a 3-word threshold the lists would be 251 statements instead of 249 and all later indexes would shift. I kept the definition fixed rather than redraw after seeing the sample; the effect is under 1% of the population.

**Judging rule.** For each statement I read every cited range at `82ca053` with 5 lines of context each side, and judged only against that. *SUPPORTED* needs every substantive element (name, number, behaviour) of the statement to be on the cited lines or within the 5-line margin, or on another range the same statement cites. Two things do not reduce a verdict: a response status code that merely introduces a schema (`Response 201 (CreatedSession)`: I checked it at the operation and noted it), and a generic label ("a library"). Anything else not shown by the cited lines but true elsewhere is *PARTLY* ("citation only"); anything wrong or overstated is *PARTLY* ("statement") or *NOT SUPPORTED*. Every PARTLY below is tagged minor or material; all 6 are minor.

## (d) The 40 judgements

Doc line = line of the statement in the document on `origin/main`. Cited ranges are relative to `82ca053`.

| # | Document, index, line | Statement (short) | Cited | Verdict | Reason | Kind of error |
|---|---|---|---|---|---|---|
| 1 | api-reference[0] L3 (first draw) | contract is hand-written OpenAPI 3.0.3, title "Fibtec DocuGen API", version 1.0.0, kept equal by conformance tests | openapi:1-5; CLAUDE.md:176-178 | **SUPPORTED** | Lines 1-5 give `openapi: 3.0.3`, the title and `version: 1.0.0`; CLAUDE.md:177-178 says hand-written and that conformance tests keep it equal to the API. | - |
| 2 | api-reference[7] L30 (first draw) | a route the key API lacks is the gateway's own 403 before any key is looked at | openapi:72-77 | **SUPPORTED** | Lines 72-73 say this in nearly the same words. | - |
| 3 | api-reference[11] L36 (first draw) | Ids: lowercase hyphenated UUID; other values and others' sessions are 404; a person sees own sessions, an owner the organisation's | openapi:87-91, 1189-1196, 217-219 | **SUPPORTED** | `SessionId` parameter (1193-1196) and lines 89-91 state the UUID and 404 rules; 218 states "those of everyone in the organisation" for an owner. | - |
| 4 | api-reference[17] L47 (first draw) | route row: POST /sessions/github, createGithubSession, no key scope, not on key API, tag GitHub | openapi:256-301 | **SUPPORTED** | `operationId: createGithubSession`, `tags: [GitHub]`, no `x-required-scope` and no key-API `servers` entry in the block. | - |
| 5 | api-reference[21] L51 (first draw) | route row: POST /sessions/{id}/start, startSession, scope document, key API "not yet", tag Pipeline | openapi:436-498 | **SUPPORTED** | `operationId: startSession`, `x-required-scope: document`, `x-not-yet-for-keys: true`, `tags: [Pipeline]` at 440-443. | - |
| 6 | api-reference[38] L69 (first draw) | key API registers exactly seven routes (POST/GET /sessions, GET/DELETE /sessions/{id}, quote, delivery, GET /billing) | api_stack.py:402-410 | **SUPPORTED** | Lines 404-410 are exactly seven `key_route(...)` calls with those methods and paths. | - |
| 7 | api-reference[39] L69 (first draw) | POST /billing/webhook exists on the portal API, is Stripe's call, signed with a secret only Stripe and the portal hold, not in the contract | openapi:12-14; api_stack.py:379 | **SUPPORTED** | openapi:12-14 say so almost word for word; api_stack.py:379 adds the `webhook` POST resource under the portal API's `billing` root with no authorizer. | - |
| 8 | api-reference[42] L91 (first draw) | GET /me response 200: email, role (owner/member), mode (pilot, closed, unknown: treat unknown as closed), may_start | openapi:1399-1413 | **PARTLY** | The `Me` schema matches fields, enums and types exactly, but "treat `unknown` as closed" is not on the cited lines; it is at openapi:133-134 (the `/me` description). | citation only (minor): clause true, in the same file, outside the cited range |
| 9 | api-reference[44] L101 (first draw) | Response 201 (CreatedSession): session_id, upload (url, fields; S3 presigned form for this session's zip only), upload_expires_at | openapi:1542-1560 | **SUPPORTED** | `CreatedSession` requires exactly those three fields; `UploadForm` is "A presigned S3 form for this session's zip only" with `url` and `fields`. (The 201 status itself sits at openapi:180 and was checked there.) | - |
| 10 | api-reference[74] L216 (first draw) | POST /api-keys body: label (length limits removed, required), scopes (one or more of read/document/delivery, required), expires_at, daily_cap_pence, no other keys | openapi:1828-1851 | **SUPPORTED** | `CreateApiKeyRequest`: `additionalProperties: false`, `required: [label, scopes]`, label length limits (values removed), scopes minItems 1 enum read/document/delivery, both optional fields present. | - |
| 11 | api-reference[64] L176 (shortfall) | POST pull-request response 200: pull_request (url on github.com, number) and created | openapi:1695-1710 | **SUPPORTED** | `PullRequest` requires `pull_request` {`url` with a github.com pattern, `number`} and `created`. (The 200 status is at openapi:664.) | - |
| 12 | api-reference[71] L206 (shortfall) | POST /billing/checkout: an API key cannot call this route | openapi:986-1002, 1772-1789 | **SUPPORTED** | Line 1002 ends the description with "**An API key cannot call this route.**"; 1772-1789 are the request/response schemas and neither add nor contradict. | - |
| 13 | api-reference[83] L284 (shortfall) | because the key API does not serve start yet, `docugen start` and `docugen run` cannot start a session against it | docugen-client/README.md:11-20, 57-62, 99-111 | **SUPPORTED** | Lines 16-18: "the key API does not serve `start` to keys yet ... so `docugen start` and `docugen run` cannot start a session against it until then". | - |
| 14 | onboarding[0] L7 (first draw) | DocuGen reads a repository, runs Claude Code in the box and delivers verified documentation as a zip, PDFs or a GitHub pull request | README.md:3; CLAUDE.md:12-15 | **PARTLY** | Reading a repository (GitHub or zip), Claude Code in a sandboxed "box" and "verified documentation" are all on the cited lines, but they say the delivery goes "to GitHub or as a zip"; "PDFs" and "pull request" are not on them (they are true: README.md:77-85, openapi:633-650). | citation only (minor): additions true elsewhere in the repository |
| 15 | onboarding[7] L20 (first draw) | row: infra/README.md holds context keys and stacks | CLAUDE.md:255 | **SUPPORTED** | CLAUDE.md:255: "infra/README.md, service/README.md  context keys and stacks; the trusted side of a session". | - |
| 16 | onboarding[11] L52 (first draw) | each component has its own venv or npm project and its own CI job with a path filter | CLAUDE.md:195-196 | **PARTLY** | Lines 195-196 are the section heading: "each job has a path filter". The per-component venv / npm project half is in the code block at 197-213 (the npm line is 212-213, beyond the 5-line margin). | citation only (minor): range covers the heading, not the body |
| 17 | onboarding[16] L83 (shortfall) | synth needs no AWS credentials | CLAUDE.md:204-209 | **SUPPORTED** | Line 206 comment: "synth and lint both modes, no AWS credentials". | - |
| 18 | onboarding[17] L91 (first draw) | CI runs docugen-client on Python 3.11 and 3.12 with a coverage floor of 90 | CLAUDE.md:210-211; docugen-client.yml:38 | **SUPPORTED** | CLAUDE.md:210 "Python 3.11 and 3.12", 211 "# floor 90"; the workflow matrix at line 38 is `["3.11", "3.12"]`. | - |
| 19 | onboarding[21] L108 (first draw) | never log, print or commit a secret, key, token, presigned URL, address or any part of customer code | CLAUDE.md:66 | **SUPPORTED** | CLAUDE.md:66 is the same list of seven items, in the same order. | - |
| 20 | onboarding[38] L132 (first draw) | row: editing a document in docs/ means running the service tests; test_k4_docs.py holds some documents to rules | CLAUDE.md:184-186 | **SUPPORTED** | 184 names `service/tests/test_k4_docs.py` holding the key-API review and spec §47 to the rule; 185-186 say to run the service tests after editing a document in docs/. | - |
| 21 | onboarding[39] L134 (first draw) | legal and billing-law points are the owner's last phase: do not edit terms.html, privacy.html or legal drafts unless a test holds the sentence and fails; list the false sentences instead | CLAUDE.md:189-190 | **SUPPORTED** | Lines 189-190 say exactly this. | - |
| 22 | onboarding[42] L144 (first draw) | row: start-session.sh checks and uploads a zip, starts the execution named by the session id; refuses at --max-running (default removed), advice not a limit | README.md:67-76 | **SUPPORTED** | Lines 67-72: checks the zip, uploads it, starts the execution "named by the session id", refuses when `--max-running` (default removed) are running, "advice to the operator, not a limit". The script name is at README.md:42. | - |
| 23 | onboarding[43] L145 (shortfall) | row: session-status.sh prints execution status, last state and, for a failure, the Fail state's name and a fixed message | README.md:73-76 | **PARTLY** | Lines 73-76 print the Fail state's name for a failure but the error type and fixed message only "for a step that is one of the service's own functions"; a box-task failure is "shown by its error code only". The row drops that condition. | statement (minor): slight overstatement by compression |
| 24 | onboarding[44] L146 (first draw) | row: fetch-delivery.sh downloads delivered.zip, delivery-link.sh prints a presigned link (a secret) | README.md:86-91 | **SUPPORTED** | `fetch` downloads `delivered.zip` (86-87); `link` prints a presigned link and "The link is a secret" (89-90). Script names are at README.md:54, 58. | - |
| 25 | onboarding[56] L168 (first draw) | glossary: Box = the sandboxed ECS Fargate task that runs Claude Code on one session's source | README.md:3; box_stack.py:1-13 | **PARTLY** | box_stack.py:1-13 confirm one Fargate task per session started with ecs:RunTask and no task role; neither cited location names Claude Code or says "sandboxed" (that is CLAUDE.md:12-13 and README.md:12). | citation only (minor): true, support is at other lines |
| 26 | architecture[7] L16 (first draw) | row: openapi/docugen-api-v1.yaml is the hand-written public contract kept equal to the API by conformance tests | CLAUDE.md:43, 176-178 | **SUPPORTED** | CLAUDE.md:43 "the hand-written public contract (conformance tests hold it)"; 177 "its conformance tests keep it equal to the API". | - |
| 27 | architecture[11] L20 (first draw) | row: one spikes/ subdirectory (name removed) holds a spike and probes (details removed), not production code | README.md:148-151; CLAUDE.md:47 | **SUPPORTED** | README.md:150-151 describe the spike and the probes (words removed); CLAUDE.md:47 "(not production code)". | - |
| 28 | architecture[17] L39 (first draw) | ENV stands for the deployment name `env_name`, default `pilot` | settings.py:90 | **SUPPORTED** | Line 90: `env_name: str = "pilot"`; stack names are built as `docugen-{settings.env_name}-...` (infra/app.py:77-79). | - |
| 29 | architecture[23] L69 (shortfall) | a session row moves through eleven statuses, defined in one place | store.py:31-33 | **SUPPORTED** | Lines 31-33 define eleven names and the `STATUSES` tuple of all eleven. | - |
| 30 | architecture[28] L79 (shortfall) | the session-sequence diagram follows the flow in flow.py and the state machine definition | flow.py:95-290; orchestration_stack.py:415-471 | **SUPPORTED** | Judged by reading `diagrams/session-flow.mmd`: its create, quote, start (claim, reserve, slots, StartExecution), Ingest/Prepare/RunBox/Deliver/Cleanup and delivery steps match flow.py:95-293 and the definition at orchestration_stack.py:415-470. (Its last status-handler step comes from status.py, not cited.) | - |
| 31 | architecture[38] L105 (first draw) | row: DeliverPartial is the same as Deliver after a box that failed or hit a limit, labelled complete: false | orchestration_stack.py:453-455 | **SUPPORTED** | 453-455: "The box failed or hit a limit: whatever output it left is re-verified and, if it passes, delivered labelled partial" and `deliver_states("DeliverPartial", complete=False, ...)`. | - |
| 32 | architecture[42] L112 (first draw) | cleanup on every path; CleanupFailed after a successful run; otherwise the earlier failure stays and the lifecycle rule is the backstop | orchestration_stack.py:22-25 | **SUPPORTED** | Lines 22-25 say each failure goes through its own Cleanup state, CleanupFailed after the box finished, the earlier failure kept otherwise, "the lifecycle rule is the backstop". | - |
| 33 | architecture[44] L114 (first draw) | reaper: a schedule stops any box task older than a set age; worst case follows from it (values removed) | orchestration_stack.py:34-37; service/README.md:28 | **SUPPORTED** | Lines 34-37 describe the schedule, the age after which a task is stopped and the resulting worst case (values removed); service/README.md:28 repeats the age. | - |
| 34 | architecture[74] L184 (first draw) | row: docugen-ENV-box holds network, ECS cluster, task definition, log group, metric filters | app.py:78; box_stack.py:1-42 | **SUPPORTED** | app.py:78 creates `docugen-{env}-box`; the docstring names the network, cluster, task definition (line 1), the log group (15) and the two metric filters (17-36). | - |
| 35 | architecture[81] L191 (first draw) | row: docugen-ENV-alerts holds alerts topic, alarms, monthly budget | app.py:111 | **SUPPORTED** | Line 111 creates `docugen-{env}-alerts`; the comment at 109 says "an SNS topic with the alerts address, the alarms and the monthly budget". | - |
| 36 | architecture[84] L194 (first draw) | deployment described in pilot mode only; portal at docugen.fibtec.co.uk, key API at api.docugen.fibtec.co.uk | CLAUDE.md:23; settings.py:115, 128 | **SUPPORTED** | CLAUDE.md:23 gives all three; settings.py:115 `portal_domain` and :128 `key_api_domain` have the same two defaults. | - |
| 37 | architecture[86] L199 (first draw) | docugen-client: library and CLI with one runtime dependency httpx; ten commands listed | pyproject.toml:14-17; docugen-client/README.md:99-111 | **SUPPORTED** | pyproject.toml:15,17 "One runtime dependency ... httpx"; README table 101-111 lists exactly preview, quote, start, wait, fetch, list, status, delete, balance, run. ("Library" is not on the cited lines; it is at README.md:3 and pyproject.toml:6 and is only a label.) | - |
| 38 | README[0] L3 (first draw) | this set documents fibtec-docugen, the service side of DocuGen, which reads a repository and delivers verified documentation | README.md:3 | **SUPPORTED** | Line 3 gives the name, "reads a repository (GitHub, or an uploaded zip)", and "delivered to GitHub or as a zip"; "service side" is line 5; "verified" is the document's word for "Documentation that stays true to the code". | - |
| 39 | README[1] L30 (first draw) | two sibling repositories (claude-docker-ecs, fibtec-docugen-plugin) are not part of this source; internals not described | README.md:8-17 | **SUPPORTED** | Lines 8-13 name exactly those two repositories as "the rest"; the second sentence concerns this document set itself. | - |
| 40 | README[2] L32 (first draw) | the repository's README says service and infrastructure are "still to come" while describing them as built; its CLAUDE.md says the README is out of date | README.md:5-6; CLAUDE.md:4 | **PARTLY** | README.md:5-6 "(all still to come)" and CLAUDE.md:4 "README.md is out of date (it says the service and infrastructure are 'still to come')" are quoted correctly; "while describing them as built" is not on the cited lines (it is README.md:19-21 and 143). | citation only (minor): true, support is at other lines |

For each of the six PARTLY statements I also checked whether the source changed after `82ca053`. Only the cited ranges of `api-reference[42]` (`openapi`, shifted by the invoices PR) and `onboarding[11]` (`CLAUDE.md`, which grew) are different on `origin/main`; in both the shortfall already exists at `82ca053`, so "the source changed" is not the cause of any of the six.

## (e) Totals

| Document | Sampled | SUPPORTED | PARTLY | NOT SUPPORTED | CANNOT JUDGE |
|---|---|---|---|---|---|
| api-reference | 13 | 12 | 1 | 0 | 0 |
| onboarding | 12 | 8 | 4 | 0 | 0 |
| architecture | 12 | 12 | 0 | 0 | 0 |
| README | 3 | 2 | 1 | 0 | 0 |
| **All** | **40** | **34** | **6** | **0** | **0** |

- Strict reading (the table above): 34 of 40 (85%) SUPPORTED.
- Lenient reading, counting a "citation only (minor)" PARTLY as supported because the claim is true and the cited file contains it: 39 of 40 (97.5%); the one remaining PARTLY is the `session-status.sh` row, a slight overstatement.
- Zero statements were found to be false or unfindable. With 0 of 40, the 95% upper bound for the NOT SUPPORTED rate in the population is about 7% (rule of three, 3/40 = 7.5%); the strict PARTLY rate of 15% (6 of 40) has a wide 95% interval (Wilson, roughly 7% to 29%).
- Kinds of the six non-SUPPORTED: 5 citation only (range too narrow or points at a neighbouring line), 1 statement (overstatement by compression), 0 source-changed-later.
- Where the PARTLY cases are: onboarding 4 of 12, api-reference 1 of 13, README 1 of 3, architecture 0 of 12. The numbers per document are too small to say the differences are real.

## (f) Best five and worst five

**Best five** (specific, checkable, all correct):

1. architecture.md L114: the paragraph on the reaper, a schedule that stops any box task older than a set age as a backstop, and the worst-case run time that follows (values removed), against orchestration_stack.py:34-37, which gives the same schedule, age and worst case in the same terms.
2. api-reference.md L69: "The key API registers exactly seven routes: `POST` and `GET /sessions`, `GET` and `DELETE /sessions/{id}`, `POST .../quote`, `GET .../delivery` and `GET /billing`" against api_stack.py:404-410, which are exactly seven `key_route(...)` calls with those methods and paths.
3. api-reference.md L3: "(OpenAPI 3.0.3, title \"Fibtec DocuGen API\", version 1.0.0)" against openapi:1-5: `openapi: 3.0.3`, `title: Fibtec DocuGen API`, `version: 1.0.0`.
4. architecture.md L199: "one runtime dependency, `httpx`. Commands are `preview`, `quote`, `start`, `wait`, `fetch`, `list`, `status`, `delete`, `balance` and `run`" against pyproject.toml:15-17 ("One runtime dependency ... httpx") and the ten-row command table at docugen-client/README.md:101-111.
5. onboarding.md L91: "CI runs it on Python 3.11 and 3.12 with a coverage floor of 90" against CLAUDE.md:210-211 and the workflow matrix `["3.11", "3.12"]` at docugen-client.yml:38, two files, three facts, all matching.

**Worst five.** None is wrong in substance; these are the five where the cited lines are furthest from the sentence.

1. onboarding.md L145: "Execution status, last state and, for a failure, the Fail state's name and a fixed message" (README.md:73-76). The source: "for a failure the Fail state's name and, for a step that is one of the service's own functions, its error type and fixed message ... The failure of the box task is shown by its error code only". The row drops the condition, so a box failure would be expected to print a message and does not.
2. onboarding.md L7: "delivers verified documentation as a zip, PDFs or a GitHub pull request (README.md:3, CLAUDE.md:12-15)". The cited lines say "to GitHub or as a zip"; neither "PDFs" nor "pull request" is on them (both are true: README.md:77-85, openapi:633-650).
3. onboarding.md L168: "The sandboxed ECS Fargate task that runs Claude Code on one session's source (README.md:3, infra/stacks/box_stack.py:1-13)". box_stack.py:1-13 say one Fargate task per session with no task role; README.md:3 is the product tagline. "Claude Code" and "sandboxed" are on neither (CLAUDE.md:12-13, README.md:12).
4. api-reference.md L91: "`mode` (`pilot`, `closed` or `unknown`: treat `unknown` as closed)" cited to openapi:1399-1413. That range is the `Me` schema (`enum: [pilot, closed, unknown]`); the advice is at openapi:133-134.
5. onboarding.md L52: "Each component has its own virtual environment or npm project and its own CI job with a path filter (CLAUDE.md:195-196)". Lines 195-196 are the heading of the section and carry only "each job has a path filter"; the rest is in the code block below.

(A sixth, README.md L32, is of the same kind: "while describing them as built" is not on README.md:5-6 or CLAUDE.md:4.)

## (g) Limits of this check, stated plainly

- One reviewer, and an AI (Claude Sonnet 5.5). The documents were themselves written by a Claude Code run, so a shared blind spot is possible. Nobody else checked my judgements.
- A sample of 40 out of 249 citation-bearing statements (about 16%) under my definition. The definition of "statement" (how list items and long sentences are cut, the 4-word filter) is mine; another reviewer would get different numbers and a different draw. Appendix B lists my segmentation (not published in this copy). A 0-in-40 result bounds the NOT SUPPORTED rate only to about 7% at 95% confidence.
- PARTLY is a matter of degree. My rule (every name, number and behaviour must be on the cited lines or within 5 lines, with two stated exemptions) is strict; a more lenient reviewer would call 5 of my 6 PARTLY "SUPPORTED". I give both readings in (e).
- Claims without a citation were not checked at all. They are numerous: counting rows, list items and sentences with at least 6 words, about 168 of roughly 407 (about 40%) carry no `path:N` citation of their own (api-reference 107 of 185, architecture 34 of 123, onboarding 12 of 81, README 15 of 18; many sit under a lead-in that cites a range, such as the error-code table and the field tables). The README's sentence "Every statement names the file and line it came from" is therefore too strong. This count is rough.
- I judged against the text of the source at `82ca053`. I did not run the code or the tests, so "conformance tests keep it equal" is supported as what the repository says, not as something verified. Claims about other repositories (`claude-docker-ecs`, `fibtec-docugen-plugin`) and about deployed systems are outside what the source shows.
- The diagrams, the PDF and the manifest were not judged, except that `session-flow.mmd` was read to judge `architecture[28]` and the manifest was used to identify the source commit.
- The source commit is the best fit, not a proof. `8d5e1dc`, `c5b744d` and `82ca053` cannot be told apart by what the documents cite, and the uploaded zip itself was not available to compare.

## Things that surprised me

1. **The run did not read the tip of `main`.** `main` was at `c01f41c` (invoices PR #134 and Stop-button PR #135 merged, 18:22 UTC), but the 36 files the documents rely on match `8d5e1dc`/`82ca053` exactly (before the invoices change), by citation content and by the manifest's sha256. The documents are consistent with their source but lack changes that were already on `main` 1 h 24 min before they were generated (`c01f41c`, 18:22:56 UTC; generation 19:47:18 UTC); they list 24 contract operations where `main` had 26.
2. **No sampled statement was false.** The six imperfections are about citation scope or compression, not about wrong facts. `onboarding.md` had most of them (4 of 12), but the numbers are small.
3. **Line numbers are accurate to the line.** In the sample, ranges such as `CLAUDE.md:176-178`, `store.py:399-400`, `store.py:405`, `store.py:460` and `openapi:1745` land exactly on the sentence, code line or enum value they are cited for; the typical imperfection was a range that is right but too narrow, not one that is shifted. In-bounds alone proves little (it also passes at the wrong commit); the exact landing is the real evidence.
4. **`onboarding.md` L138 was changed the day after delivery** (`734be3f`, 2026-11-25, in the same commit that rewrote `CLAUDE.md` section 3.6): a line citation became a section reference. The docs set on `main` is thus not purely the delivered text.

## Appendix A: the draw (repeatable)

```python
import random
# statements[doc] = list of citation-bearing statements in file order (Appendix B, not published here), 0-based
order = ["api-reference", "onboarding", "architecture", "README"]
drawn = {}
for d in order:
    n = len(statements[d])
    drawn[d] = random.Random(20261130).sample(range(n), 10) if n >= 10 else list(range(n))
short = 40 - sum(len(v) for v in drawn.values())          # 7
quota = {d: 0 for d in order}; left = short
while left:                                                # round robin in the stated order
    moved = False
    for d in order:
        if left and quota[d] < len(statements[d]) - len(drawn[d]):
            quota[d] += 1; left -= 1; moved = True
    if not moved: break
rng2 = random.Random(20261131)
for d in order:
    if quota[d]:
        rest = sorted(set(range(len(statements[d]))) - set(drawn[d]))
        drawn[d] += rng2.sample(rest, quota[d])
```

Result: api-reference `[0, 7, 11, 17, 21, 38, 39, 42, 44, 74]` + `[64, 71, 83]`; onboarding `[0, 7, 11, 17, 21, 38, 39, 42, 44, 56]` + `[16, 43]`; architecture `[7, 11, 17, 38, 42, 44, 74, 81, 84, 86]` + `[23, 28]`; README `[0, 1, 2]` (the first lists are printed sorted; the generator returned them in the order shown in (c)).

## Appendix B: not published in this copy

The numbered list of all 249 statements (it quotes the private documents) is left out. The draw in Appendix A can be repeated only by someone who holds those documents.
