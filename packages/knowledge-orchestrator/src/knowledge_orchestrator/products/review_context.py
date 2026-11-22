"""Source observations are reproducible measurements, not model commentary."""

from entity_extract.source_review import consistency_observations, source_units

ISSUE_POLICY = "source-observations-v1"


def review_document(reviewed, original, original_sha256, parsed, *, issue_policy=None):
    document = {**reviewed.document, "original_sha256": original_sha256}
    if issue_policy is not None and issue_policy != ISSUE_POLICY:
        raise ValueError("Unsupported automatic source issue policy")
    if issue_policy == ISSUE_POLICY:
        units = source_units(original.document)
        # Model comments remain in provider records. They cannot certify their
        # own arithmetic, citations, compatibility or interpretation of defaults.
        document["source_issues"] = [
            {
                "page": units[issue.unit_ids[0]]["page"],
                "description": issue.description
                + " [source units: "
                + ", ".join(issue.unit_ids)
                + "]",
            }
            for issue in consistency_observations(original.document, units)
        ]
    else:
        document["source_issues"] = list(document["source_issues"])
    for finding in parsed["document"]["quality"]["findings"]:
        document["source_issues"].append(
            {
                "page": finding["page_number"] or 1,
                "description": finding["code"] + ": " + finding["message"],
            }
        )
    return document
