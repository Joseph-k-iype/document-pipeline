"""Shared independent evaluator fixtures."""


def fixture_case(**updates):
    from knowledge_eval import EvaluationCase, KnowledgeSnapshot

    return EvaluationCase(
        id="case-1",
        snapshot=KnowledgeSnapshot(
            id="snapshot-1",
            revision="1",
            producer={"name": "external", "revision": "1"},
            sources=({"id": "s", "version": "1", "text": "Zoë paid €5."},),
            entities=({"id": "zoe", "label": "Zoë"},),
            claims=(
                {
                    "id": "c",
                    "subject_id": "zoe",
                    "predicate": "paid",
                    "literal": "€5",
                    "evidence_ids": ("e",),
                },
            ),
            evidence=(
                {"id": "e", "source_id": "s", "start": 0, "end": 12, "quote": "Zoë paid €5."},
            ),
        ),
        **updates,
    )
