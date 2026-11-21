"""Elasticsearch ontology projection pinned to a concrete projection revision.

The injected client owns credentials and transport. No Elasticsearch imports or
implicit connections occur in this module. Projection generation/sealing is the
caller's responsibility; search always checks pinned version and exact scope.
"""

import re

from ..errors import InputValidationError, ValidationFailure
from ..ontology.models import OntologyBundle
from ..ontology.retrieval import TermCandidates, term_scope_classes, term_search_text


class ElasticOntologyTermIndex:
    def __init__(self, client, index: str, *, revision: str, tenant_id: str | None = None):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,200}", index) or not revision:
            raise ValidationFailure("Ontology projection requires concrete index and revision")
        self.client, self.index, self.revision = client, index, revision
        self.tenant_id = tenant_id

    @staticmethod
    def mapping():
        return {
            "dynamic": "strict",
            "properties": {
                "ontology_version_id": {"type": "keyword"},
                "tenant_id": {"type": "keyword"},
                "projection_revision": {"type": "keyword"},
                "uri": {"type": "keyword"},
                "scope_classes": {"type": "keyword"},
                "kind": {"type": "keyword"},
                "label": {
                    "type": "text",
                    "fields": {
                        "english": {"type": "text", "analyzer": "english"},
                    },
                },
                "search_text": {
                    "type": "text",
                    "fields": {"english": {"type": "text", "analyzer": "english"}},
                },
            },
        }

    def projection_records(self, bundle: OntologyBundle):
        for term in sorted(bundle.terms, key=lambda term: term.uri):
            yield {
                **({"tenant_id": self.tenant_id} if self.tenant_id is not None else {}),
                "ontology_version_id": bundle.version_id,
                "projection_revision": self.revision,
                "uri": term.uri,
                "scope_classes": term_scope_classes(term),
                "kind": term.kind,
                "label": " ".join([term.label, *term.labels]),
                "search_text": term_search_text(term),
            }

    def search(self, *, ontology_version_id, scope, query, limit):
        if not 1 <= limit <= 2000:
            raise ValidationFailure("Ontology retrieval limit must be between 1 and 2000")
        filters = [
            {"term": {"ontology_version_id": ontology_version_id}},
            {"term": {"projection_revision": self.revision}},
        ]
        if self.tenant_id is not None:
            filters.append({"term": {"tenant_id": self.tenant_id}})
        if scope.class_uris is not None:
            filters.append({"terms": {"scope_classes": list(scope.class_uris)}})
        result = self.client.search(
            index=self.index,
            size=limit,
            track_total_hits=True,
            query={
                "bool": {
                    "filter": filters,
                    "must": [
                        {
                            "multi_match": {
                                "query": query,
                                "fields": [
                                    "label^6",
                                    "label.english^6",
                                    "search_text",
                                    "search_text.english",
                                ],
                            }
                        }
                    ],
                }
            },
            sort=[{"_score": "desc"}, {"uri": "asc"}],
            source=["uri", "ontology_version_id"],
        )
        hits = result["hits"]["hits"]
        if any(hit["_source"].get("ontology_version_id") != ontology_version_id for hit in hits):
            raise InputValidationError(
                "Ontology projection returned a stale version", stage="ontology"
            )
        total = result["hits"].get("total", {})
        value = total.get("value") if isinstance(total, dict) else total
        exact = isinstance(total, int) or total.get("relation") == "eq"
        return TermCandidates(
            ontology_version_id=ontology_version_id,
            iris=[hit["_source"]["uri"] for hit in hits],
            total=value if exact else None,
            complete=bool(exact and value is not None and value <= len(hits)),
        )
