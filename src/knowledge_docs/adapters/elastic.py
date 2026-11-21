"""Elasticsearch projections: explicit mappings, BM25, kNN, facets and RRF.

The caller supplies a trusted authorization filter; it is required on every
branch. Release indices are concrete identities and can be write-blocked.
"""

import math
import re
from typing import Any

from elasticsearch import Elasticsearch

from ..errors import AdapterError, ValidationFailure

_GRAPH_PROPERTIES = {
    **{
        key: {"type": "keyword"}
        for key in ("graph_name", "release_id", "corpus_id", "assertion_ids", "entity_ids")
    },
    "graph_revision": {"type": "long"},
}


class ElasticSearch:
    def __init__(self, url: str, index: str, *, dimensions: int | None = None, api_key=None):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,200}", index):
            raise ValidationFailure("Invalid concrete index identity")
        if dimensions is not None and not 1 <= dimensions <= 4096:
            raise ValidationFailure("Invalid vector dimensions")
        self.url, self.index, self.dimensions = url, index, dimensions
        self.client = Elasticsearch(url, api_key=api_key, request_timeout=30, max_retries=2)

    def exists(self):
        return bool(self.client.indices.exists(index=self.index))

    def refresh(self):
        self.client.indices.refresh(index=self.index)

    def initialize(self):
        properties: dict[str, Any] = {
            k: {"type": "keyword"}
            for k in (
                "chunk_id",
                "document_id",
                "tenant_id",
                "acl_terms",
                "evidence_refs",
                "ontology_version",
                "section_path",
                "kind",
            )
        }
        properties.update(text={"type": "text"}, context_prefix={"type": "text"})
        properties.update(_GRAPH_PROPERTIES)
        if self.dimensions:
            properties["vector"] = {
                "type": "dense_vector",
                "dims": self.dimensions,
                "index": True,
                "similarity": "cosine",
                "index_options": {"type": "hnsw"},
            }
        if not self.client.indices.exists(index=self.index):
            self.client.indices.create(
                index=self.index,
                mappings={"dynamic": "strict", "properties": properties},
                settings={
                    "number_of_shards": 1,
                    "number_of_replicas": 0,
                    # Rehydrated cosine vectors can differ even at float32 precision.
                    # Immutable release proofs require the original input source.
                    "index.mapping.exclude_source_vectors": False,
                },
            )
        else:
            mapping = self.client.indices.get_mapping(index=self.index)[self.index]["mappings"][
                "properties"
            ]
            if mapping.get("vector", {}).get("dims") != self.dimensions:
                raise ValidationFailure("Index vector dimensions do not match configured model")
            if self.dimensions:
                settings = self.client.indices.get_settings(
                    index=self.index,
                    name="index.mapping.exclude_source_vectors",
                    flat_settings=True,
                    include_defaults=True,
                )[self.index]
                excluded = settings.get("settings", {}).get(
                    "index.mapping.exclude_source_vectors",
                    settings.get("defaults", {}).get(
                        "index.mapping.exclude_source_vectors", "true"
                    ),
                )
                if str(excluded).lower() != "false":
                    raise ValidationFailure(
                        "Vector source fidelity requires a new concrete index with "
                        "index.mapping.exclude_source_vectors=false"
                    )
            for field, expected in _GRAPH_PROPERTIES.items():
                if field in mapping and mapping[field].get("type") != expected["type"]:
                    raise ValidationFailure(
                        "Index graph reference mappings differ from the contract"
                    )
            missing = {key: value for key, value in _GRAPH_PROPERTIES.items() if key not in mapping}
            if missing and not self.is_sealed():
                # Only unfinished projections gain additive fields. Historical
                # sealed products retain their exact mapping and source proof.
                self.client.indices.put_mapping(index=self.index, properties=missing)
        return self

    def index_chunks(self, items: list[dict], *, refresh: bool = True):
        if len(items) > 500:
            raise ValidationFailure("Bulk page exceeds 500 records")
        from ..runtime.projections import canonical_projection_row

        operations = []
        for item in items:
            canonical_projection_row(item, dimensions=self.dimensions)
            required = {"chunk_id", "document_id", "tenant_id", "text", "acl_terms"}
            if not required.issubset(item) or not item["acl_terms"]:
                raise ValidationFailure(
                    "Search record is missing required identity/security fields"
                )
            vector = item.get("vector")
            if vector is not None and (
                not self.dimensions
                or len(vector) != self.dimensions
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector)
                or not any(vector)
            ):
                raise ValidationFailure("Search vector violates the pinned embedding contract")
            operations.extend([{"index": {"_index": self.index, "_id": item["chunk_id"]}}, item])
        if not operations:
            return {"indexed": 0}
        result = self.client.bulk(operations=operations, refresh="wait_for" if refresh else False)
        failures = [
            {"id": entry["index"].get("_id"), "status": entry["index"]["status"]}
            for entry in result["items"]
            if entry["index"]["status"] >= 300
        ]
        if failures:
            raise AdapterError(
                "Search projection contains failed bulk items", details={"failures": failures}
            )
        return {"indexed": len(items)}

    def search(
        self, query: str, *, filters: dict, vector: list[float] | None = None, limit: int = 10
    ):
        if not filters or not query.strip() or len(query) > 8000 or not 1 <= limit <= 100:
            raise ValidationFailure(
                "Search requires bounded query, result limit, and authorization filter"
            )
        size = min(limit * 4, 200)
        lexical = self.client.search(
            index=self.index,
            size=size,
            query={
                "bool": {
                    "must": [
                        {"multi_match": {"query": query, "fields": ["text^2", "context_prefix"]}}
                    ],
                    "filter": [filters],
                }
            },
            highlight={"fields": {"text": {}}, "encoder": "html"},
            aggregations={
                "documents": {"cardinality": {"field": "document_id"}},
                "kinds": {"terms": {"field": "kind", "size": 20}},
            },
            track_total_hits=True,
        )
        branches = [lexical["hits"]["hits"]]
        if vector is not None:
            if len(vector) != self.dimensions or not all(math.isfinite(v) for v in vector):
                raise ValidationFailure("Query vector dimensions do not match pinned index")
            nearest = self.client.search(
                index=self.index,
                size=size,
                knn={
                    "field": "vector",
                    "query_vector": vector,
                    "k": size,
                    "num_candidates": min(1000, size * 4),
                    "filter": filters,
                },
            )
            branches.append(nearest["hits"]["hits"])
        combined: dict[str, Any] = {}
        for branch in branches:
            for rank, hit in enumerate(branch, 1):
                key = hit["_id"]
                current = combined.setdefault(
                    key,
                    {
                        **{k: v for k, v in hit["_source"].items() if k != "vector"},
                        "score": 0.0,
                        "highlights": hit.get("highlight", {}).get("text", []),
                    },
                )
                current["score"] += 1 / (60 + rank)
        hits = sorted(combined.values(), key=lambda h: (-h["score"], h["chunk_id"]))[:limit]
        return {
            "hits": hits,
            "total": lexical["hits"]["total"]["value"],
            "facets": dict(lexical.get("aggregations", {})),
            "ranking": "rrf-k60" if vector is not None else "bm25",
        }

    def count(self):
        return self.client.count(index=self.index)["count"]

    def seal(self):
        self.client.indices.refresh(index=self.index)
        self.client.indices.put_settings(index=self.index, settings={"index.blocks.write": True})

    def is_sealed(self):
        settings = self.client.indices.get_settings(index=self.index)[self.index]["settings"][
            "index"
        ]
        return str(settings.get("blocks", {}).get("write", "false")).lower() == "true"

    def projection_fingerprint(
        self,
        *,
        page_size=500,
        max_rows=2_000_000,
        max_row_bytes=1024 * 1024,
        max_total_bytes=8 * 1024**3,
    ):
        """Attest frozen returned source content, including preserved vectors.

        This verifies source against the expected projection; it does not inspect
        or independently attest the internal ANN index.
        """
        from ..runtime.projections import ProjectionDigest

        if not 1 <= page_size <= 500:
            raise ValueError("Projection page size must be between 1 and 500")
        settings = self.client.indices.get_settings(
            index=self.index, name="index.blocks.write", flat_settings=True
        )
        if (
            set(settings) != {self.index}
            or str(settings[self.index]["settings"].get("index.blocks.write", "false")).lower()
            != "true"
        ):
            raise ValidationFailure("Projection fingerprints require a sealed concrete index")
        expected_count = self.count()
        if (
            not isinstance(expected_count, int)
            or isinstance(expected_count, bool)
            or expected_count < 0
        ):
            raise ValidationFailure("Projection count acknowledgement is invalid")
        result = ProjectionDigest(
            dimensions=self.dimensions,
            max_rows=max_rows,
            max_row_bytes=max_row_bytes,
            max_total_bytes=max_total_bytes,
        )
        if expected_count > max_rows:
            from ..errors import ResourceLimitError

            raise ResourceLimitError("Projection count exceeds its explicit row budget")
        after = None
        while True:
            options = dict(
                index=self.index,
                size=page_size,
                query={"match_all": {}},
                sort=[{"chunk_id": "asc"}],
                source=True,
                source_exclude_vectors=False,
            )
            if after is not None:
                options["search_after"] = after
            hits = self.client.search(**options)["hits"]["hits"]
            if len(hits) > page_size:
                raise ValidationFailure("Projection scan exceeded its requested page size")
            for hit in hits:
                row = hit.get("_source", {})
                if not isinstance(row, dict):
                    raise ValidationFailure("Projection hit lacks its complete source object")
                chunk_id = row.get("chunk_id")
                if (
                    hit.get("_index") != self.index
                    or hit.get("_id") != chunk_id
                    or hit.get("sort") != [chunk_id]
                ):
                    raise ValidationFailure("Projection hit identity differs from its source chunk")
                result.add(row)
                after = hit["sort"]
            if len(hits) < page_size:
                break
        if result.count != expected_count or self.count() != expected_count:
            raise ValidationFailure("Projection count changed or its scan omitted rows")
        final_settings = self.client.indices.get_settings(
            index=self.index, name="index.blocks.write", flat_settings=True
        )
        if final_settings != settings:
            raise ValidationFailure("Projection write seal changed during content verification")
        return result.finish()

    def delete(self):
        self.client.indices.delete(index=self.index)
