"""Command line for the documentation-quality scorer.

    python -I -m docugen.quality score --docs DIR --source DIR [--json] [--weights FILE] [--docs-mount PATH]

Exit status: 0 whenever the scorer ran (a low or missing score is a result, not a failure), 2 on a usage or I/O
error. The output carries only rule ids, counts, paths and line numbers: never the text of a statement or of a
source line, so it is safe to keep on a session row.
"""

from __future__ import annotations

import argparse
import json
import sys

from .fs import ScoreInputError
from .model import load_weights
from .score import MAX_FINDINGS, Report, score


def report_to_dict(rep: Report) -> dict[str, object]:
    out = rep.result.to_dict()
    out["stats"] = dict(rep.stats)
    out["findings_by_rule"] = rep.findings_by_rule()
    out["findings"] = [{"rule": f.rule, "path": f.path, "line": f.line} for f in rep.findings[:MAX_FINDINGS]]
    out["findings_truncated"] = max(0, len(rep.findings) - MAX_FINDINGS)
    return out


def format_text(rep: Report) -> str:
    r = rep.result
    score_txt = "none (not measured)" if r.score is None else f"{r.score:.4f}"
    lines = [f"{r.version}  score: {score_txt}  evidence: {r.evidence:.2f}  caps: {','.join(r.caps_applied) or '-'}"]
    for c in r.components:
        val = "-" if c.value is None else f"{c.value:.4f}"
        lines.append(f"  {c.id:<4} {c.status:<14} k={c.k} n={c.n} value={val} weight={r.weights.get(c.id)}")
        if c.detail:
            lines.append("       " + " ".join(f"{k}={v if not isinstance(v, float) else round(v, 4)}"
                                               for k, v in sorted(c.detail.items())))
    by_rule = rep.findings_by_rule()
    lines.append("findings: " + (", ".join(f"{k}={v}" for k, v in by_rule.items()) if by_rule else "none"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m docugen.quality", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("score", help="score documents against their source")
    sp.add_argument("--docs", required=True, help="directory with the delivered Markdown documents")
    sp.add_argument("--source", required=True, help="the source tree they describe")
    sp.add_argument("--json", action="store_true", help="print one JSON object")
    sp.add_argument("--weights", help="a JSON file that replaces the weights table")
    sp.add_argument("--docs-mount", help="where the documents directory sits in the repository (default: its place "
                                         "inside --source if it is inside, else 'docs')")
    args = ap.parse_args(argv)
    try:
        weights = load_weights(args.weights) if args.weights else None
        rep = score(args.docs, args.source, weights=weights, weights_custom=weights is not None,
                    docs_mount=args.docs_mount)
    except (OSError, ValueError, ScoreInputError) as exc:
        # the message is the exception CLASS only: a path or a line of customer text must not be echoed
        print(f"docugen.quality: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report_to_dict(rep), indent=1, sort_keys=True) if args.json else format_text(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
