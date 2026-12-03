"""A3 (diagram label grounding) and B3 (required diagram coverage): the nine types, the labels each syntax shows, the
lookup against the source, the required set, and hostile diagrams. Diagram text is data: nothing here renders or runs it."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from docugen.quality import diagrams as D
from docugen.quality.fs import Budget, load_docs
from docugen.quality.model import Component, wilson_lower
from docugen.quality.score import Report, score
from docugen.quality.surface import Surface
from tests.quality.util import write_tree


def mm(text: str) -> D.Diagram:
    return D.build("x.mmd", 0, "mermaid", text)


def pu(text: str) -> D.Diagram:
    return D.build("x.puml", 0, "plantuml", text)


def labels(d: D.Diagram) -> list[str]:
    return [n.label for n in d.nodes]


def found(root: Path) -> D.DiagramSet:
    b = Budget()
    return D.find_diagrams(load_docs(str(root), b), b)


# ── the nine types ───────────────────────────────────────────────────────────────────────────────────────────
MERMAID_KINDS = [
    ("flowchart TD\n    A --> B\n", "flowchart"), ("graph LR\n    A-->B\n", "flowchart"), ("flowchart\n    A\n", "flowchart"),
    ("sequenceDiagram\n    A->>B: hi\n", "sequence"), ("classDiagram\n    class A\n", "class"),
    ("stateDiagram-v2\n    [*] --> A\n", "state"), ("stateDiagram\n    [*] --> A\n", "state"),
    ("erDiagram\n    A ||--o{ B : has\n", "er"),
    # leading comments, directives and front matter do not change the type
    ("%% a comment\n\nflowchart TD\n    A --> B\n", "flowchart"),
    ("%%{init: {'theme': 'dark'}}%%\nsequenceDiagram\n    A->>B: x\n", "sequence"),
    ("%%{\n  init: {}\n}%%\nclassDiagram\n    class A\n", "class"),
    ("---\ntitle: T\n---\nerDiagram\n    A ||--o{ B : has\n", "er"),
    ("flowchart TD; A --> B\n", "flowchart"),
]


@pytest.mark.parametrize("text, kind", MERMAID_KINDS)
def test_mermaid_types_by_the_first_keyword(text: str, kind: str) -> None:
    assert mm(text).kind == kind


@pytest.mark.parametrize("text", [
    "", "\n\n", "gantt\n    title x\n", "pie\n    \"a\": 1\n", "mindmap\n  root\n", "journey\n", "gitGraph\n",
    "flowchart-elk TD\n    A --> B\n", "A --> B\n", "---\ntitle: never closed\nflowchart TD\n", "FLOWCHART TD\n    A-->B\n",
    "%% only a comment\n", "sequencediagram\n    A->>B: x\n",
])
def test_mermaid_that_is_none_of_the_five_is_unclassified_and_never_guessed(text: str) -> None:
    d = mm(text)
    assert d.kind is None and d.nodes == []


PLANTUML_KINDS = [
    ("@startuml\n[Portal] --> [Api]\n@enduml\n", "component"),
    ("@startuml\ncomponent Foo\ncomponent Bar\nFoo --> Bar\n@enduml\n", "component"),
    ("@startuml\ninterface IFoo\n@enduml\n", "component"),
    ("@startuml\npackage \"Callers\" {\n  [web]\n}\n@enduml\n", "component"),
    ("@startuml\npackage \"Callers\" {\n}\n@enduml\n", "component"),                          # a package alone: documented fallback
    ("@startuml\nnode \"server\" {\n  [app]\n}\n@enduml\n", "deployment"),                    # node wins over [x]
    ("@startuml\nnode \"n\" {\n  component \"c\" as C\n}\n@enduml\n", "deployment"),
    ("@startuml\nartifact app.jar\n@enduml\n", "deployment"),
    ("@startuml\ndeployment d\n@enduml\n", "deployment"),
    ("@startuml\ncloud \"AWS\" as A\ndatabase \"db\" as B\nA --> B\n@enduml\n", "deployment"),   # cloud and database alone
    ("@startuml\ndatabase \"db\"\n@enduml\n", "deployment"),
    ("@startuml\ncloud \"C\"\npackage \"P\" {\n  [x]\n}\n@enduml\n", "component"),                 # [x] decides over cloud
    ("@startuml\nstart\n:do it;\nstop\n@enduml\n", "activity"),
    ("@startuml\nif (ok?) then (yes)\n  :a;\nelse (no)\n  :b;\nendif\n@enduml\n", "activity"),
    ("@startuml\n(*) --> \"First\"\n@enduml\n", "activity"),
    ("@startuml\nactor User\nusecase \"Sign in\" as UC1\nUser --> UC1\n@enduml\n", "use_case"),
    ("@startuml\n(Login) as L\n@enduml\n", "use_case"),
    ("@startuml\n:Admin: --> (Login)\n@enduml\n", "use_case"),
    ("@startuml\nactor A\nA --> (Open)\n@enduml\n", "use_case"),
    ("@startuml\nrectangle \"Sys\" {\n  usecase \"U\" as U\n}\n@enduml\n", "use_case"),
    # a comment, a note or a title never decides
    ("@startuml\n' node \"commented\"\n/' node x\ncloud y '/\ntitle node\nnote left : node\n[a] --> [b]\n@enduml\n", "component"),
    ("@startuml\nnote left of A\n node inside a note\nend note\n[a] --> [b]\n@enduml\n", "component"),
    ("[a] --> [b]\n", "component"),                                                           # no @startuml: the whole text
]


@pytest.mark.parametrize("text, kind", PLANTUML_KINDS)
def test_plantuml_types_by_documented_keywords(text: str, kind: str) -> None:
    assert pu(text).kind == kind


@pytest.mark.parametrize("text", [
    "@startuml\nparticipant A\nparticipant B\nA -> B : hi\n@enduml\n",
    "@startuml\ndatabase \"D\" as D\nparticipant A\nA -> D\n@enduml\n",                      # a sequence diagram with a database
    "@startuml\nclass Foo {\n}\n@enduml\n", "@startuml\nclass A\nclass B\nA --> B\n@enduml\n", "@startuml\nstate A\n[*] --> A\n@enduml\n",
    "@startuml\n[*] --> A\n@enduml\n", "@startmindmap\n* root\n@endmindmap\n", "@startgantt\n[T] lasts 3 days\n@endgantt\n",
    "@startuml\n@enduml\n", "", "@startuml\nactor A\nactor B\n@enduml\n",                    # actors alone: sequence or use case, not guessed
    "@startuml\npackage \"P\" {\n}\ndatabase \"D\"\n@enduml\n",                              # package + database, nothing else: mixed
    "@startuml\nstart\n:x;\nusecase \"U\" as U\n@enduml\n",                                  # two families at once
    "@startuml\nstart\n:x;\n[a] --> [b]\n@enduml\n",
])
def test_plantuml_that_fits_none_or_two_types_is_unclassified(text: str) -> None:
    d = pu(text)
    assert d.kind is None and d.nodes == []


def test_each_of_the_nine_types_is_found_and_counted_from_files(tmp_path: Path) -> None:
    files = {"d.md": "# T\n"}
    for kind, text in {"flowchart": "flowchart TD\n A --> B\n", "sequence": "sequenceDiagram\n A->>B: x\n", "class": "classDiagram\n class A\n",
                       "state": "stateDiagram-v2\n [*] --> A\n", "er": "erDiagram\n A ||--o{ B : x\n"}.items():
        files[f"diagrams/{kind}.mmd"] = text
    files["diagrams/component.puml"] = "@startuml\n[a] --> [b]\n@enduml\n"
    files["diagrams/deployment.puml"] = "@startuml\nnode \"n\" {\n}\n@enduml\n"
    files["diagrams/activity.puml"] = "@startuml\nstart\n:x;\nstop\n@enduml\n"
    files["diagrams/use_case.puml"] = "@startuml\nusecase \"U\" as U\n@enduml\n"
    files["diagrams/other.mmd"] = "gantt\n"
    ds = found(write_tree(tmp_path / "docs", files))
    assert dict(ds.type_counts()) == {t: 1 for t in D.TYPES}
    assert (ds.total, ds.unclassified, ds.files, ds.fenced, ds.unreadable, ds.unclosed) == (10, 1, 10, 0, 0, 0)


@pytest.mark.parametrize("name", ["a.mmd", "a.mermaid", "a.puml", "a.plantuml", "a.pu", "dir/sub/a.MMD"])
def test_diagram_file_extensions(tmp_path: Path, name: str) -> None:
    text = "flowchart TD\n A --> B\n" if name.lower().endswith(("mmd", "mermaid")) else "@startuml\n[a] --> [b]\n@enduml\n"
    assert found(write_tree(tmp_path / "docs", {"d.md": "# T\n", name: text})).total == 1


def test_other_files_are_not_diagrams(tmp_path: Path) -> None:
    ds = found(write_tree(tmp_path / "docs", {"d.md": "# T\n", "a.svg": "<svg/>", "a.txt": "flowchart TD\n", "mmd": "x", ".mmd.bak": "x"}))
    assert ds.total == 0 and ds.files == 0


# ── fenced blocks ────────────────────────────────────────────────────────────────────────────────────────────
FENCED = """# T

