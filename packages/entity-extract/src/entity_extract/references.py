"""Explicit metadata reference extraction; never treat arbitrary strings as lineage."""

from chunk_embed.provenance import LineageReference

from .metadata import metadata_references

# Only declared identity/reference fields participate. Labels, comments, physical
# store keys, vocabulary IRIs and free-form annotations never become graph links.
SINGLES = frozenset(
    "parent_id previous_id supersedes_id run_id operation_id attempt_id target_ref node_id "
    "edge_id subject_id object_id assertion_ref source_version_id document_generation_id "
    "fingerprint_id record_version_id document_id chunk_id profile_id ontology_version_id "
    "plan_ref change_ref receipt_ref resolution_ref supersedes_ref dataset_ref judge_ref "
    "usage_ref comment_ref correction_ref source_id logical_record_id source_object_id "
    "staged_object_id snapshot_ref checkpoint_ref item_id request_id receipt_id "
    "attempt_ref metric_id block_id".split()
)
MULTIPLES = frozenset(
    "input_ids output_ids context_ids source_ids source_record_ids evidence_refs assessment_refs "
    "issue_refs decision_refs affected_refs affected_ids receipt_refs approval_refs policy_refs "
    "provenance_refs permitted_use_refs resource_refs block_ids parent_item_ids attempt_ids "
    "source_object_ids path_refs".split()
)


def references(record):
    result = set()
    for name in SINGLES | MULTIPLES:
        value = getattr(record, name, None)
        values = value if name in MULTIPLES and value else (value,)
        for item in values:
            if isinstance(item, LineageReference):
                result.add(item.node_id)
            elif isinstance(item, str) and item:
                result.add(item)
    for field in ("stage_outcomes", "results", "spans"):
        for nested in getattr(record, field, ()):
            result.update(references(nested))
    result.update(ref.node_id for ref in metadata_references(record))
    return result


def links(bundle):
    """Directed links with immutable snapshots as the source of field references."""
    result = {(edge.parent_id, edge.child_id) for edge in bundle.edges}
    for record in bundle.records:
        logical = getattr(record, "logical_id", None) or record.id
        if logical != record.id:
            result.add((logical, record.id))
        result.update((record.id, ref) for ref in references(record) if ref != record.id)
    return result
