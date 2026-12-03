"""DocuGen's documentation-quality scorer (DQ), offline, standard library only.

    python -I -m docugen.quality score --docs DIR --source DIR [--json] [--weights FILE]

It checks how well delivered documents are grounded in the source they describe (citations that exist and support
their statements, identifiers that exist, diagram labels that name things the source has, the diagram types the source
calls for, links that resolve, statements that cite). It is provisional
(``VERSION``), uses no model, shows nothing to a customer, and nothing here is wired into delivery.
"""

from .model import VERSION, Component, Result, aggregate, wilson_lower
from .score import Report, score

__all__ = ["VERSION", "Component", "Report", "Result", "aggregate", "score", "wilson_lower"]
