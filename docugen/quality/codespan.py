"""The scorer's own Markdown code-span rule, bounded.

``docugen.verify.md_policy._CODE_SPAN`` is ``(`+)(?:(?!\\1).)+?\\1``. On a line that is one long run of backticks it
costs time cubic in the run (the opener can be any length up to the run, and each length is compared with the
backreference): 1,000 backticks take about 6 s on that pattern alone, 1,500 about 53 s in the whole scorer, and a regular
expression cannot be interrupted by the scorer's time budget. This module keeps the same rule with one bound: **an opening
run is at most ``MAX_FENCE`` backticks long.** For every text whose backtick runs are all ``MAX_FENCE`` long or shorter the
two patterns find exactly the same spans (a test holds that on random strings and on the fixture documents). A span opened
by a longer run is not recognised as a span here; the validator's own rule is not changed by this.
"""

from __future__ import annotations

import re

MAX_FENCE = 8

CODE_SPAN = re.compile(r"(`{1,%d})(?:(?!\1).)+?\1" % MAX_FENCE)