Some text.

```mermaid
flowchart TD
    A[alpha_one] --> B[beta_two]
```

```plantuml
@startuml
[Portal] --> [Api]
@enduml
```

~~~puml
@startuml
start
:x;
@enduml
~~~

```Mermaid title="x"
sequenceDiagram
    A->>B: hi
```

```python
flowchart TD
    never --> read
```

<!--
```mermaid
erDiagram
    A ||--o{ B : hidden
```
-->

````markdown
```mermaid
classDiagram
    class Inner
```
````
"""


def test_fenced_blocks_are_diagrams_of_their_own_syntax(tmp_path: Path) -> None:
    ds = found(write_tree(tmp_path / "docs", {"d.md": FENCED}))
    assert [(d.syntax, d.kind, d.path) for d in ds.diagrams] == [
        ("mermaid", "flowchart", "d.md"), ("plantuml", "component", "d.md"), ("plantuml", "activity", "d.md"),
        ("mermaid", "sequence", "d.md")]
    assert (ds.fenced, ds.files, ds.unclosed, ds.unreadable) == (4, 0, 0, 0)     # not the python, not the comment, not the nested one


def test_a_fenced_node_carries_the_documents_line(tmp_path: Path) -> None:
    ds = found(write_tree(tmp_path / "docs", {"d.md": FENCED}))
    first = ds.diagrams[0]
    assert first.offset == 5 and [(n.label, first.offset + n.line) for n in first.nodes] == [("alpha_one", 7), ("beta_two", 7)]


def test_an_unclosed_fence_is_ignored_and_counted_and_does_not_swallow_the_rest(tmp_path: Path) -> None:
    ds = found(write_tree(tmp_path / "docs", {"d.md": "# T\n\n```mermaid\nflowchart TD\n  A[x_one] --> B\n\nmore text and\n\n```mermaid\nerDiagram\n",
                                              "e.md": "# E\n\n```mermaid\nflowchart TD\n  A --> B\n```\n"}))
    assert ds.total == 1 and ds.diagrams[0].path == "e.md" and ds.unclosed == 1 and ds.unreadable == 0


def test_a_closing_fence_must_be_as_long_and_of_the_same_kind(tmp_path: Path) -> None:
    text = "# T\n\n````mermaid\nflowchart TD\n  A --> B\n```\n  C --> D\n````\n"
    ds = found(write_tree(tmp_path / "docs", {"d.md": text}))
    assert ds.total == 1 and [n.handle for n in ds.diagrams[0].nodes] == ["A", "B", "C", "D"]


def test_a_markdown_file_without_a_fence_is_not_even_scanned(tmp_path: Path) -> None:
    assert found(write_tree(tmp_path / "docs", {"d.md": "# T\n\nflowchart TD\n  A --> B\n"})).total == 0


# ── labels: what each syntax shows ───────────────────────────────────────────────────────────────────────────
def test_flowchart_labels() -> None:
    d = mm('flowchart TD\n    A[Start here] --> B{Is it ok?}\n    B -->|yes| C((my_node))\n    B -- no --> D["quoted label"]\n'
           '    D --> E[(db_store)]\n    subgraph S1 [Group name]\n      F\n    end\n    classDef x fill:#fff\n    class A x\n    G --> H\n')
    assert labels(d) == ["Start here", "Is it ok?", "my_node", "quoted label", "db_store", "Group name", "F", "G", "H"]
    assert all(not n.aliased for n in d.nodes[:5]) is False                 # a node with text keeps its id apart from it
    assert [n.handle for n in d.nodes][:5] == ["A", "B", "C", "D", "E"]


def test_flowchart_edge_labels_are_not_nodes() -> None:
    d = mm("flowchart TD\n    A --> B\n    A -->|call to ghost_fn| B\n    A -- text with other_fn --> B\n")
    assert labels(d) == ["A", "B"]


def test_sequence_labels() -> None:
    d = mm("sequenceDiagram\n    autonumber\n    participant Client\n    participant Api as Portal API (my_service)\n"
           "    actor U as the user\n    Client->>Api: POST /x\n    Api-->>Client: 201\n    Client->>Cache: get\n    Note over Client,Api: ghost_fn\n"
           "    loop every minute\n      Api->>+Db: q\n    end\n")
    assert [(n.handle, n.label, n.aliased) for n in d.nodes] == [
        ("Client", "Client", False), ("Api", "Portal API (my_service)", True), ("U", "the user", True), ("Cache", "Cache", False),
        ("Db", "Db", False)]


def test_class_labels_and_bodies() -> None:
    d = mm('classDiagram\n    class Animal {\n      +int age\n      +ghost_member()\n    }\n    class Duck["A duck"]\n    class Box~T~\n'
           '    Animal <|-- Duck\n    Duck "1" --> "*" Egg : lays\n    Plain : +x()\n    namespace N {\n      class Inner\n    }\n    <<interface>> Animal\n')
    assert [(n.handle, n.label) for n in d.nodes] == [
        ("Animal", "Animal"), ("Duck", "A duck"), ("Box", "Box"), ("Egg", "Egg"), ("Plain", "Plain"), ("Inner", "Inner")]


def test_state_labels() -> None:
    d = mm('stateDiagram-v2\n    [*] --> Idle\n    Idle --> Run : go now\n    state "Long name" as long1\n    state Choice <<choice>>\n'
           '    Run --> long1\n    long1 --> [*]\n    Idle : a description\n    note right of Idle : ghost_fn\n    state Comp {\n      [*] --> Inner\n    }\n')
    assert [(n.handle, n.label, n.aliased) for n in d.nodes] == [
        ("Idle", "Idle", False), ("Run", "Run", False), ("long1", "Long name", True), ("Choice", "Choice", False), ("Comp", "Comp", False),
        ("Inner", "Inner", False)]


def test_er_labels_and_attributes() -> None:
    d = mm('erDiagram\n    CUSTOMER ||--o{ ORDER : places\n    ORDER {\n      string ghost_attr\n    }\n    LINE["Order line"] {\n      int qty\n    }\n'
           '    ORDER ||--|{ LINE : "has lines"\n    USER_META }o--|| ORDER : ""\n')
    assert [(n.handle, n.label) for n in d.nodes] == [
        ("CUSTOMER", "CUSTOMER"), ("ORDER", "ORDER"), ("LINE", "Order line"), ("USER_META", "USER_META")]


def test_plantuml_component_and_deployment_labels() -> None:
    d = pu('@startuml\ntitle ghost_title\nskinparam componentStyle rectangle\npackage "Callers" {\n  [web portal\\nReact] as Portal\n}\n'
           'node "eu-west-1" {\n  database "Table\\nmain_table" as Main\n  component Worker\n  cloud GitHub\n}\n[Plain]\n'
           'Portal --> Main : reads ghost_edge\nPortal ..> Undeclared\nWorker -right-> [Bracket]\nnote right of Main : ghost_note\n@enduml\n')
    assert [(n.handle, n.label, n.aliased) for n in d.nodes] == [
        ("Callers", "Callers", False), ("Portal", "web portal React", True), ("eu-west-1", "eu-west-1", False),
        ("Main", "Table main_table", True), ("Worker", "Worker", False), ("GitHub", "GitHub", False), ("Plain", "Plain", False),
        ("Undeclared", "Undeclared", False), ("Bracket", "Bracket", False)]


def test_plantuml_activity_and_use_case_labels() -> None:
    a = pu("@startuml\ntitle ghost\nstart\n:Load the session_row;\nif (is_quoted?) then (yes)\n  :multi\n  line action;\nelse (no)\n  stop\nendif\n@enduml\n")
    assert labels(a) == ["Load the session_row", "is_quoted?", "multi line action"]
    u = pu('@startuml\nactor "Member" as M\nrectangle "Sys" {\n  usecase "Sign in" as UC1\n  (Quote) as UC2\n}\nM --> UC1\n:Admin: --> (Open)\n@enduml\n')
    assert [(n.handle, n.label) for n in u.nodes] == [("M", "Member"), ("Sys", "Sys"), ("UC1", "Sign in"), ("UC2", "Quote"),
                                                      ("Admin", "Admin"), ("Open", "Open")]


def test_label_tokens_are_identifier_shaped_only() -> None:
    assert [(t.kind, t.value) for t in D.label_tokens("session_row Sign in CamelName MAX_COUNT --flag app.py store.save")] == [
        ("file", "app.py"), ("flag", "--flag"), ("ident", "MAX_COUNT"), ("ident", "session_row"), ("ident", "CamelName"),
        ("ident", "store"), ("ident", "save")]
    assert D.label_tokens("Sign in") == [] and D.label_tokens("Ingest") == [] and D.label_tokens("created") == []
    assert D.label_tokens("api.example.com") == [] and D.label_tokens("e.g. a.b") == []        # a host and short parts are not names


# ── A3 through the scorer ────────────────────────────────────────────────────────────────────────────────────
NAMES = [f"step_{ch}" for ch in "abcdefghijkl"]


def a3_report(tmp_path: Path, diagram: str, src_names: list[str] | None = None, *, ext: str = "mmd", docs_extra: dict[str, str] | None = None,
              source_extra: dict[str, str] | None = None) -> Report:
    names = NAMES if src_names is None else src_names
    src = {"flow.py": "".join(f"def {n}():\n    return 1\n\n" for n in names)} | (source_extra or {})
    docs = {"d.md": "# T\n"} | ({f"diagrams/x.{ext}": diagram} if diagram else {}) | (docs_extra or {})
    return score(str(write_tree(tmp_path / "docs", docs)), str(write_tree(tmp_path / "src", src)))


def flow(labels_: list[str]) -> str:
    return "flowchart TD\n" + "".join(f"    N{i}[{lab}]\n" for i, lab in enumerate(labels_))


def test_grounded_labels_are_measured(tmp_path: Path) -> None:
    a3 = a3_report(tmp_path, flow(NAMES)).result.component("A3")
    assert (a3.status, a3.k, a3.n) == ("measured", 12, 12) and a3.value == pytest.approx(wilson_lower(12, 12))
    assert a3.detail["nodes"] == 12 and a3.detail["prose_labels"] == 0 and a3.detail["diagrams"] == 1


def test_ungrounded_labels_lower_it_and_are_found_with_their_line(tmp_path: Path) -> None:
    rep = a3_report(tmp_path, flow(NAMES[:9] + ["ghost_one", "ghost_two", "GhostThree"]))
    a3 = rep.result.component("A3")
    assert (a3.status, a3.k, a3.n) == ("measured", 9, 12) and a3.value == pytest.approx(wilson_lower(9, 12))
    got = sorted((f.rule, f.path, f.line) for f in rep.findings if f.rule == "label-not-found")
    assert got == [("label-not-found", "diagrams/x.mmd", 11), ("label-not-found", "diagrams/x.mmd", 12), ("label-not-found", "diagrams/x.mmd", 13)]


def test_prose_labels_are_excluded_and_counted_never_failed(tmp_path: Path) -> None:
    a3 = a3_report(tmp_path, flow(NAMES + ["Sign in", "Ingest", "created", "A longer prose label of words"])).result.component("A3")
    assert (a3.k, a3.n) == (12, 12) and a3.detail["prose_labels"] == 4 and a3.detail["nodes"] == 16


def test_a_handle_with_a_separate_label_is_not_a_label(tmp_path: Path) -> None:
    seq = ("sequenceDiagram\n" + "".join(f"    participant H{i} as {n}\n" for i, n in enumerate(NAMES))
           + "    participant GhostHandle as Plain words\n    participant ghost_handle_two as More words\n")
    a3 = a3_report(tmp_path, seq).result.component("A3")
    assert (a3.k, a3.n) == (12, 12) and a3.detail["prose_labels"] == 2                 # the handles GhostHandle and ghost_handle_two never count


def test_fewer_than_ten_tokens_is_not_measured_not_a_number(tmp_path: Path) -> None:
    a3 = a3_report(tmp_path, flow(NAMES[:9])).result.component("A3")
    assert a3.status == "not_measured" and a3.value is None and (a3.k, a3.n) == (9, 9) and a3.detail["reason_too_few"] is True


def test_no_diagram_at_all_is_not_applicable_and_an_unreadable_label_set_is_not_a_zero(tmp_path: Path) -> None:
    rep = a3_report(tmp_path, "")
    a3 = rep.result.component("A3")
    assert a3.status == "not_applicable" and a3.value is None
    only_unclassified = a3_report(tmp_path / "u", "gantt\n    title x\n").result.component("A3")
    assert only_unclassified.status == "not_measured" and only_unclassified.detail["unclassified"] == 1 and only_unclassified.n == 0


def test_a_token_written_in_many_labels_is_one_case(tmp_path: Path) -> None:
    a3 = a3_report(tmp_path, flow(NAMES + NAMES + ["ghost_one", "ghost_one"])).result.component("A3")
    assert (a3.k, a3.n) == (12, 13)


def test_external_names_are_excluded_and_counted_as_in_a2(tmp_path: Path) -> None:
    a3 = a3_report(tmp_path, flow(NAMES + ["GitHub API", "CloudFront CDN", "sqlalchemy"])).result.component("A3")
    assert (a3.k, a3.n) == (12, 12) and a3.detail["external_excluded"] >= 2 and a3.detail["external_occurrences"] >= 2


def test_dotted_names_and_paths_in_labels(tmp_path: Path) -> None:
    labs = NAMES[:9] + ["step_a.step_b", "flow.py", "pkg/missing.py", "ghost.fn_name"]
    a3 = a3_report(tmp_path, flow(labs)).result.component("A3")
    # step_a, step_b already counted; flow.py exists; pkg/missing.py does not; ghost and fn_name are looked up as words
    assert a3.n == 9 + 1 + 1 + 2 and a3.k == 9 + 1 and a3.status == "measured"


def test_a_name_found_only_outside_code_is_found_as_in_a2(tmp_path: Path) -> None:
    rep = a3_report(tmp_path, flow(NAMES[:9] + ["only_in_notes"]), source_extra={"NOTES.txt": "see only_in_notes for details\n"})
    a3 = rep.result.component("A3")
    assert (a3.k, a3.n) == (10, 10)


def test_edges_are_not_checked_so_swapped_or_invented_edges_score_the_same(tmp_path: Path) -> None:
    nodes = "".join(f"    {n}\n" for n in NAMES)
    one = a3_report(tmp_path / "one", "flowchart TD\n" + nodes + "    step_a --> step_b\n").result.component("A3")
    two = a3_report(tmp_path / "two", "flowchart TD\n" + nodes + "    step_b --> step_a\n    step_c -->|ghost_label| step_d\n").result.component("A3")
    assert (one.k, one.n, one.value) == (two.k, two.n, two.value) == (12, 12, wilson_lower(12, 12))


def test_a_fenced_block_is_graded_like_a_file_and_reports_the_documents_line(tmp_path: Path) -> None:
    md = "# T\n\n```mermaid\nflowchart TD\n" + "".join(f"    N{i}[{n}]\n" for i, n in enumerate(NAMES[:9] + ["ghost_one"])) + "```\n"
    rep = a3_report(tmp_path, "", docs_extra={"guide.md": md})
    assert (rep.result.component("A3").k, rep.result.component("A3").n) == (9, 10)
    assert [(f.path, f.line) for f in rep.findings if f.rule == "label-not-found"] == [("guide.md", 14)]


def test_a3_leaves_a2_exactly_as_it_was(tmp_path: Path) -> None:
    prose = {"d.md": "# T\n\nThe function `step_a` is defined in flow.py and `step_b` too (flow.py:1-2). See ghost_prose.\n"}
    without = a3_report(tmp_path / "a", "", docs_extra=prose).result.component("A2")
    with_diagram = a3_report(tmp_path / "b", flow(NAMES + ["ghost_label"]), docs_extra=prose).result.component("A2")
    assert (without.k, without.n, without.detail) == (with_diagram.k, with_diagram.n, with_diagram.detail)


def test_a_diagram_never_vouches_for_a_name_in_prose(tmp_path: Path) -> None:
    prose = {"d.md": "# T\n\nThe function `step_zzz` is mentioned in the text.\n"}
    rep = a3_report(tmp_path, flow(NAMES + ["step_zzz"]), docs_extra=prose)
    assert rep.result.component("A2").k == 0 and rep.result.component("A3").k == 12 and rep.result.component("A3").n == 13


# ── B3 through the scorer ────────────────────────────────────────────────────────────────────────────────────
ER = "erDiagram\n    A ||--o{ B : has\n"
DEPLOY = "@startuml\nnode \"n\" {\n}\n@enduml\n"
COMPONENT = "@startuml\n[a] --> [b]\n@enduml\n"
STATE = "stateDiagram-v2\n    [*] --> A\n"


def b3(tmp_path: Path, src: dict[str, str], diagrams: dict[str, str]) -> Component:
    docs = {"d.md": "# T\n"} | {f"diagrams/{n}": t for n, t in diagrams.items()}
    rep = score(str(write_tree(tmp_path / "docs", docs)), str(write_tree(tmp_path / "src", {"a.py": "x = 1\n"} | src)))
    return rep.result.component("B3")


def test_b3_is_not_applicable_when_the_source_has_no_signal(tmp_path: Path) -> None:
    c = b3(tmp_path, {}, {"x.mmd": ER})
    assert c.status == "not_applicable" and c.value is None and c.detail["diagrams"] == 1
    assert all(c.detail[f"required_{t}"] == 0 for t in ("component", "sequence", "er", "deployment", "class", "state"))


def test_b3_a_required_type_that_is_present_scores_one(tmp_path: Path) -> None:
    c = b3(tmp_path, {"schema.sql": "CREATE TABLE a (id int);\n"}, {"er.mmd": ER})
    assert (c.status, c.k, c.n, c.value) == ("measured", 1, 1, 1.0)
    assert (c.detail["required_er"], c.detail["present_er"], c.detail["sig_ddl_tables"]) == (1, 1, 1)


def test_b3_a_required_type_that_is_missing_scores_zero_and_other_types_do_not_help(tmp_path: Path) -> None:
    c = b3(tmp_path, {"schema.sql": "CREATE TABLE a (id int);\n"}, {"c.puml": COMPONENT, "f.mmd": "flowchart TD\n A --> B\n"})
    assert (c.status, c.k, c.n, c.value) == ("measured", 0, 1, 0.0)
    assert c.detail["present_component"] == 1 and c.detail["present_flowchart"] == 1 and c.detail["present_er"] == 0


def test_b3_is_the_exact_share_of_the_required_set(tmp_path: Path) -> None:
    src = {"Dockerfile": "FROM x\n", "e.py": "class JobStatus(Enum):\n    A = 1\n    B = 2\n    C = 3\n"}
    none = b3(tmp_path / "a", src, {})
    assert (none.k, none.n, none.value) == (0, 2, 0.0)                       # deployment and state, both missing
    half = b3(tmp_path / "b", src, {"d.puml": DEPLOY})
    assert (half.k, half.n, half.value) == (1, 2, 0.5)
    both = b3(tmp_path / "c", src, {"d.puml": DEPLOY, "s.mmd": STATE, "s2.mmd": STATE})
    assert (both.k, both.n, both.value) == (2, 2, 1.0)                       # a second diagram of a type adds nothing


def test_b3_a_flowchart_does_not_stand_in_for_a_component_diagram(tmp_path: Path) -> None:
    src = {"a/__init__.py": "", "b/__init__.py": ""}
    c = b3(tmp_path, src, {"f.mmd": "flowchart TD\n A --> B\n"})
    assert c.detail["required_component"] == 1 and (c.k, c.n) == (0, 1)


def test_b3_activity_and_use_case_diagrams_are_never_required_and_never_graded(tmp_path: Path) -> None:
    src = {"api.py": "".join(f'@app.get("/r{i}")\ndef r{i}(): ...\n' for i in range(3))}
    c = b3(tmp_path, src, {"u.puml": "@startuml\nusecase \"U\" as U\n@enduml\n", "a.puml": "@startuml\nstart\n:x;\n@enduml\n"})
    assert c.detail["required_sequence"] == 1 and (c.k, c.n) == (0, 1)
    assert c.detail["present_use_case"] == 1 and c.detail["present_activity"] == 1


def test_b3_detail_is_counts_only(tmp_path: Path) -> None:
    c = b3(tmp_path, {"Dockerfile": "FROM x\n"}, {"d.puml": DEPLOY})
    assert all(isinstance(v, int) for v in c.detail.values()) and all(k.islower() for k in c.detail)
    assert {k for k in c.detail if k.startswith("sig_")} == {f"sig_{n}" for n in Surface().signals()}


def test_b3_is_not_measured_when_a_diagram_could_not_be_read(tmp_path: Path) -> None:
    c = b3(tmp_path, {"Dockerfile": "FROM x\n"}, {"d.puml": DEPLOY, "big.mmd": "flowchart TD\n" + "% " * 150_000})
    assert c.status == "not_measured" and c.value is None and c.detail["diagram_unreadable"] is True


# ── hostile diagrams ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_diagram_over_the_size_limit_makes_a3_and_b3_not_measured_not_partial(tmp_path: Path) -> None:
    rep = a3_report(tmp_path, flow(NAMES), docs_extra={"diagrams/huge.mmd": "flowchart TD\n" + "    A --> B\n" * 30_000},
                    source_extra={"Dockerfile": "FROM x\n"})
    assert (rep.result.component("A3").status, rep.result.component("A3").detail["diagram_unreadable"]) == ("not_measured", True)
    assert rep.result.component("B3").status == "not_measured"
    assert rep.result.component("A3").detail["diagrams"] == 1 and rep.result.component("A3").detail["unreadable"] == 1


def test_a_diagram_with_too_many_lines_or_a_nul_is_unreadable(tmp_path: Path) -> None:
    ds = found(write_tree(tmp_path / "a", {"d.md": "# T\n", "x.mmd": "flowchart TD\n" + "\n" * 5001}))
    assert (ds.total, ds.unreadable) == (0, 1)
    ds2 = found(write_tree(tmp_path / "b", {"d.md": "# T\n", "x.puml": "@startuml\n[a] --> [b]\x00\n@enduml\n"}))
    assert (ds2.total, ds2.unreadable) == (0, 1)
    ds3 = found(write_tree(tmp_path / "c", {"d.md": "# T\n\n```mermaid\nflowchart TD\n  A --> B\x00\n```\n"}))
    assert (ds3.total, ds3.unreadable) == (0, 1)


def test_a_fenced_block_over_the_size_limit_is_unreadable_and_fast(tmp_path: Path) -> None:
    md = "# T\n\n```mermaid\nflowchart TD\n" + "  A --> B\n" * 30_000 + "```\n\nafter\n"
    t0 = time.monotonic()
    ds = found(write_tree(tmp_path / "docs", {"d.md": md}))
    assert time.monotonic() - t0 < 5 and (ds.total, ds.unreadable) == (0, 1)


def test_an_unreadable_file_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    root = write_tree(tmp_path / "docs", {"d.md": "# T\n"})
    (root / "x.mmd").symlink_to(root / "d.md")                         # a link is not a regular file of the listing
    assert found(root).total == 0


@pytest.mark.parametrize("text", [
    "flowchart TD\n" + "A" * 150_000 + " --> B\n",                                           # one very long line
    "flowchart TD\n" + "A[" * 60_000 + "\n",                                                 # unclosed shapes
    "flowchart TD\n" + ("A-" * 90_000) + ">B\n",
    "flowchart TD\n" + "-" * 190_000 + "\n",
    "flowchart TD\n" + "|" * 190_000 + "\n",
    "flowchart TD\n" + "A -- " * 30_000 + "\n",
    "flowchart TD\n" + ("A -->|" + "x" * 50 + "\n") * 3000,
    "sequenceDiagram\n" + "participant " * 15_000 + "\n",
    "sequenceDiagram\n" + "A->>B:" * 30_000 + "\n",
    "classDiagram\n" + "class A{\n" * 20_000,
    "classDiagram\n" + "A " + "<|--" * 40_000 + "\n",
    "stateDiagram-v2\n" + "state \"" * 30_000 + "\n",
    "erDiagram\n" + "A ||--o{ " * 20_000 + "\n",
    "erDiagram\n" + "A{" * 80_000 + "\n",
    "%%{" * 60_000 + "\nflowchart TD\n",
    "---\n" + "a: b\n" * 30_000,
])
def test_hostile_mermaid_finishes_fast(text: str) -> None:
    t0 = time.monotonic()
    d = mm(text[:190_000])
    assert time.monotonic() - t0 < 5
    assert d.kind in (None, "flowchart", "sequence", "class", "state", "er")


@pytest.mark.parametrize("text", [
    "@startuml\n" + "-" * 190_000 + "\n@enduml\n",
    "@startuml\n" + ("A " + "-" * 900 + "> B\n") * 200 + "@enduml\n",
    "@startuml\n" + ("[" * 900 + "\n") * 200 + "@enduml\n",
    "@startuml\n" + ("A --> " + "(" * 500 + "\n") * 300 + "@enduml\n",
    "@startuml\n" + ('node "' * 100 + "\n") * 300 + "@enduml\n",
    "@startuml\n" + "/'" * 90_000 + "\n@enduml\n",
    "@startuml\n" + "note left\n" * 15_000 + "@enduml\n",
    "@startuml\n" + ":" * 190_000 + "\n@enduml\n",
    "@startuml\n" + "if (" * 40_000 + "\n@enduml\n",
    "@startuml\n" + "skinparam x {\n" * 10_000 + "@enduml\n",
    "@startuml\n" + "\\n" * 90_000 + "\n@enduml\n",
])
def test_hostile_plantuml_finishes_fast(text: str) -> None:
    t0 = time.monotonic()
    d = pu(text[:190_000])
    assert time.monotonic() - t0 < 5
    assert d.kind in (None, "component", "deployment", "activity", "use_case")


def test_hostile_markdown_with_many_comment_openers_and_fences_finishes_fast(tmp_path: Path) -> None:
    for name, text in {"a.md": "<!--" * 400_000, "b.md": "```mermaid\n" * 150_000, "c.md": "~~~\n```mermaid\n" * 100_000,
                       "d.md": "```" * 600_000, "e.md": "<!-- x -->```mermaid\nflowchart TD\n A-->B\n```\n" * 20_000}.items():
        t0 = time.monotonic()
        ds = found(write_tree(tmp_path / name, {name: text[:1_900_000]}))
        assert time.monotonic() - t0 < 10, name
        assert ds.total >= 0


def test_a_long_line_is_cut_before_parsing_and_counted(tmp_path: Path) -> None:
    d = mm("flowchart TD\n    A[short_name] --> B\n" + "    C[" + "x" * 5000 + "]\n")
    assert d.long_lines == 1 and "short_name" in labels(d)


def test_a_diagram_in_a_huge_document_set_costs_time_in_proportion(tmp_path: Path) -> None:
    files = {f"d{i}.md": "# T\n\n```mermaid\nflowchart TD\n  A --> B\n```\n" for i in range(300)}
    t0 = time.monotonic()
    ds = found(write_tree(tmp_path / "docs", files))
    assert ds.total == 300 and time.monotonic() - t0 < 5


def test_the_budget_stops_the_diagram_search(tmp_path: Path) -> None:
    from docugen.quality.fs import BudgetExceeded

    docset = load_docs(str(write_tree(tmp_path / "docs", {"d.md": "# T\n", "x.mmd": "flowchart TD\n A --> B\n"})), Budget())
    clock = iter([0.0] + [99.0] * 50)
    with pytest.raises(BudgetExceeded):
        D.find_diagrams(docset, Budget(1.0, clock=lambda: next(clock)))


def test_a_run_out_of_time_in_the_diagram_search_leaves_a3_and_b3_not_measured(tmp_path: Path) -> None:
    from tests.quality.test_score import FakeClock

    docs = write_tree(tmp_path / "docs", {"d.md": "# T\n", "x.mmd": flow(NAMES)})
    src = write_tree(tmp_path / "src", {"a.py": "x = 1\n", "Dockerfile": "FROM x\n"})
    seen = set()
    for alive in range(1, 40):
        rep = score(str(docs), str(src), budget=Budget(40.0, FakeClock(alive)))
        for cid in ("A3", "B3"):
            c = rep.result.component(cid)
            assert c.value is None or c.status == "measured"
            seen.add((cid, c.status))
    assert ("A3", "not_measured") in seen and ("A3", "measured") in seen and ("B3", "not_measured") in seen
