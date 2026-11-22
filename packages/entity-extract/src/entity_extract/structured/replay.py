"""Re-execute the structured strategy from captured normalized responses only."""

import json
from collections import defaultdict, deque
from typing import Any

from ..client import ExtractionClient
from ..config import ExtractionConfig
from ..errors import ValidationFailure
from ..identity import digest
from ..providers import Completion


def replay_structured(result, orchestration):
    pending: dict[str, deque[Any]] = defaultdict(deque)
    payloads = orchestration["payloads"]
    responses = {
        c["provider_attempt_id"]: payloads[c["artifact"]["id"]]
        for c in orchestration["captures"]
        if c["kind"] == "response.normalized" and c.get("artifact")
    }
    for capture in orchestration["captures"]:
        if capture["kind"] != "request.normalized" or not capture.get("artifact"):
            continue
        request = payloads[capture["artifact"]["id"]]
        if not isinstance(request, dict) or "system" not in request:
            continue
        if not json.loads(request["user"]).get("stage", "").startswith("structured_"):
            continue
        key = digest([request["system"], request["user"], request["schema"]])
        pending[key].append(responses.get(capture["provider_attempt_id"]))

    class RecordedRetry(RuntimeError):
        retryable = True

    class Replay:
        capabilities = {"provider": "recorded", "model": result.model, "remote": False}

        async def complete_json(self, system, user, schema, **kwargs):
            key = digest([system, user, schema])
            if not pending[key]:
                raise ValidationFailure("Structured replay requested unrecorded evidence")
            response = pending[key].popleft()
            if response is None:
                if not pending[key]:
                    raise ValidationFailure("Structured recorded provider response is missing")
                raise RecordedRetry("Recorded failed provider attempt")
            return Completion(response["content"], response["model"], response.get("usage", {}))

    config = {k: v for k, v in result.resolved_config.items() if k in ExtractionConfig.model_fields}
    ontology_options = {}
    snapshots = [
        payloads[c["artifact"]["id"]]
        for c in orchestration["captures"]
        if c["kind"] == "extraction_ontology" and c.get("artifact")
    ]
    if snapshots:
        from ..ontology.models import OntologyBundle

        if any(value != snapshots[0] for value in snapshots):
            raise ValueError("Structured replay ontology captures disagree")
        ontology_options = {
            "ontology": OntologyBundle.model_validate(snapshots[0]["ontology"]),
            "class_uris": snapshots[0]["class_uris"],
        }
    replayed = ExtractionClient(config, provider=Replay()).extract(
        result.document, context=result.provenance.context, **ontology_options
    )
    if any(pending.values()):
        raise ValueError("Structured replay did not consume every provider response")
    for field in (
        "entities",
        "mentions",
        "assertions",
        "evidence",
        "assessments",
        "semantic_report",
    ):
        if getattr(replayed, field) != getattr(result, field):
            raise ValueError(
                "Structured output does not reproduce from recorded responses: " + field
            )
    return replayed
