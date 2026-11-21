"""Optional derived wiki/memory projections, separate from sealed source chunks.

Current tenant, audience and *every* source dependency are Elasticsearch
prefilters on both retrieval branches. The caller still resolves versions and
support against the authoritative graph after retrieval. Ranking scores express
retrieval order, never confidence in a derived claim.
"""

import json
import math
import re
from typing import Any

from ..errors import AdapterError, ValidationFailure

_FIELDS = {
    **{
        name: {"type": "keyword"}
        for name in (
            "record_id",
            "logical_id",
            "kind",
            "tenant_id",
            "owner_id",
            "audience",
            "source_document_ids",
            "release_id",
        )
    },
    "version": {"type": "long"},
    "text": {"type": "text"},
}
_MAX_BODY_BYTES = 8 * 1024 * 1024
_MAX_RECORD_BYTES = 256 * 1024


def _identity(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def _terms(values, *, maximum, empty=True):
    if (
        not isinstance(values, list)
        or len(values) > maximum
        or (not empty and not values)
        or any(not _identity(value) for value in values)
    ):
        raise ValidationFailure("Knowledge projection security terms exceed finite bounds")
    return sorted(set(values))


class KnowledgeProjectionIndex:
    def __init__(self, url, index, *, dimensions=None, api_key=None, client=None):
        if not isinstance(index, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,200}", index):
            raise ValidationFailure("Knowledge projection requires a concrete index identity")
        if dimensions is not None and (
            isinstance(dimensions, bool)
            or not isinstance(dimensions, int)
            or not 1 <= dimensions <= 4096
        ):
            raise ValidationFailure("Knowledge vector dimensions must be pinned and bounded")
        if client is None:
            from elasticsearch import Elasticsearch

            client = Elasticsearch(url, api_key=api_key, request_timeout=30, max_retries=2)
        self.client, self.index, self.dimensions = client, index, dimensions

    def exists(self):
        return bool(self.client.indices.exists(index=self.index))

    def _mapping(self):
        properties: dict[str, Any] = dict(_FIELDS)
        if self.dimensions is not None:
            properties["vector"] = {
                "type": "dense_vector",
                "dims": self.dimensions,
                "index": True,
                "similarity": "cosine",
                "index_options": {"type": "hnsw"},
            }
        return {"dynamic": "strict", "_meta": {"knowledge_projection": 1}, "properties": properties}

    def initialize(self):
        expected = self._mapping()
        if not self.exists():
            response = self.client.indices.create(
                index=self.index,
                mappings=expected,
                settings={
                    "number_of_shards": 1,
                    "number_of_replicas": 0,
                    "index.mapping.exclude_source_vectors": False,
                },
            )
            if not response.get("acknowledged"):
                raise AdapterError("Knowledge projection creation was not acknowledged")
        else:
            actual = self.client.indices.get_mapping(index=self.index)[self.index]["mappings"]
            properties = actual.get("properties", {})
            if (
                actual.get("dynamic") != "strict"
                or actual.get("_meta", {}).get("knowledge_projection") != 1
                or set(properties) != set(expected["properties"])
                or any(
                    properties[field].get("type") != details["type"]
                    for field, details in expected["properties"].items()
                )
                or properties.get("vector", {}).get("dims") != self.dimensions
                or (
                    self.dimensions is not None
                    and (
                        properties["vector"].get("index") is not True
                        or properties["vector"].get("similarity") != "cosine"
                    )
                )
            ):
                raise ValidationFailure("Knowledge projection mapping differs from its contract")
        return self

    def _vector(self, vector):
        if (
            self.dimensions is None
            or not isinstance(vector, list)
            or len(vector) != self.dimensions
        ):
            raise ValidationFailure("Knowledge vector dimensions do not match the projection")
        try:
            if any(
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
                for value in vector
            ):
                raise ValueError("non-finite vector")
            scale = max(abs(value) for value in vector)
            if not scale:
                raise ValueError("zero vector")
            # Scale first so large finite components cannot overflow the norm.
            scaled = [value / scale for value in vector]
            norm = math.sqrt(sum(value * value for value in scaled))
            return [value / norm for value in scaled]
        except (ValueError, OverflowError, TypeError) as exc:
            raise ValidationFailure(
                "Knowledge vectors require finite nonzero numeric components"
            ) from exc

    def _record(self, item):
        if not isinstance(item, dict) or set(item) - (set(_FIELDS) | {"vector"}):
            raise ValidationFailure("Knowledge projection has unsupported fields")
        required = set(_FIELDS) - {"release_id"}
        if (
            not required.issubset(item)
            or any(
                not _identity(item[key])
                for key in ("record_id", "logical_id", "tenant_id", "owner_id")
            )
            or item["kind"] not in ("wiki", "memory")
            or isinstance(item["version"], bool)
            or not isinstance(item["version"], int)
            or not 1 <= item["version"] <= 2**63 - 1
            or not isinstance(item["text"], str)
            or not item["text"].strip()
            or len(item["text"]) > 200000
            or (item.get("release_id") is not None and not _identity(item["release_id"]))
            or (item["kind"] == "wiki" and not _identity(item.get("release_id")))
        ):
            raise ValidationFailure(
                "Knowledge projection record violates its identity/content contract"
            )
        result = dict(item)
        result["audience"] = _terms(item["audience"], maximum=1000)
        result["source_document_ids"] = _terms(item["source_document_ids"], maximum=20000)
        if "vector" in result:
            result["vector"] = self._vector(result["vector"])
        try:
            size = len(json.dumps(result, allow_nan=False, ensure_ascii=False).encode())
        except (TypeError, ValueError, UnicodeError) as exc:
            raise ValidationFailure("Knowledge projection record is not finite JSON") from exc
        if size > _MAX_RECORD_BYTES:
            raise ValidationFailure("Knowledge projection record exceeds its byte budget")
        return result

    def index_records(self, items, *, vectors=None):
        if not isinstance(items, list) or len(items) > 200:
            raise ValidationFailure("Knowledge bulk page exceeds 200 records")
        if vectors is not None and (not isinstance(vectors, list) or len(vectors) != len(items)):
            raise ValidationFailure("Knowledge embedding count does not match record count")
        operations, size, ids = [], 0, set()
        for position, item in enumerate(items):
            record = self._record(item)
            if record["record_id"] in ids:
                raise ValidationFailure("Knowledge bulk page repeats a record identity")
            ids.add(record["record_id"])
            if vectors is not None:
                if "vector" in item:
                    raise ValidationFailure("Knowledge vectors must have one unambiguous source")
                record["vector"] = self._vector(vectors[position])
            record_bytes = len(json.dumps(record, ensure_ascii=False, allow_nan=False).encode())
            if record_bytes > _MAX_RECORD_BYTES:
                raise ValidationFailure("Knowledge projection record exceeds its byte budget")
            size += record_bytes
            if size > _MAX_BODY_BYTES:
                raise ValidationFailure("Knowledge bulk page exceeds its byte budget")
            operations.extend(
                [{"index": {"_index": self.index, "_id": record["record_id"]}}, record]
            )
        if not operations:
            return {"indexed": 0}
        response = self.client.bulk(operations=operations, refresh="wait_for")
        self._check_bulk(response, len(items), deletion=False)
        return {"indexed": len(items)}

    @staticmethod
    def _check_bulk(response, count, *, deletion):
        entries = response.get("items", [])
        action = "delete" if deletion else "index"
        if len(entries) != count or any(
            not isinstance(entry.get(action, {}).get("status"), int)
            or (
                entry[action]["status"] >= 300 and not (deletion and entry[action]["status"] == 404)
            )
            for entry in entries
        ):
            raise AdapterError("Knowledge projection contains failed bulk items")

    def _filters(self, *, tenant_id, actor_terms, authorized_document_ids, kind, release_id):
        if not _identity(tenant_id) or kind not in ("wiki", "memory"):
            raise ValidationFailure("Knowledge retrieval requires tenant and supported record kind")
        actors = _terms(actor_terms, maximum=1000, empty=False)
        documents = _terms(authorized_document_ids, maximum=20000)
        if release_id is not None and not _identity(release_id):
            raise ValidationFailure("Knowledge release filter is invalid")
        sources: list[dict[str, Any]] = [
            {"bool": {"must_not": [{"exists": {"field": "source_document_ids"}}]}}
        ]
        if documents:
            sources.append(
                {
                    "terms_set": {
                        "source_document_ids": {
                            "terms": documents,
                            "minimum_should_match_script": {
                                "source": "doc['source_document_ids'].size()"
                            },
                        }
                    }
                }
            )
        filters: list[dict[str, Any]] = [
            {"term": {"tenant_id": tenant_id}},
            {"term": {"kind": kind}},
            {
                "bool": {
                    "should": [{"terms": {"owner_id": actors}}, {"terms": {"audience": actors}}],
                    "minimum_should_match": 1,
                }
            },
            {"bool": {"should": sources, "minimum_should_match": 1}},
        ]
        if release_id is not None:
            filters.append({"term": {"release_id": release_id}})
        return filters, set(actors), set(documents)

    def _hits(self, response, *, tenant_id, actors, documents, kind, release_id):
        if response.get("timed_out") or response.get("_shards", {}).get("failed", 0):
            raise AdapterError("Knowledge retrieval returned a partial backend response")
        hits = response.get("hits", {}).get("hits", [])
        for hit in hits:
            source = hit.get("_source", {})
            try:
                record = self._record(source)
            except ValidationFailure as exc:
                raise AdapterError("Knowledge retrieval returned a malformed projection") from exc
            if (
                hit.get("_id") != record["record_id"]
                or record["tenant_id"] != tenant_id
                or record["kind"] != kind
                or (release_id is not None and record.get("release_id") != release_id)
                or not set(record["source_document_ids"]).issubset(documents)
                or (
                    record["owner_id"] not in actors
                    and not set(record["audience"]).intersection(actors)
                )
            ):
                raise AdapterError("Knowledge retrieval returned an ineligible projection")
        return hits

    def search(
        self,
        query,
        *,
        tenant_id,
        actor_terms,
        authorized_document_ids,
        kind,
        release_id=None,
        vector=None,
        limit=10,
    ):
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > 8000
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 100
        ):
            raise ValidationFailure("Knowledge retrieval requires a bounded query and limit")
        filters, actors, documents = self._filters(
            tenant_id=tenant_id,
            actor_terms=actor_terms,
            authorized_document_ids=authorized_document_ids,
            kind=kind,
            release_id=release_id,
        )
        normalized = self._vector(vector) if vector is not None else None
        size = min(limit * 4, 200)
        options = dict(
            index=self.index,
            size=size,
            source_excludes=["vector"],
            sort=[{"_score": "desc"}, {"record_id": "asc"}],
            allow_partial_search_results=False,
            track_total_hits=True,
        )
        lexical = self.client.search(
            **options,
            query={
                "bool": {
                    "must": [{"match": {"text": query}}],
                    "filter": filters,
                }
            },
        )
        check = dict(
            tenant_id=tenant_id,
            actors=actors,
            documents=documents,
            kind=kind,
            release_id=release_id,
        )
        branches = [self._hits(lexical, **check)]
        if normalized is not None:
            nearest = self.client.search(
                **options,
                knn={
                    "field": "vector",
                    "query_vector": normalized,
                    "k": size,
                    "num_candidates": min(1000, size * 4),
                    "filter": filters,
                },
            )
            branches.append(self._hits(nearest, **check))
        combined: dict[str, dict[str, Any]] = {}
        for branch in branches:
            for rank, hit in enumerate(branch, 1):
                key = hit["_id"]
                current = combined.setdefault(
                    key,
                    {
                        **{
                            field: value
                            for field, value in hit["_source"].items()
                            if field != "vector"
                        },
                        "score": 0.0,
                    },
                )
                score = 1 / (60 + rank) if normalized is not None else hit.get("_score", 0.0)
                if (
                    isinstance(score, bool)
                    or not isinstance(score, (int, float))
                    or not math.isfinite(score)
                ):
                    raise AdapterError("Knowledge retrieval returned an invalid ranking score")
                current["score"] += score
        hits = sorted(combined.values(), key=lambda item: (-item["score"], item["record_id"]))
        total = lexical.get("hits", {}).get("total", {})
        exact = isinstance(total, dict) and total.get("relation") == "eq"
        count = total.get("value") if exact else None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            count = None
        complete = normalized is None and count is not None and count <= len(hits) <= limit
        return {
            "hits": hits[:limit],
            "mode": "hybrid_rrf" if normalized is not None else "bm25",
            "ranking": "rrf-k60" if normalized is not None else "bm25",
            "total": count,
            "complete": complete,
            "truncation_reason": None
            if complete
            else "approximate_vector_candidates"
            if normalized is not None
            else "candidate_limit",
        }

    def delete_ids(self, ids):
        identities = _terms(ids, maximum=200)
        if not identities:
            return {"deleted": 0}
        response = self.client.bulk(
            operations=[
                {"delete": {"_index": self.index, "_id": identity}} for identity in identities
            ],
            refresh="wait_for",
        )
        self._check_bulk(response, len(identities), deletion=True)
        return {"deleted": sum(entry["delete"]["status"] != 404 for entry in response["items"])}

    def is_sealed(self):
        settings = self.client.indices.get_settings(
            index=self.index,
            name="index.blocks.write",
            flat_settings=True,
        )
        return (
            set(settings) == {self.index}
            and str(
                settings[self.index]["settings"].get(
                    "index.blocks.write",
                    "false",
                )
            ).lower()
            == "true"
        )

    def seal(self):
        self.client.indices.refresh(index=self.index)
        acknowledgement = self.client.indices.put_settings(
            index=self.index,
            settings={"index.blocks.write": True},
        )
        if not acknowledgement.get("acknowledged") or not self.is_sealed():
            raise AdapterError("Knowledge projection write seal was not confirmed")
