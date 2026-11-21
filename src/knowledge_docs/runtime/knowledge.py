"""Governed SDK services over immutable evidence and authoritative graph records.

Operational rows locate graph records; they never substitute for semantic content.
All graph writes retain the intent/marker/receipt protocol, including memory.
"""

import json
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from ..contracts import DocumentArtifact
from ..errors import (
    CapabilityUnavailableError,
    ConflictError,
    InputValidationError,
    SecurityPolicyError,
    ValidationFailure,
)
from ..identity import digest, identifier
from ..knowledge import (
    ContextBundle,
    ContextItem,
    ContextRequest,
    MemoryRecord,
    MemorySaveRequest,
    MemorySearchRequest,
    SourceSpan,
    VerificationRequest,
    WikiCompileRequest,
    WikiPageVersion,
)
from ..semantic import AssertionRecord, GraphMutation, SemanticRecord
from .artifacts import ArtifactRef
from .graph_writer import GraphWriter

APPROVED = {"human_verified", "policy_approved"}


class KnowledgeService:
    def __init__(self, runtime):
        self.runtime = runtime
        self.graphs = {}

    def _current_principal(self, principal):
        if self.runtime.host_policy and callable(
            getattr(self.runtime.host_policy, "resolve_principal", None)
        ):
            from .security import Principal

            current = Principal.model_validate(
                self.runtime.host_policy.resolve_principal(principal)
            )
            if (current.tenant_id, current.actor_id) != (principal.tenant_id, principal.actor_id):
                raise SecurityPolicyError("Host identity refresh changed the knowledge subject")
            return current
        return principal

    def _dependencies(self, documents, principal):
        principal = self._current_principal(principal)
        self.runtime._check_execution()
        for document_id in sorted(set(documents)):
            self.runtime.authorization.require_document(principal, document_id)
        self.runtime._check_execution()

    def _graph(self, principal, *, family="knowledge", corpus="default", workspace_id=None):
        runtime = self.runtime
        if not (runtime.settings.falkordb_url or runtime.adapters.graph_factory):
            raise CapabilityUnavailableError("FalkorDB semantic-record capability is unavailable")
        workspace = workspace_id or runtime.context(principal, corpus=corpus).workspace_id
        name = identifier(family, principal.tenant_id, workspace, corpus)
        if name not in self.graphs:
            graph = runtime._graph(name)
            graph.initialize()
            self.graphs[name] = graph
        return self.graphs[name]

    def _put(
        self, value, kind, principal, *, family="knowledge", corpus="default", workspace_id=None
    ):
        data = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
        record = SemanticRecord(
            id=data["id"],
            kind=kind,
            payload_json=json.dumps(
                data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            ),
            document_ids=data.get("document_ids", []),
        )
        runtime = self.runtime
        graph = self._graph(principal, family=family, corpus=corpus, workspace_id=workspace_id)
        operation_id = identifier("knowledge-operation", graph.name, record.id, digest(record))
        with runtime.ledger.corpus_guard(principal.tenant_id, graph.name, exclusive=True):
            self._dependencies(record.document_ids, principal)
            existing = graph.records_by_ids([record.id])
            if existing and existing[0] != record.model_dump():
                raise ConflictError("Immutable semantic record ID has changed content")
            intent = runtime.ledger.get("graph_intent", operation_id, tenant=principal.tenant_id)
            if intent:
                operation = GraphMutation.model_validate_json(
                    runtime.artifacts.get(
                        ArtifactRef.model_validate(intent["payload"]["operation"])
                    )
                )
            else:
                operation = GraphMutation(
                    operation_id=operation_id,
                    expected_revision=graph.head()["revision"],
                    records=[record],
                )
            if not existing or intent:
                GraphWriter(
                    runtime.ledger,
                    runtime.artifacts,
                    graph,
                    principal.tenant_id,
                    claim=getattr(runtime._execution, "claim", None),
                    admission=lambda: self._dependencies(record.document_ids, principal),
                ).apply(operation, actor=principal.actor_id)
            ref = {
                "graph": graph.name,
                "record_id": record.id,
                "kind": kind,
                "document_ids": record.document_ids,
                "operation_id": operation_id,
                "corpus_id": corpus,
                "digest": digest(record),
            }
            old = runtime.ledger.get("knowledge_ref", record.id, tenant=principal.tenant_id)
            if old is None:
                runtime._save(
                    "knowledge_ref",
                    record.id,
                    ref,
                    principal,
                    expected_revision=0,
                    parents=[operation_id, *record.document_ids],
                )
            elif old["payload"] != ref:
                raise ConflictError("Semantic location changed without an accepted operation")
        return ref

    def _read(self, ref, principal):
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        self._dependencies(ref.get("document_ids", []), principal)
        rows = self.runtime._graph(ref["graph"]).records_by_ids([ref["record_id"]])
        if len(rows) != 1 or digest(rows[0]) != ref["digest"]:
            raise ValidationFailure("Authoritative semantic record differs from its receipt")
        self._dependencies(ref.get("document_ids", []), principal)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return json.loads(rows[0]["payload_json"])

    def _pin_release(self, corpus, release_id, principal, *, authoring=False):
        runtime = self.runtime
        if release_id is None:
            pointer = runtime._get("active_release", corpus, principal)["payload"]
            release_id = pointer["release_id"]
        release = runtime._get("release", release_id, principal)["payload"]
        if release["corpus_id"] != corpus:
            raise SecurityPolicyError("Release does not belong to the selected knowledge product")
        if runtime.host_policy:
            runtime.host_policy.require_product(principal, corpus, release_id)
        if not runtime.ledger.get("publication", release_id, tenant=principal.tenant_id):
            principal.require_role("curator", "operator")
        if authoring:
            runtime._require_authoring(principal, corpus)
        graph = runtime._graph(release["graph"])
        if graph.head() != {"revision": release["graph_revision"], "state": "sealed"}:
            raise ConflictError("Context requires the pinned sealed graph revision")
        return release, graph

    def _spans(self, release, assertions, principal):
        """Resolve only frozen candidate manifests, never current mutable extraction."""
        from ..intelligence.extraction import CandidateAssertionSet

        wanted = {a["id"]: a for a in assertions}
        documents = {d for a in assertions for d in a["document_ids"]}
        found: dict[str, list[SourceSpan]] = {}
        for document in release.get("documents", []):
            if document["id"] not in documents:
                continue
            self._dependencies([document["id"]], principal)
            raw = json.loads(
                self.runtime.artifacts.get(ArtifactRef.model_validate(document["result"]))
            )
            artifact = DocumentArtifact.model_validate(raw["document"])
            if (
                artifact.document_id != document["id"]
                or artifact.generation_id != document["generation_id"]
            ):
                raise ValidationFailure(
                    "Context source generation differs from its frozen manifest"
                )
            for reference in document.get("graph_link_candidates", []):
                candidate = CandidateAssertionSet.model_validate_json(
                    self.runtime.artifacts.get(ArtifactRef.model_validate(reference["artifact"]))
                )
                if (
                    candidate.id != reference["id"]
                    or reference.get("parse_generation_id") != artifact.generation_id
                ):
                    raise ValidationFailure(
                        "Context candidate differs from its frozen parse manifest"
                    )
                originals = {a.id: a for a in candidate.assertions}
                for span in candidate.assertion_grounding:
                    if span.assertion_id not in wanted:
                        continue
                    original = originals.get(span.assertion_id)
                    fact = AssertionRecord.model_validate(wanted[span.assertion_id])
                    if original is None or original.model_dump(
                        exclude={"state"}
                    ) != fact.model_dump(exclude={"state"}):
                        raise ValidationFailure(
                            "Context claim differs from original extraction provenance"
                        )
                    source = SourceSpan(
                        document_id=document["id"],
                        generation_id=artifact.generation_id,
                        **span.model_dump(exclude={"assertion_id"}),
                    )
                    from ..intelligence.verification import validate_span

                    validate_span(artifact, source)
                    found.setdefault(span.assertion_id, []).append(source)
        return found

    @staticmethod
    def _temporal(fact, request):
        for name, instant in (
            ("valid_time", request.effective_at),
            ("recorded_time", request.known_at),
        ):
            if instant is None:
                continue
            interval = (fact.get("validity") or {}).get(name)
            if not interval or interval.get("start") is None:
                return False
            start = datetime.fromisoformat(interval["start"].replace("Z", "+00:00"))
            end = interval.get("end")
            if (
                instant < start
                or end
                and instant >= datetime.fromisoformat(end.replace("Z", "+00:00"))
            ):
                return False
        return True

    async def assemble(self, request, principal):
        from ..intelligence.context import pack_context

        principal = self._current_principal(principal)
        request = ContextRequest.model_validate(request)
        runtime = self.runtime
        if request.task != "retrieval":
            runtime._require_authoring(principal, request.corpus_id)
        ontology_only = (
            request.task != "retrieval"
            and bool(request.ontology_version_id)
            and request.release_id is None
            and runtime.ledger.get("active_release", request.corpus_id, tenant=principal.tenant_id)
            is None
        )
        epoch = runtime.authorization.epoch(principal.tenant_id)
        release: dict[str, Any]
        result: dict[str, Any]
        if ontology_only:
            # Extraction/resolution must bootstrap from governed definitions
            # before a first product exists. No draft claims become serving facts.
            release = {"id": None, "graph": None, "graph_revision": None, "index": None}
            graph = None
            result = {
                "hits": [],
                "graph_assertions": [],
                "graph_complete": True,
                "warnings": ["no_published_source_context"],
                "ranking": "ontology_only",
            }
        else:
            release, graph = self._pin_release(request.corpus_id, request.release_id, principal)
            result = await runtime.search(
                {
                    "query": request.query,
                    "corpus_id": request.corpus_id,
                    "release_id": release["id"],
                    "mode": request.mode,
                    "limit": request.limit,
                    "allow_external_processing": request.allow_external_processing,
                },
                principal,
            )
        items, omissions, unresolved = [], list(result.get("warnings", [])), []
        facts = {f["id"]: f for f in result.get("graph_assertions", [])}
        if request.domain and release.get("domain") != request.domain:
            # A missing domain assignment is unknown, not inferred from text.
            facts = {}
            result["hits"] = []
            omissions.append("no_matching_governed_domain")
        allowed_documents = runtime.authorization.authorized_document_ids(principal)
        visited = set(facts)
        frontier = {v for f in facts.values() for v in (f["subject_id"], f.get("object_id")) if v}
        for _ in range(request.max_hops):
            expand = getattr(graph, "adjacent_assertions", None)
            if not frontier:
                break
            if not callable(expand):
                omissions.append("graph_expansion_unavailable")
                break
            page = expand(
                entity_ids=sorted(frontier),
                states=sorted(APPROVED),
                limit=request.max_assertions,
                authorized_document_ids=allowed_documents,
            )
            if isinstance(page, dict):
                adjacent = page["items"]
                if not page.get("complete", True):
                    omissions.append("graph_expansion_budget")
            else:
                adjacent = page
                if len(adjacent) >= request.max_assertions:
                    omissions.append("graph_expansion_budget")
            frontier = set()
            for fact in adjacent:
                if fact["id"] in visited:
                    continue
                try:
                    self._dependencies(fact["document_ids"], principal)
                except SecurityPolicyError:
                    continue
                if len(facts) >= request.max_assertions:
                    omissions.append("graph_expansion_budget")
                    break
                visited.add(fact["id"])
                facts[fact["id"]] = fact
                frontier.update(v for v in (fact["subject_id"], fact.get("object_id")) if v)
        spans = self._spans(release, list(facts.values()), principal)
        for fact in facts.values():
            self._dependencies(fact["document_ids"], principal)
            if fact.get("state") not in APPROVED:
                continue
            if not self._temporal(fact, request):
                unresolved.append(fact["id"])
                continue
            if fact["id"] not in spans:
                unresolved.append(fact["id"])
                continue
            items.append(
                ContextItem(
                    id=fact["id"],
                    kind="assertion",
                    text=json.dumps(fact, ensure_ascii=False, sort_keys=True),
                    version=release["id"],
                    document_ids=fact["document_ids"],
                    assertion_ids=[fact["id"]],
                    evidence=spans[fact["id"]],
                    state=fact["state"],
                    domain=release.get("domain"),
                    metadata={"qualifications_known": fact.get("schema_version") == 2},
                )
            )
        for hit in result["hits"]:
            items.append(
                ContextItem(
                    id=hit["chunk_id"],
                    kind="source",
                    text=hit["text"],
                    version=release["id"],
                    document_ids=[hit["document_id"]],
                    assertion_ids=hit.get("assertion_ids", []),
                    state="original_source",
                    metadata={
                        "evidence_precision": "chunk",
                        "section_path": hit.get("section_path", []),
                    },
                )
            )
        if request.ontology_version_id:
            from ..ontology.models import ExtractionScope, OntologyBundle
            from ..ontology.retrieval import ContextBudget

            bundle = OntologyBundle.model_validate(
                runtime._get("ontology_version", request.ontology_version_id, principal)["payload"]
            )
            view = runtime.ontology_service.retriever(bundle, principal).retrieve(
                ontology_version_id=bundle.version_id,
                scope=ExtractionScope(class_uris=request.class_uris),
                query=request.query,
                budget=ContextBudget(
                    max_codepoints=request.max_codepoints, max_utf8_bytes=request.max_utf8_bytes
                ),
            )
            for term in view.terms:
                items.insert(
                    0,
                    ContextItem(
                        id=term.uri,
                        kind="definition",
                        text=term.model_dump_json(),
                        version=bundle.version_id,
                        state="uploaded_definition",
                        domain=request.domain,
                    ),
                )
            if not view.complete:
                omissions.append("ontology_context_partial")
        memory_versions = {}
        if request.include_memory:
            if request.effective_at or request.known_at:
                omissions.append("interaction_memory_excluded_from_historical_facts")
            else:
                memories = self.search_memory(
                    {
                        "query": request.query,
                        "agent_id": request.agent_id,
                        "session_id": request.session_id,
                    },
                    principal,
                )
                if not memories["complete"]:
                    omissions.append("memory_search_partial")
                for memory in memories["items"]:
                    if request.domain and memory.domain != request.domain:
                        continue
                    memory_versions[memory.id] = memory.version
                    items.append(
                        ContextItem(
                            id=memory.id,
                            kind="memory",
                            text=memory.content,
                            version=str(memory.version),
                            document_ids=memory.document_ids,
                            assertion_ids=memory.assertion_ids,
                            state="explicitly_saved",
                            domain=memory.domain,
                            metadata={"origin": memory.origin, "retention": memory.retention},
                        )
                    )
        wiki_index = None
        if (
            request.include_wiki
            and not ontology_only
            and (not request.domain or release.get("domain") == request.domain)
        ):
            from .knowledge_projections import KnowledgeProjections

            wiki_result = KnowledgeProjections(runtime).wiki_candidates(request, release, principal)
            wiki_index = wiki_result.get("index")
            if not wiki_result["complete"]:
                omissions.append("wiki_search_partial")
            for hit in wiki_result["hits"]:
                try:
                    page = self.wiki(hit["record_id"], principal)
                except SecurityPolicyError:
                    continue
                if page.state == "published":
                    if request.effective_at or request.known_at:
                        omissions.append("wiki_excluded_from_temporal_facts")
                        continue
                    items.append(
                        ContextItem(
                            id=page.id,
                            kind="wiki",
                            text=page.body,
                            version=page.id,
                            document_ids=page.document_ids,
                            assertion_ids=page.assertion_ids,
                            evidence=page.evidence,
                            state=page.state,
                            metadata={"projection_index": wiki_index},
                        )
                    )
        packer = runtime.adapters.context_assembler or pack_context
        # Capture closure before calling a host extension, and isolate nested
        # lists/dicts because frozen contracts are not deeply immutable.
        allowed = {digest(item) for item in items}
        packed, limited, chars, size = packer(
            deepcopy(items),
            max_codepoints=request.max_codepoints,
            max_utf8_bytes=request.max_utf8_bytes,
        )
        if any(digest(item) not in allowed for item in packed):
            raise ValidationFailure("Context assembler introduced an unapproved item")
        actual = json.dumps(
            [item.model_dump(mode="json") for item in packed],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if (
            len(actual) != chars
            or len(actual.encode()) != size
            or chars > request.max_codepoints
            or size > request.max_utf8_bytes
        ):
            raise ValidationFailure("Context assembler violated native budget accounting")
        omissions = sorted(set([*omissions, *limited]))
        self._dependencies({d for item in packed for d in item.document_ids}, principal)
        if ontology_only:
            runtime._require_authoring(self._current_principal(principal), request.corpus_id)
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        # Recheck captured memory versions and deletion controls immediately before acceptance.
        for memory_id, version in memory_versions.items():
            _, current = self._memory_head(memory_id, principal)
            if current.version != version:
                raise ConflictError(
                    "Memory changed during context assembly; retry against current scope"
                )
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        data = dict(
            release_id=release["id"],
            graph_name=release["graph"],
            graph_revision=release["graph_revision"],
            index=release["index"],
            task=request.task,
            items=packed,
            omissions=omissions,
            unresolved=unresolved,
            complete=not omissions and not unresolved and result.get("graph_complete", True),
            retrieval_mode=result.get("ranking", request.mode),
            used_codepoints=chars,
            used_utf8_bytes=size,
            authorization_epoch=epoch,
            memory_versions=memory_versions,
        )
        return ContextBundle(id=identifier("context", data), **data)

    def _require_memory(self):
        if not self.runtime.settings.memory_enabled:
            raise CapabilityUnavailableError("Explicit interaction memory is disabled")

    def assessment(self, assessment_id, principal):
        from ..knowledge import VerificationAssessment

        ref = self.runtime._get("knowledge_assessment", assessment_id, principal)["payload"]
        payload = self._read(ref, principal)
        return VerificationAssessment.model_validate(
            {key: value for key, value in payload.items() if key != "document_ids"}
        )

    async def assess(self, request, principal):
        import asyncio

        from ..intelligence.extraction import CandidateAssertionSet
        from ..intelligence.verification import SourceVerifier

        runtime = self.runtime
        runtime._require_authoring(principal)
        principal = self._current_principal(principal)
        request = VerificationRequest.model_validate(request)
        captured = runtime._get("candidates", request.candidate_id, principal)["payload"]
        self._dependencies([captured["document_id"]], principal)
        candidate = CandidateAssertionSet.model_validate_json(
            runtime.artifacts.get(ArtifactRef.model_validate(captured["artifact"]))
        )
        if candidate.id != request.candidate_id:
            raise ValidationFailure("Assessment candidate identity is not pinned")
        parse = runtime._get("artifact", captured["parse_generation_id"], principal)["payload"]
        document = DocumentArtifact.model_validate_json(
            runtime.artifacts.get(ArtifactRef.model_validate(parse["artifact"]))
        )
        if (
            document.document_id != captured["document_id"]
            or candidate.document_generation_id != document.generation_id
        ):
            raise ValidationFailure("Assessment parse differs from the pinned candidate generation")
        selected = (
            set(request.assertion_ids)
            if request.assertion_ids is not None
            else {a.id for a in candidate.assertions}
        )
        if selected - {a.id for a in candidate.assertions}:
            raise InputValidationError("Assessment refers to unknown candidate assertions")
        guarded = runtime._provider_for(
            principal,
            document_ids=[document.document_id],
            allow_external=request.allow_external_processing,
        )
        context = runtime.context(
            principal,
            allow_external=request.allow_external_processing,
            document_ids=[document.document_id],
        )
        verifier = runtime.adapters.verifier or SourceVerifier(guarded, entities=candidate.entities)
        started = asyncio.get_running_loop().time()
        calls, items, remaining = 0, [], []
        epoch = runtime.authorization.epoch(principal.tenant_id)
        for assertion in candidate.assertions:
            if assertion.id not in selected:
                continue
            binding = identifier(
                "assessment-cache",
                candidate.id,
                digest(assertion),
                guarded.capabilities,
                request.model_dump(exclude={"allow_external_processing"}),
                getattr(verifier, "revision", type(verifier).__qualname__),
            )
            cached = runtime.ledger.get("assessment_cache", binding, tenant=principal.tenant_id)
            if cached:
                guarded.check()
                items.append(self.assessment(cached["payload"]["assessment_id"], principal))
                continue
            deadline = request.deadline_seconds - (asyncio.get_running_loop().time() - started)
            if calls >= request.max_calls or deadline <= 0:
                remaining.append(assertion.id)
                continue
            spans = [
                SourceSpan(
                    document_id=document.document_id,
                    generation_id=document.generation_id,
                    **span.model_dump(exclude={"assertion_id"}),
                )
                for span in candidate.assertion_grounding
                if span.assertion_id == assertion.id
            ]
            if not spans:
                remaining.append(assertion.id)
                continue
            assessment = await verifier.assess(
                assertion,
                document=document,
                evidence=spans,
                candidate_digest=digest(assertion),
                context=context,
                options=request.model_copy(
                    update={"max_calls": request.max_calls - calls, "deadline_seconds": deadline}
                ),
            )
            from ..knowledge import VerificationAssessment

            assessment = VerificationAssessment.model_validate(assessment)
            if assessment.assertion_id != assertion.id or assessment.candidate_digest != digest(
                assertion
            ):
                raise ValidationFailure("Injected verifier changed assertion identity")
            if assessment.document_generation_id != document.generation_id:
                raise ValidationFailure("Injected verifier changed the pinned source generation")
            if assessment.calls > request.max_calls - calls:
                raise ValidationFailure("Injected verifier exceeded the remaining call budget")
            from ..intelligence.verification import validate_span

            for span in assessment.evidence:
                validate_span(document, span)
            guarded.check()
            calls += assessment.calls
            ref = self._put(
                {**assessment.model_dump(mode="json"), "document_ids": [document.document_id]},
                "assessment",
                principal,
            )
            index = {
                **ref,
                "assertion_id": assertion.id,
                "candidate_digest": digest(assertion),
                "document_generation_id": assessment.document_generation_id,
                "profile_revision": assessment.profile_revision,
                "model": assessment.model,
                "status": assessment.status,
            }
            if not runtime.ledger.get(
                "knowledge_assessment", assessment.id, tenant=principal.tenant_id
            ):
                runtime._save(
                    "knowledge_assessment",
                    assessment.id,
                    index,
                    principal,
                    expected_revision=0,
                    parents=[candidate.id, assertion.id],
                )
            if not runtime.ledger.get("assessment_cache", binding, tenant=principal.tenant_id):
                runtime._save(
                    "assessment_cache",
                    binding,
                    {"assessment_id": assessment.id},
                    principal,
                    expected_revision=0,
                    parents=[assessment.id],
                )
            items.append(assessment)
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return {
            "items": items,
            "complete": not remaining,
            "remaining": remaining,
            "mode": runtime.settings.verification_mode,
        }

    def propose_resolution(self, request, principal):
        return self.runtime.propose_resolution(request, self._current_principal(principal))

    def compile_wiki(self, request, principal):
        principal = self._current_principal(principal)
        request = WikiCompileRequest.model_validate(request)
        release, graph = self._pin_release(
            request.corpus_id, request.release_id, principal, authoring=True
        )
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        facts, cursor, complete = [], None, False
        # One bounded scan is explicit; a prefix can never masquerade as a complete page.
        scoped = getattr(graph, "scoped_assertions", None)
        if callable(scoped):
            page = scoped(
                subject_id=request.subject_id,
                page_type=request.page_type,
                authorized_document_ids=self.runtime.authorization.authorized_document_ids(
                    principal
                ),
                limit=request.max_assertions,
            )
        else:
            page = graph.assertions_page(
                states=sorted(APPROVED), cursor=cursor, limit=request.max_assertions
            )
        complete = page.get("complete", False)
        for fact in page["items"]:
            relevant = (
                request.subject_id in fact["document_ids"]
                if request.page_type == "source"
                else request.subject_id in (fact["subject_id"], fact.get("object_id"))
            )
            if not relevant:
                continue
            self._dependencies(fact["document_ids"], principal)
            facts.append(fact)
        if not complete:
            raise CapabilityUnavailableError(
                "Wiki source scan is partial; narrow or increase its admitted budget"
            )
        if not facts:
            raise InputValidationError("No approved source-grounded assertions support this page")
        spans = self._spans(release, facts, principal)
        if any(fact["id"] not in spans for fact in facts):
            raise ValidationFailure(
                "Wiki publication cannot invent or reuse missing original evidence"
            )
        compiler_revision = "cited-structured-wiki-v1"
        if self.runtime.adapters.wiki_compiler is not None:
            from ..knowledge import WikiCompilationPlan

            compiler = self.runtime.adapters.wiki_compiler
            plan = getattr(compiler, "plan", compiler)(
                assertions=deepcopy(tuple(facts)),
                evidence=deepcopy(spans),
                request=request.model_copy(deep=True),
            )
            plan = WikiCompilationPlan.model_validate(plan)
            if len(plan.assertion_ids) != len(facts) or set(plan.assertion_ids) != {
                f["id"] for f in facts
            }:
                raise ValidationFailure(
                    "Wiki compiler changed its complete approved assertion closure"
                )
            by_id = {f["id"]: f for f in facts}
            facts = [by_id[id] for id in plan.assertion_ids]
            compiler_revision += ":" + plan.revision
        entities = graph.entities_by_ids(
            sorted({v for f in facts for v in (f["subject_id"], f.get("object_id")) if v})
        )
        labels = {entity["id"]: entity["label"] for entity in entities}
        # A shared entity label may derive from a source the reader cannot see.
        # Admit wording only when the page's own frozen evidence contains it.
        quotes = [span.quote for group in spans.values() for span in group]
        labels = {
            id: label for id, label in labels.items() if any(label in quote for quote in quotes)
        }
        title = labels.get(request.subject_id, request.subject_id)
        lines = [
            f"# {title}",
            "",
            "Source-supported claims; approval does not establish world truth.",
            "",
        ]
        for fact in facts:
            qualified = AssertionRecord.model_validate(fact)
            target = labels.get(fact.get("object_id"), fact.get("literal", ""))
            lines.append(
                f"- {labels.get(fact['subject_id'], fact['subject_id'])} — {fact['predicate_uri']} — {target}"
            )
            lines.append(
                f"  Qualifications: {qualified.qualifiers.model_dump_json() if qualified.qualifiers else 'unknown (legacy)'}"
            )
            lines.append(f"  Assertion: {fact['id']}; review: {fact['state']}")
            for span in spans[fact["id"]]:
                lines.append(
                    f"  Source {span.document_id}, block {span.block_id}, [{span.start}:{span.end}]: {span.quote}"
                )
        if request.synthesize:
            raise CapabilityUnavailableError(
                "Model prose requires a registered, assessed wiki compiler; structured compilation remains available"
            )
        body = "\n".join(lines)
        data = dict(
            page_type=request.page_type,
            subject_id=request.subject_id,
            corpus_id=request.corpus_id,
            release_id=release["id"],
            graph_name=release["graph"],
            graph_revision=release["graph_revision"],
            title=title,
            body=body,
            document_ids=sorted({d for f in facts for d in f["document_ids"]}),
            assertion_ids=sorted(spans),
            evidence=[s for group in spans.values() for s in group],
            compiler_revision=compiler_revision,
        )
        value = WikiPageVersion(id=identifier("wiki", data), **data)
        ref = self._put(value, "wiki", principal, corpus=request.corpus_id)
        metadata = {**ref, "release_id": release["id"], "page_type": request.page_type}
        if not self.runtime.ledger.get("wiki_page", value.id, tenant=principal.tenant_id):
            self.runtime._save(
                "wiki_page",
                value.id,
                metadata,
                principal,
                expected_revision=0,
                parents=[release["id"], *value.assertion_ids],
            )
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return value

    def wiki(self, page_id, principal):
        principal = self._current_principal(principal)
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        ref = self.runtime._get("wiki_page", page_id, principal)["payload"]
        value = WikiPageVersion.model_validate(self._read(ref, principal))
        if value.state != "published":
            self.runtime._require_authoring(principal, value.corpus_id)
        self._pin_release(value.corpus_id, value.release_id, principal)
        self._dependencies(value.document_ids, principal)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return value

    def preview_memory(self, request, principal):
        principal = self._current_principal(principal)
        self._require_memory()
        request = MemorySaveRequest.model_validate(request)
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        self._dependencies(request.document_ids, principal)
        if request.audience and self.runtime.settings.mode == "shared":
            authorize = getattr(self.runtime.host_policy, "require_memory_share", None)
            if not callable(authorize):
                raise CapabilityUnavailableError("Host memory sharing policy is not configured")
            authorize(principal, request.audience)
        if request.origin == "derived_answer":
            release, graph = self._pin_release("default", request.release_id, principal)
            facts = graph.assertions_by_ids(request.assertion_ids)
            if len(facts) != len(set(request.assertion_ids)) or any(
                f["state"] not in APPROVED
                or not set(f["document_ids"]) <= set(request.document_ids)
                for f in facts
            ):
                raise ValidationFailure(
                    "Saved answer does not retain all original assertion support"
                )
            if any(f["id"] not in self._spans(release, facts, principal) for f in facts):
                raise ValidationFailure("Saved answer has no exact original support")
        self._dependencies(request.document_ids, principal)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return {
            "content": request.content,
            "owner_id": principal.actor_id,
            "audience": request.audience,
            "origin": request.origin,
            "document_ids": request.document_ids,
            "retention": "until_deleted",
            "enabled": True,
        }

    def _memory_head(self, memory_id, principal, *, owner=False):
        principal = self._current_principal(principal)
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        self._require_memory()
        if self.runtime.ledger.get("memory_tombstone", memory_id, tenant=principal.tenant_id):
            raise InputValidationError("Memory is unavailable")
        row = self.runtime._get("memory_head", memory_id, principal)
        data = self._decode_memory(self._read(row["payload"], principal))
        principal = self._current_principal(principal)
        if (
            data.workspace_id != self.runtime.context(principal).workspace_id
            or data.tenant_id != principal.tenant_id
            or (
                data.owner_id != principal.actor_id
                and (owner or not set(data.audience).intersection(principal.security_terms))
            )
        ):
            raise SecurityPolicyError("Memory access denied")
        self._dependencies(data.document_ids, principal)
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        if self.runtime.ledger.get("memory_tombstone", memory_id, tenant=principal.tenant_id):
            raise InputValidationError("Memory is unavailable")
        return row, data

    def save_memory(self, request, principal, *, memory_id=None):
        principal = self._current_principal(principal)
        request = MemorySaveRequest.model_validate(request)
        self.preview_memory(request, principal)
        runtime = self.runtime
        workspace = runtime.context(principal).workspace_id
        logical = memory_id or identifier(
            "memory", principal.tenant_id, workspace, principal.actor_id, request.idempotency_key
        )
        receipt_id = identifier("memory-request", logical, request.idempotency_key)
        with runtime.ledger.corpus_guard(principal.tenant_id, logical, exclusive=True):
            if runtime.ledger.get("memory_tombstone", logical, tenant=principal.tenant_id):
                raise ConflictError("Deleted memory cannot be revived by retry")
            # Receipt hits must satisfy the same owner boundary as a fresh
            # update; idempotency keys are retry identities, not credentials.
            previous = None
            if memory_id:
                _, previous = self._memory_head(logical, principal, owner=True)
            receipt = runtime.ledger.get("memory_request", receipt_id, tenant=principal.tenant_id)
            if receipt:
                if receipt["payload"]["request_digest"] != digest(request):
                    raise ConflictError("Memory idempotency key was reused with different content")
                data = MemoryRecord.model_validate_json(
                    runtime.artifacts.get(
                        ArtifactRef.model_validate(receipt["payload"]["artifact"])
                    )
                )
            else:
                head = runtime.ledger.get("memory_head", logical, tenant=principal.tenant_id)
                version = 1
                if memory_id:
                    if previous is None:
                        raise SecurityPolicyError("Memory update lost its ownership admission")
                    if request.expected_version != previous.version:
                        raise ConflictError("Memory update requires the current expected version")
                    version = previous.version + 1
                elif head:
                    raise ConflictError("Memory already exists")
                data = MemoryRecord(
                    id=logical,
                    record_id=identifier("memory-version", logical, version),
                    version=version,
                    tenant_id=principal.tenant_id,
                    workspace_id=workspace,
                    owner_id=principal.actor_id,
                    created_at=datetime.now(UTC),
                    **request.model_dump(
                        exclude={
                            "idempotency_key",
                            "explicit_capture",
                            "expires_at",
                            "expected_version",
                        }
                    ),
                )
                artifact = runtime.artifacts.put(
                    data.model_dump_json().encode(),
                    tenant_id=principal.tenant_id,
                    kind="memory-versions",
                    content_type="application/json",
                )
                runtime._save(
                    "memory_request",
                    receipt_id,
                    {
                        "request_digest": digest(request),
                        "artifact": artifact.model_dump(),
                        "memory_id": logical,
                        "record_id": data.record_id,
                        "owner_id": data.owner_id,
                        "workspace_id": data.workspace_id,
                    },
                    principal,
                    expected_revision=0,
                    parents=[logical],
                )
            # Semantic record identity is the immutable version, not the mutable logical ID.
            value = {**data.model_dump(mode="json"), "id": data.record_id, "memory_id": logical}
            ref = self._put(value, "memory", principal, family="memory")
            ref = {**ref, "memory_id": logical, "version": data.version, "owner_id": data.owner_id}
            head = runtime.ledger.get("memory_head", logical, tenant=principal.tenant_id)
            locators = []
            if head is None or head["payload"]["version"] < data.version:
                locators.append(
                    dict(
                        kind="memory_head",
                        id=logical,
                        payload=ref,
                        expected_revision=head["revision"] if head else 0,
                        parents=[data.record_id],
                    )
                )
            version_ref = runtime.ledger.get(
                "memory_version", data.record_id, tenant=principal.tenant_id
            )
            if not version_ref:
                locators.append(
                    dict(
                        kind="memory_version",
                        id=data.record_id,
                        payload=ref,
                        expected_revision=0,
                        parents=[logical],
                    )
                )
            if locators:
                claim = getattr(runtime._execution, "claim", None)
                if claim is not None:
                    runtime.ledger.commit_claim(claim, records=locators, actor=principal.actor_id)
                else:
                    runtime.ledger.put_records(
                        locators, tenant=principal.tenant_id, actor=principal.actor_id
                    )
            from .knowledge_projections import KnowledgeProjections

            if head is None or head["payload"]["version"] <= data.version:
                KnowledgeProjections(runtime).index_memory(data, principal)
            self._dependencies(data.document_ids, principal)
            return data

    def update_memory(self, memory_id, request, principal):
        return self.save_memory(request, principal, memory_id=memory_id)

    def search_memory(self, request, principal):
        principal = self._current_principal(principal)
        self._require_memory()
        request = MemorySearchRequest.model_validate(request)
        runtime = self.runtime
        epoch = runtime.authorization.epoch(principal.tenant_id)
        items, scanned, complete = [], 0, True
        from .knowledge_projections import KnowledgeProjections

        projections = KnowledgeProjections(runtime)
        mode = "native_lexical"
        using_projection = projections.available and bool(request.query.strip())
        if using_projection:
            candidates = projections.memory_candidates(request.query, principal, limit=100)
            complete = candidates["complete"]
            mode = candidates.get("mode", "bm25")
            rows = [
                {"id": h["logical_id"], "record_id": h["record_id"]} for h in candidates["hits"]
            ]
        else:
            rows = runtime._iter_records("memory_head", principal)
        seen = set()
        for row in rows:
            if row["id"] in seen:
                continue
            scanned += 1
            if scanned > 2000:
                complete = False
                break
            try:
                _, data = self._memory_head(row["id"], principal)
            except (InputValidationError, SecurityPolicyError):
                continue
            if using_projection and row["record_id"] != data.record_id:
                continue
            if data.agent_id is not None and data.agent_id != request.agent_id:
                continue
            if data.session_id is not None and data.session_id != request.session_id:
                continue
            if (
                not using_projection
                and request.query
                and request.query.casefold() not in data.content.casefold()
            ):
                continue
            seen.add(row["id"])
            items.append(data)
            if len(items) > request.limit:
                items.pop()
                complete = False
                break
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        if runtime.adapters.memory is not None:
            from ..knowledge import MemorySelection

            selector = runtime.adapters.memory
            selection = MemorySelection.model_validate(
                getattr(selector, "select", selector)(
                    records=deepcopy(tuple(items)), query=request.query, limit=request.limit
                )
            )
            allowed = {m.record_id: m for m in items}
            if len(set(selection.record_ids)) != len(selection.record_ids) or not set(
                selection.record_ids
            ) <= set(allowed):
                raise ValidationFailure("Memory selector introduced an unauthorized version")
            complete = complete and len(selection.record_ids) == len(items)
            items = [allowed[id] for id in selection.record_ids]
        for item in items:
            _, current = self._memory_head(item.id, principal)
            if current.version != item.version:
                raise ConflictError("Memory changed during retrieval; retry")
        runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return {"items": items, "complete": complete, "retrieval_mode": mode}

    def memory_history(self, memory_id, principal):
        principal = self._current_principal(principal)
        self._require_memory()
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        if self.runtime.ledger.get("memory_tombstone", memory_id, tenant=principal.tenant_id):
            return {"items": [], "complete": True}
        self._memory_head(memory_id, principal, owner=True)
        items = []
        for row in self.runtime._iter_records("memory_version", principal):
            if row["payload"].get("memory_id") != memory_id:
                continue
            data = self._decode_memory(self._read(row["payload"], principal))
            items.append(data)
            if len(items) >= 200:
                self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
                return {"items": sorted(items, key=lambda m: m.version), "complete": False}
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        return {"items": sorted(items, key=lambda m: m.version), "complete": True}

    @staticmethod
    def _decode_memory(data):
        return MemoryRecord.model_validate(
            {
                **{k: v for k, v in data.items() if k != "memory_id"},
                "id": data.get("memory_id", data["id"]),
            }
        )

    def delete_memory(self, memory_id, principal):
        principal = self._current_principal(principal)
        runtime = self.runtime
        self._require_memory()
        old = runtime.ledger.get("memory_tombstone", memory_id, tenant=principal.tenant_id)
        if old:
            if (
                old["payload"]["owner_id"] != principal.actor_id
                or old["payload"].get("workspace_id") != runtime.context(principal).workspace_id
            ):
                raise SecurityPolicyError("Memory deletion denied")
            return old["payload"]
        head = runtime.ledger.get("memory_head", memory_id, tenant=principal.tenant_id)
        if head:
            # Deletion needs ownership, never permission to disclose the old
            # content. Revoked supporting sources must not trap private data.
            expected_graph = identifier(
                "memory", principal.tenant_id, runtime.context(principal).workspace_id, "default"
            )
            if (
                head["payload"].get("owner_id") != principal.actor_id
                or head["payload"]["graph"] != expected_graph
            ):
                raise SecurityPolicyError("Memory deletion denied")
        else:
            owned = False
            for index, entry in enumerate(runtime._iter_records("memory_request", principal)):
                if index >= 10000:
                    raise ValidationFailure("Memory capture lookup exceeds its partition budget")
                if entry["payload"].get("memory_id") == memory_id:
                    data = MemoryRecord.model_validate_json(
                        runtime.artifacts.get(
                            ArtifactRef.model_validate(entry["payload"]["artifact"])
                        )
                    )
                    if (
                        data.owner_id == principal.actor_id
                        and data.workspace_id == runtime.context(principal).workspace_id
                    ):
                        owned = True
                        break
            if not owned:
                raise SecurityPolicyError("Memory deletion denied")
        with runtime.ledger.corpus_guard(principal.tenant_id, memory_id, exclusive=True):
            tombstone = {
                "id": memory_id,
                "owner_id": principal.actor_id,
                "state": "deleted",
                "purge_state": "pending",
                "retention": "until_deleted",
                "workspace_id": runtime.context(principal).workspace_id,
            }
            with runtime.ledger._write_transaction() as connection:
                runtime.ledger._put_record(
                    connection,
                    "memory_tombstone",
                    memory_id,
                    tombstone,
                    tenant=principal.tenant_id,
                    expected_revision=0,
                    parents=[memory_id],
                    actor=principal.actor_id,
                )
                runtime.ledger._put_record(
                    connection,
                    "authorization",
                    "epoch",
                    {},
                    tenant=principal.tenant_id,
                    actor=principal.actor_id,
                )
                runtime.ledger._enqueue_record(
                    connection,
                    identifier("memory-purge", principal.tenant_id, memory_id),
                    principal.tenant_id,
                    runtime.memory_purge_queue,
                    {"memory_id": memory_id, "principal": principal.model_dump()},
                )
        return tombstone
