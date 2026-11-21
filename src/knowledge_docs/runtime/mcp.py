"""Transport-neutral read-only knowledge tools, without a mandatory MCP package.

A host binds its authenticated Principal before dispatch. A transport may publish
``list_tools`` and pass JSON arguments to ``call_tool``; this module implements
neither authentication nor an internet-facing MCP transport. All reads delegate
to the same runtime services, authorization and current permission epoch.
"""

import json

from pydantic import Field, ValidationError, model_validator

from ..contracts import Contract, DocumentArtifact
from ..errors import (
    ConflictError,
    InputValidationError,
    ResourceLimitError,
    SecurityPolicyError,
    ValidationFailure,
)
from ..knowledge import ContextBundle, ContextRequest, SourceSpan
from .security import Principal


class DiscoveryRequest(Contract):
    cursor: str | None = Field(default=None, max_length=16384)
    limit: int = Field(default=20, ge=1, le=100, strict=True)


class EvidenceRequest(Contract):
    document_id: str = Field(min_length=1, max_length=256)
    generation_id: str = Field(min_length=1, max_length=256)
    block_id: str = Field(min_length=1, max_length=256)
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    max_codepoints: int = Field(default=24000, ge=1, le=24000, strict=True)
    max_utf8_bytes: int = Field(default=96000, ge=4, le=96000, strict=True)

    @model_validator(mode="after")
    def interval(self):
        if self.end <= self.start:
            raise ValueError("Evidence requires a nonempty half-open original Unicode interval")
        if self.end - self.start > self.max_codepoints:
            raise ValueError("Evidence interval exceeds its native character budget")
        return self


TOOLS: dict[str, tuple[type[Contract], str]] = {
    "knowledge_discover": (
        DiscoveryRequest,
        "Discover available read tools and a bounded page of currently authorized documents.",
    ),
    "knowledge_context": (
        ContextRequest,
        "Assemble bounded governed context using current source permissions and pinned release evidence. Memory and external processing remain opt-in.",
    ),
    "knowledge_evidence": (
        EvidenceRequest,
        "Read an exact bounded original-block Unicode interval from an explicit document generation, with its original evidence regions.",
    ),
}


