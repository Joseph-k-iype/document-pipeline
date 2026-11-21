from dataclasses import dataclass

import pytest
from reportlab.pdfgen.canvas import Canvas

from knowledge_docs import DocumentClient, ParseOptions
from knowledge_docs.contracts import ParseQualityReport, ParserCapabilities, QualityFinding
from knowledge_docs.errors import EvidenceIntegrityError
from knowledge_docs.parsing import ParserRegistry, PyPdfParser, generation


@dataclass
class Engine:
    name: str
    partial: bool = False
    calls: int = 0

    @property
    def capabilities(self):
        return ParserCapabilities(
            engine_id=self.name,
            version="fixture",
            formats=["application/pdf"],
            bounding_boxes=True,
            tables=True,
            ocr=True,
        )

    def parse(self, payload, source, options):
        self.calls += 1
        doc = PyPdfParser().parse(payload, source, options)
        return doc.model_copy(
            update={
                "parser_id": self.name,
                "parser_version": "fixture",
                "generation_id": generation(source, options, self.name, "fixture"),
                "evidence": [e.model_copy(update={"engine": self.name}) for e in doc.evidence],
                "quality": ParseQualityReport(
                    status="partial" if self.partial else "complete",
                    findings=[
                        QualityFinding(code="uncovered_page", severity="error", message="fixture")
                    ]
                    if self.partial
                    else [],
                ),
            }
        )


def pdf(tmp_path):
    path = tmp_path / "routing.pdf"
    c = Canvas(str(path))
    c.drawString(50, 700, "Measured routing fixture.")
    c.save()
    return path


def test_auto_escalates_partial_output_and_records_both_attempts(tmp_path):
    registry = ParserRegistry()
    first = Engine("docling", partial=True)
    second = Engine("mineru")
    registry.register(first)
    registry.register(second)
    registry.priority = ["docling", "mineru"]
    result = DocumentClient(registry=registry).parse(
        pdf(tmp_path), options=ParseOptions(max_fallback_attempts=1)
    )
    assert result.parser_id == "mineru"
    assert first.calls == second.calls == 1
    assert [r["effective"] for r in result.routing] == ["docling", "mineru"]
    assert result.routing[0]["state"] == "partial"
    assert result.routing[-1]["selected"] is True
    assert result.routing[-1]["requested"] == "auto"


def test_explicit_engine_does_not_silently_switch(tmp_path):
    registry = ParserRegistry()
    first = Engine("docling", partial=True)
    second = Engine("mineru")
    registry.register(first)
    registry.register(second)
    registry.priority = ["docling", "mineru"]
    with pytest.raises(EvidenceIntegrityError):
        DocumentClient(registry=registry).parse(
            pdf(tmp_path), options=ParseOptions(strategy="docling", allow_partial=False)
        )
    assert first.calls == 1 and second.calls == 0


def test_strict_profile_checks_actual_evidence_not_capability_advertisement(tmp_path):
    registry = ParserRegistry()
    registry.register(Engine("mineru"))
    with pytest.raises(EvidenceIntegrityError):
        DocumentClient(registry=registry).parse(
            pdf(tmp_path), options=ParseOptions(strategy="mineru", require_regions=True)
        )
