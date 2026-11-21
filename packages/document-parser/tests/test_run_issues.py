from document_parser import ParserClient, ParserRegistry
from document_parser.contracts import ParserCapabilities, QualityFinding
from document_parser.errors import ParserError
from document_parser.native import NativeTextParser


class RejectedText:
    capabilities = ParserCapabilities(
        engine_id="rejected", version="1", formats=["text/plain"], qualification="passed"
    )

    def parse(self, *args):
        raise ParserError("private source details")


class WarningText(NativeTextParser):
    def parse(self, payload, source, options):
        document = super().parse(payload, source, options)
        return document.model_copy(
            update={
                "quality": document.quality.model_copy(
                    update={
                        "findings": [
                            QualityFinding(
                                code="reading_order_uncertain",
                                severity="warning",
                                message="private details",
                            )
                        ]
                    }
                )
            }
        )


def test_fallback_retains_issue_and_actual_recovery_without_logging_messages():
    registry = ParserRegistry(builtins=False)
    registry.register(RejectedText())
    registry.register(WarningText())
    result = ParserClient(
        {"engine_priority": ["rejected", "native_text"]}, registry=registry
    ).parse(b"Visible source.", media_type="text/plain")
    issues = result.provenance.run_issues
    failed = [issue for issue in issues if issue.code == "parser_error"]
    assert [issue.state for issue in failed] == ["open", "recovered"]
    assert failed[1].supersedes_id == failed[0].id
    assert any(
        issue.code == "reading_order_uncertain" and issue.state == "open" for issue in issues
    )
    assert len(result.provenance.external_service_calls) == 2
    assert "private" not in result.provenance.model_dump_json()