class ReadOnlyKnowledgeMCP:
    """Expose only discovery, context and original evidence for a bound principal."""

    def __init__(self, runtime, principal, *, max_response_bytes=384000):
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or not 1024 <= max_response_bytes <= 1_000_000
        ):
            raise ValueError("Read-only MCP response budget must be 1024..1000000 native bytes")
        self.runtime = runtime
        self.principal = Principal.model_validate(
            principal.model_dump() if isinstance(principal, Principal) else principal
        )
        self.max_response_bytes = max_response_bytes

    def list_tools(self):
        return [
            dict(
                name=name,
                description=description,
                inputSchema=model.model_json_schema(),
                annotations=dict(
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=name == "knowledge_context",
                ),
            )
            for name, (model, description) in TOOLS.items()
        ]

    def _current_principal(self):
        principal = self.principal
        policy = getattr(self.runtime, "host_policy", None)
        if policy is not None and callable(getattr(policy, "resolve_principal", None)):
            principal = Principal.model_validate(policy.resolve_principal(principal))
            if (principal.tenant_id, principal.actor_id) != (
                self.principal.tenant_id,
                self.principal.actor_id,
            ):
                raise SecurityPolicyError("Authenticated read-only tool identity changed")
        return principal

    async def call_tool(self, name, arguments=None):
        """Return MCP-shaped structured/text content; typed policy errors propagate."""
        if name not in TOOLS:
            raise SecurityPolicyError("Read-only knowledge tools do not permit this operation")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise InputValidationError("Read-only knowledge tool arguments require a JSON object")
        model = TOOLS[name][0]
        try:
            request = model.model_validate(arguments)
        except ValidationError as exc:
            raise InputValidationError(
                "Read-only knowledge tool arguments violate their bounded schema"
            ) from exc
        principal = self._current_principal()
        epoch = self.runtime.authorization.epoch(principal.tenant_id)
        if name == "knowledge_discover":
            value = self._discover(request, principal)
        elif name == "knowledge_context":
            raw = await self.runtime.assemble_context(request, principal)
            try:
                bundle = ContextBundle.model_validate(
                    raw.model_dump() if isinstance(raw, ContextBundle) else raw
                )
            except ValidationError as exc:
                raise ValidationFailure(
                    "Runtime context does not satisfy its typed contract"
                ) from exc
            for item in bundle.items:
                for document_id in {
                    *item.document_ids,
                    *(span.document_id for span in item.evidence),
                }:
                    self.runtime.authorization.require_document(principal, document_id)
            value = bundle.model_dump(mode="json")
        else:
            value = self._evidence(request, principal)
        current = self._current_principal()
        if current != principal:
            raise SecurityPolicyError(
                "Authenticated read permissions changed during tool execution"
            )
        self.runtime.authorization.check_epoch(principal.tenant_id, epoch)
        text = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        result = dict(
            content=[dict(type="text", text=text)], structuredContent=value, isError=False
        )
        size = len(
            json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
                "utf-8"
            )
        )
        if size > self.max_response_bytes:
            raise ResourceLimitError("Read-only knowledge response exceeds its native byte budget")
        return result

    def _discover(self, request, principal):
        page = self.runtime.documents_page(principal, cursor=request.cursor, limit=request.limit)
        allowed = {"id", "name", "media_type", "status", "generation_id", "extraction_state"}
        items = []
        for document in page["items"]:
            self.runtime.authorization.require_document(principal, document["id"])
            items.append({key: value for key, value in document.items() if key in allowed})
        capabilities = self.runtime.capabilities(principal).get("knowledge", {})
        # Only boolean feature availability is part of this discovery view.
        capabilities = {
            key: value for key, value in capabilities.items() if isinstance(value, bool)
        }
        return dict(
            tools=self.list_tools(),
            knowledge=capabilities,
            documents=dict(
                items=items,
                next_cursor=page.get("next_cursor"),
                complete=page["complete"],
                snapshot_id=page.get("snapshot_id"),
                consistency=page.get("consistency"),
            ),
        )

    def _evidence(self, request, principal):
        self.runtime.authorization.require_document(principal, request.document_id)
        payload = self.runtime.document(request.document_id, principal)
        try:
            document = DocumentArtifact.model_validate(payload["document"])
        except (ValidationError, KeyError, TypeError) as exc:
            raise ValidationFailure(
                "Original source document does not satisfy its contract"
            ) from exc
        if document.document_id != request.document_id:
            raise ValidationFailure("Original evidence belongs to another document")
        if document.generation_id != request.generation_id:
            raise ConflictError("Requested evidence generation is no longer current")
        block = next(
            (block for block in document.blocks if block.block_id == request.block_id), None
        )
        if (
            block is None
            or block.synthetic
            or not 0 <= request.start < request.end <= len(block.text)
        ):
            raise InputValidationError(
                "Requested evidence interval is absent from the original source"
            )
        quote = block.text[request.start : request.end]
        if len(quote.encode("utf-8")) > request.max_utf8_bytes:
            raise ResourceLimitError("Original evidence exceeds its native UTF-8 byte budget")
        refs = block.evidence_refs
        if not refs or len(refs) > 100:
            raise ResourceLimitError(
                "Original evidence references exceed their bounded span contract"
            )
        by_id = {value.evidence_id: value for value in document.evidence}
        if not set(refs) <= set(by_id):
            raise ValidationFailure("Original source evidence references are unresolved")
        span = SourceSpan(
            document_id=document.document_id,
            generation_id=document.generation_id,
            block_id=block.block_id,
            start=request.start,
            end=request.end,
            quote=quote,
            evidence_refs=refs,
        )
        self.runtime.authorization.require_document(principal, request.document_id)
        return dict(
            span=span.model_dump(mode="json"),
            evidence=[by_id[id].model_dump(mode="json") for id in refs],
        )
