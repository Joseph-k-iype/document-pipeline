import asyncio

import pytest
from knowledge_eval import EvaluationDenied, EvaluationSuite, KnowledgeEvaluator
from knowledge_eval_test_support import fixture_case


class LocalJudge:
    identity = {"provider": "fixture", "model": "reviewer", "remote": False}

    async def judge(self, request, *, context):
        from knowledge_eval.judges import JudgeResponse

        assert request["evidence"][0]["text"] == "Zoë paid €5."
        return JudgeResponse(
            content={"verdict": "supported", "explanation": "Payment is explicit."},
            request_id="observed-1",
            usage={"input_tokens": 11},
        )


def test_judge_records_exact_context_calls_usage_and_artifacts():
    from knowledge_eval.judges import source_support

    report = KnowledgeEvaluator(EvaluationSuite(metrics=(source_support(LocalJudge()),))).evaluate(
        [fixture_case()]
    )
    assert report.aggregates[0].value == 1
    call = next(r for r in report.provenance.records if r.record_type == "judge_call")
    assert call.model_revision is None and call.revision_status == "unavailable"
    assert call.request_id == "observed-1"
    assert call.usage == {"input_tokens": 11}
    assert call.context_refs
    request = report.artifacts[call.request_artifact_ref]
    assert request["evidence"][0]["start"] == 0
    assert request["evidence"][0]["end"] == 12
    assert report.usage == {"input_tokens": 11}
    traversed = report.provenance.lineage(report.aggregates[0].id)
    assert {r.record_type for r in traversed.records} >= {"judge_call", "evidence", "source"}


def test_remote_judge_is_denied_without_opt_in_and_host_authority():
    from knowledge_eval.judges import source_support

    class Remote(LocalJudge):
        identity = {"provider": "remote", "model": "judge", "remote": True}

        async def judge(self, request, *, context):
            raise AssertionError("No call without opt-in")

    with pytest.raises(EvaluationDenied) as caught:
        KnowledgeEvaluator(EvaluationSuite(metrics=(source_support(Remote()),))).evaluate(
            [fixture_case()]
        )
    assert not any(r.record_type == "judge_call" for r in caught.value.report.provenance.records)


def test_insufficient_judge_support_is_distinct_from_contradiction():
    from knowledge_eval.judges import JudgeResponse, source_support

    class Insufficient(LocalJudge):
        async def judge(self, request, *, context):
            return JudgeResponse(content={"verdict": "insufficient"})

    report = KnowledgeEvaluator(
        EvaluationSuite(metrics=(source_support(Insufficient()),))
    ).evaluate([fixture_case()])
    assert report.observations[0].observation.verdict == "insufficient"
    assert report.aggregates[0].value is None
    assert report.aggregates[0].unassessed == 1


def test_judge_context_budget_does_not_silently_drop_cited_evidence():
    from knowledge_eval.judges import JudgePolicy, source_support

    report = KnowledgeEvaluator(
        EvaluationSuite(
            metrics=(source_support(LocalJudge(), policy=JudgePolicy(max_context_chars=3)),)
        )
    ).evaluate([fixture_case()])
    assert report.observations[0].observation.reason_code == "context_budget_exceeded"
    assert not any(r.record_type == "judge_call" for r in report.provenance.records)


def test_retry_retains_failed_attempt_and_actual_request_measurements():
    from knowledge_eval.judges import JudgeTransportError, source_support

    class Retry(LocalJudge):
        def __init__(self):
            self.calls = 0

        async def judge(self, request, *, context):
            self.calls += 1
            if self.calls == 1:
                raise JudgeTransportError("private provider diagnostics", retryable=True)
            return await super().judge(request, context=context)

    report = KnowledgeEvaluator(
        EvaluationSuite(metrics=(source_support(Retry()),), judge_retries=1)
    ).evaluate([fixture_case()])
    calls = [r for r in report.provenance.records if r.record_type == "judge_call"]
    assert [c.outcome for c in calls] == ["failed", "success"]
    assert calls[1].previous_attempt_ref == calls[0].id
    assert calls[1].context.attempt_id != calls[0].context.attempt_id
    assert "private provider diagnostics" not in report.model_dump_json()


@pytest.mark.asyncio
async def test_timeout_retains_judge_attempt():
    from knowledge_eval.judges import source_support

    class Slow(LocalJudge):
        async def judge(self, request, *, context):
            await asyncio.sleep(10)

    report = await KnowledgeEvaluator(
        EvaluationSuite(metrics=(source_support(Slow()),), judge_timeout_seconds=0.01)
    ).aevaluate([fixture_case()])
    call = next(r for r in report.provenance.records if r.record_type == "judge_call")
    assert call.outcome == "failed" and call.reason_code == "judge_timeout"


def test_http_adapter_records_observed_provider_request_with_no_import_side_effects():
    import httpx
    from knowledge_eval.judges import HTTPJudgeProvider, JudgePolicy, source_support

    def respond(request):
        assert request.headers["Authorization"] == "Bearer test-only"
        return httpx.Response(
            200,
            json={
                "id": "request-1",
                "model": "actual-model",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"verdict":"supported"}'}}
                ],
                "usage": {"prompt_tokens": 13},
            },
        )

    provider = HTTPJudgeProvider(
        model="configured-model",
        base_url="http://127.0.0.1:1/v1",
        api_key="test-only",
        transport=httpx.MockTransport(respond),
    )
    metric = source_support(provider, policy=JudgePolicy(allow_remote=True))
    report = KnowledgeEvaluator(
        EvaluationSuite(metrics=(metric,)), authorize=lambda *a: True
    ).evaluate([fixture_case()])
    assert report.aggregates[0].value == 1
    assert "test-only" not in report.model_dump_json()
    call = next(r for r in report.provenance.records if r.record_type == "judge_call")
    assert call.model == "actual-model" and call.request_id == "request-1"
