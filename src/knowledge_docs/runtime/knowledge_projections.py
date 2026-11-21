"""Derived search projections; graph records and current authorization win.

Wiki editions are independently sealed and CAS-published against a source
release. They never mutate that release's source graph or chunk index.
"""

from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    SecurityPolicyError,
    ValidationFailure,
)
from ..identity import identifier
from ..knowledge import WikiPageVersion


class KnowledgeProjections:
    def __init__(self, runtime):
        self.runtime = runtime

    @property
    def available(self):
        return bool(
            self.runtime.settings.elasticsearch_url
            or self.runtime.adapters.knowledge_search_factory
        )

    def index(self, name):
        factory = self.runtime.adapters.knowledge_search_factory
        if factory:
            return factory(name, None)
        if not self.runtime.settings.elasticsearch_url:
            raise CapabilityUnavailableError("Derived knowledge search is not configured")
        from ..adapters.knowledge_elastic import KnowledgeProjectionIndex

        return KnowledgeProjectionIndex(self.runtime.settings.elasticsearch_url, name)

    def memory_index(self, principal, *, workspace_id=None):
        workspace = workspace_id or self.runtime.context(principal).workspace_id
        return self.index(identifier("memory-index", principal.tenant_id, workspace)).initialize()

    def index_memory(self, memory, principal):
        if not self.available:
            return
        self.runtime.knowledge._dependencies(memory.document_ids, principal)
        self.memory_index(principal).index_records(
            [
                dict(
                    record_id=memory.record_id,
                    logical_id=memory.id,
                    version=memory.version,
                    kind="memory",
                    text=memory.content,
                    tenant_id=memory.tenant_id,
                    owner_id=memory.owner_id,
                    audience=memory.audience,
                    source_document_ids=memory.document_ids,
                    release_id=memory.release_id,
                )
            ]
        )

    def memory_candidates(self, query, principal, *, limit):
        return self.memory_index(principal).search(
            query,
            tenant_id=principal.tenant_id,
            actor_terms=principal.security_terms,
            authorized_document_ids=self.runtime.authorization.authorized_document_ids(principal),
            kind="memory",
            limit=limit,
        )

    def purge_memory(self, record_ids, principal, *, workspace_id=None):
        if self.available:
            if not workspace_id:
                raise ValidationFailure("Memory erasure requires its captured workspace")
            index = self.memory_index(principal, workspace_id=workspace_id)
            for offset in range(0, len(record_ids), 200):
                index.delete_ids(record_ids[offset : offset + 200])

    def publish_wiki(self, page_id, principal):
        runtime = self.runtime
        principal.require_role("operator")
        draft = runtime.knowledge.wiki(page_id, principal)
        runtime._require_authoring(principal, draft.corpus_id)
        if draft.state == "published":
            return draft
        release, _ = runtime.knowledge._pin_release(draft.corpus_id, draft.release_id, principal)
        if release.get("state") != "published":
            raise ValidationFailure("Wiki publication requires a published source release")
        if not self.available:
            raise CapabilityUnavailableError("Wiki publication requires its search projection")
        epoch = runtime.authorization.epoch(principal.tenant_id)
        pointer_id = identifier(
            "wiki-edition",
            runtime.context(principal).workspace_id,
            draft.corpus_id,
            draft.release_id,
        )
        with runtime.ledger.corpus_guard(principal.tenant_id, pointer_id, exclusive=True):
            old = runtime.ledger.get("wiki_edition", pointer_id, tenant=principal.tenant_id)
            ids = list(old["payload"]["page_ids"]) if old else []
            published = draft.model_copy(
                update={"id": identifier("wiki-published", draft.id), "state": "published"}
            )
            # Validate copied contracts; model_copy is not a validation boundary.
            published = WikiPageVersion.model_validate(published.model_dump())
            refs = {
                r["id"]: r["payload"]
                for r in runtime._iter_records("wiki_page", principal, corpus_id=draft.corpus_id)
            }
            pages = []
            for id in ids:
                page = WikiPageVersion.model_validate(runtime.knowledge._read(refs[id], principal))
                if page.page_type != draft.page_type or page.subject_id != draft.subject_id:
                    pages.append(page)
            pages.append(published)
            pages.sort(key=lambda p: p.id)
            if len(pages) > 1000:
                raise ValidationFailure("Wiki edition exceeds its admitted page budget")
            for page in pages:
                runtime.knowledge._dependencies(page.document_ids, principal)
            ref = runtime.knowledge._put(published, "wiki", principal, corpus=draft.corpus_id)
            if not runtime.ledger.get("wiki_page", published.id, tenant=principal.tenant_id):
                runtime._save(
                    "wiki_page",
                    published.id,
                    {**ref, "release_id": draft.release_id, "page_type": draft.page_type},
                    principal,
                    expected_revision=0,
                    parents=[draft.id, draft.release_id],
                )
            ids = [page.id for page in pages]
            name = identifier("wiki-index", principal.tenant_id, pointer_id, ids)
            search = self.index(name).initialize()
            if not search.is_sealed():
                for start in range(0, len(pages), 100):
                    search.index_records(
                        [
                            dict(
                                record_id=p.id,
                                logical_id=identifier("wiki-subject", p.page_type, p.subject_id),
                                version=1,
                                kind="wiki",
                                text=p.body,
                                tenant_id=principal.tenant_id,
                                owner_id=principal.actor_id,
                                audience=["*"],
                                source_document_ids=p.document_ids,
                                release_id=p.release_id,
                            )
                            for p in pages[start : start + 100]
                        ]
                    )
                search.seal()
            if not search.is_sealed():
                raise ValidationFailure("Wiki search edition failed to seal")
            for page in pages:
                runtime.knowledge._dependencies(page.document_ids, principal)
            runtime.authorization.check_epoch(principal.tenant_id, epoch)
            payload = dict(
                release_id=draft.release_id,
                corpus_id=draft.corpus_id,
                page_ids=ids,
                index=name,
                state="published",
            )
            if not old or old["payload"] != payload:
                runtime._save(
                    "wiki_edition",
                    pointer_id,
                    payload,
                    principal,
                    expected_revision=old["revision"] if old else 0,
                    parents=ids,
                )
            return published

    def wiki_candidates(self, request, release, principal):
        pointer_id = identifier(
            "wiki-edition",
            self.runtime.context(principal).workspace_id,
            request.corpus_id,
            release["id"],
        )
        row = self.runtime.ledger.get("wiki_edition", pointer_id, tenant=principal.tenant_id)
        if not row:
            return {"hits": [], "complete": True, "index": None}
        edition = row["payload"]
        search = self.index(edition["index"])
        if not search.is_sealed():
            raise ConflictError("Published wiki edition is no longer sealed")
        result = search.search(
            request.query,
            tenant_id=principal.tenant_id,
            actor_terms=principal.security_terms,
            authorized_document_ids=self.runtime.authorization.authorized_document_ids(principal),
            kind="wiki",
            release_id=release["id"],
            limit=request.limit,
        )
        # Reject forged or stale projection IDs before resolving graph records.
        if any(hit["record_id"] not in edition["page_ids"] for hit in result["hits"]):
            raise SecurityPolicyError("Wiki projection contains an unadmitted version")
        return {**result, "index": edition["index"]}
