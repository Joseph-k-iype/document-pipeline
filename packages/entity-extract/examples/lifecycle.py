"""Independent review, approval/revocation and protected feedback snapshots."""

from entity_extract.identity import digest
from entity_extract.lifecycle import LifecycleClient
from entity_extract.metadata import Approval, LineageReference, ReviewItem, UserFeedback
from entity_extract.storage import MemoryMetadataStore

store = MemoryMetadataStore(tenant_id="example")
# Demonstration authority only. Production must validate actor, policy and exact targets.
host = LifecycleClient(store, authorize=lambda action, record: True)
target, target_digest = "candidate:example", digest({"exact": "candidate payload"})
review = host.record(
    ReviewItem(target_ref=target, target_digest=target_digest, tenant_id="example")
)
approved = host.record(
    Approval(
        target_ref=target,
        target_digest=target_digest,
        decision="approved",
        authority_ref="host-policy",
        policy_revision="1",
        approving_actor_ref="reviewer:1",
        method="human",
        tenant_id="example",
    )
)
a = approved.records[0]
revoked = host.record(
    a.model_copy(
        update={
            "id": a.id + ":revoked",
            "revision": 2,
            "previous_id": a.id,
            "supersedes_ref": a.id,
            "decision": "revoked",
            "run_id": None,
            "operation_id": None,
        }
    )
)
feedback = host.record(
    UserFeedback(
        targets=(
            LineageReference(
                scope="host",
                namespace="example",
                kind="candidate",
                identity=target,
                version=target_digest,
            ),
        ),
        actor_ref="reviewer:1",
        signal="flag",
        flag_code="evidence",
        comment_ref=LineageReference(
            scope="host",
            namespace="example",
            kind="artifact",
            identity="protected-artifact:comment",
        ),
        tenant_id="example",
    )
)
assert len(store.history(a.logical_id)) == 2
assert (
    len(
        {
            review.provenance.context.run_id,
            approved.provenance.context.run_id,
            revoked.provenance.context.run_id,
            feedback.provenance.context.run_id,
        }
    )
    == 4
)
