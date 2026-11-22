"""Versioned, portable semantic dispositions and table accounting."""

from typing import Literal

from pydantic import Field, JsonValue

from ..contracts import Contract


class SemanticDecision(Contract):
    claim_id: str
    status: Literal["supported", "needs_review"]
    method: Literal["native_table", "model_assessed", "source_rule"]
    reason: str
    repair_rounds: int = Field(default=0, ge=0, le=2)
    candidate_history: tuple[dict[str, JsonValue], ...] = ()


class TableCellAccounting(Contract):
    table_id: str
    row: int = Field(ge=1)
    column: int = Field(ge=0)
    value: str
    status: Literal["supported", "needs_review"]
    claim_id: str | None = None
    reason: str = ""


class RejectedCandidate(Contract):
    candidate_id: str
    reason: str
    original: dict[str, JsonValue] = Field(default_factory=dict)
    candidate_history: tuple[dict[str, JsonValue], ...] = ()


class SemanticReport(Contract):
    revision: Literal["structured-v1"] = "structured-v1"
    status: Literal["passed", "needs_review", "passed_with_source_conflicts"]
    decisions: tuple[SemanticDecision, ...] = ()
    table_cells: tuple[TableCellAccounting, ...] = ()
    rejected: tuple[RejectedCandidate, ...] = ()
    source_issues: tuple[dict[str, JsonValue], ...] = ()
    coverage: tuple[dict[str, JsonValue], ...] = ()


def report_status(assertions, cells=(), rejected=(), coverage=(), state="complete"):
    failed = any(
        (c.get("state") if isinstance(c, dict) else c.state) not in {"complete", "accepted"}
        for c in coverage
    )
    if (
        state != "complete"
        or not assertions
        or failed
        or rejected
        or any(a.qualifiers.semantic_status != "supported" for a in assertions)
        or any(c.status != "supported" for c in cells)
    ):
        return "needs_review"
    return "passed"
