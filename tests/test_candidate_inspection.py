import json

import pytest
from test_disclosure import runtime_fixture

from knowledge_docs.errors import SecurityPolicyError
from knowledge_docs.intelligence.openrouter import Completion
from knowledge_docs.runtime.security import Principal


def test_entity_only_extraction_remains_inspectable_and_source_authorized(tmp_path):
    runtime, model, actor, job = runtime_fixture(tmp_path)

    async def complete(system, user, schema, *, context):
        block = json.loads(user)["blocks"][0]
        return Completion(
            model="fake",
            content={
                "entities": [
                    {
                        "mention_id": "a",
                        "label": "Acme",
                        "class_uri": "https://ex/Company",
                        "block_id": block["block_id"],
                        "start": 10,
                        "end": 14,
                        "quote": "Acme",
                    }
                ],
                "assertions": [],
            },
        )

    model.complete_json = complete
    runtime.run_pending()
    candidate = runtime.candidate_details(job["document_id"], actor)
    assert not candidate.assertions and candidate.mentions[0].quote == "Acme"
    assert candidate.mentions[0].class_uri == "https://ex/Company"
    viewer = Principal(tenant_id=actor.tenant_id, actor_id=actor.actor_id, roles=["viewer"])
    with pytest.raises(SecurityPolicyError):
        runtime.candidate_details(job["document_id"], viewer)
    runtime.authorization.set_acl(job["document_id"], tenant=actor.tenant_id, readers=[])
    with pytest.raises(SecurityPolicyError):
        runtime.candidate_details(job["document_id"], actor)
