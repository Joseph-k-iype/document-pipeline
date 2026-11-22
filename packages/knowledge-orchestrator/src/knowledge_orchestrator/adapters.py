"""Explicit, source-preserving adapters for the independent processing SDKs.

Only parsing and structural chunking are enabled without injected services.
Generic evaluator callbacks receive ``(chunked, *, context, config)``. Existing
entity-extract evaluators receive their ordinary labeled-data arguments in config.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Mapping
from dataclasses import fields, is_dataclass, replace

from chunk_embed.client import ChunkingClient, ChunkingResult
from chunk_embed.documents import ChunkDocument
from document_parser.client import ParserClient, ParseResult
from pydantic import BaseModel, Field

from .contracts import Evaluation, GateResult, StepSpec, WorkflowDefinition, digest
from .plugins import PluginRegistry, StepPlugin


class SourceRichChunkingResult(ChunkingResult):
    """Retain the original SDK source document across JSON checkpoints."""

    source_document: ChunkDocument | None = Field(default=None, exclude=False)
    source_status: str = "complete"
    source_findings: tuple[dict, ...] = ()
    source_pages_complete: bool = True


def _identity(value):
    """Bound configuration identities; infrastructure and credentials are excluded."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif is_dataclass(value):
        value = {f.name: getattr(value, f.name) for f in fields(value)}
    if isinstance(value, Mapping):
        return {
            str(k): _identity(v)
            for k, v in value.items()
            if str(k).lower()
            not in {"api_key", "password", "authorization", "secret", "access_token", "api_key_env"}
        }
    if isinstance(value, (list, tuple)):
        return [_identity(v) for v in value]
    return {"type": f"{type(value).__module__}.{type(value).__qualname__}"}


def _producer(client):
    identity = {
        "type": f"{type(client).__module__}.{type(client).__qualname__}",
        "config": _identity(getattr(client, "config", None)),
    }
    for attr in (
        "revision",
        "configuration_digest",
        "capabilities",
        "descriptors",
        "model",
        "base_url",
        "max_output_tokens",
    ):
        item = getattr(client, attr, None)
        if item is not None:
            if callable(item) and attr in {"capabilities", "descriptors"}:
                item = item()
            if not callable(item):
                identity[attr] = _identity(item)
    for attr in ("provider", "registry", "embeddings", "metrics", "strategies"):
        item = getattr(client, attr, None)
        if item is not None:
            identity[attr] = (
                _identity(item) if attr in {"metrics", "strategies"} else _producer(item)
            )
    if inspect.isfunction(client):
        identity["callable"] = f"{client.__module__}.{client.__qualname__}"
        identity["implementation"] = digest(
            {"code": client.__code__.co_code.hex(), "constants": repr(client.__code__.co_consts)}
        )
    return identity


def _configured(client, overrides):
    if not overrides:
        return client
    clone = copy.copy(client)
    config = getattr(client, "config", None)
    if isinstance(config, BaseModel):
        clone.config = type(config).model_validate({**config.model_dump(), **overrides})
    elif is_dataclass(config) and not isinstance(config, type):
        clone.config = replace(config, **overrides)
    elif isinstance(config, dict):
        clone.config = {**config, **overrides}
    else:
        raise ValueError("Injected SDK client requires a typed config to accept overrides")
    return clone


async def _call(function, *args, **kwargs):
    if inspect.iscoroutinefunction(function):
        return await function(*args, **kwargs)
    value = await asyncio.to_thread(function, *args, **kwargs)
    return await value if inspect.isawaitable(value) else value


def _chunked(value):
    if isinstance(value, SourceRichChunkingResult):
        return value
    if isinstance(value, ChunkingResult):
        return SourceRichChunkingResult(**value.model_dump(), source_document=value.source_document)
    return SourceRichChunkingResult.model_validate(value)


def _structural(value):
    from chunk_embed.conformance import validate_chunk_set
    from chunk_embed.errors import ValidationFailure

    source = value.source_document
    complete = (
        source is not None
        and value.source_status == "complete"
        and bool(source.blocks)
        and bool(value.chunk_set.chunks)
    )
    if complete:
        try:
            validate_chunk_set(
                source, value.chunk_set, options=value.resolved_config.legacy_options()
            ).raise_for_errors()
        except (ValueError, ValidationFailure):
            complete = False
    return Evaluation(
        eligible=complete,
        gates=(GateResult(id="source_and_chunks_complete", passed=complete),),
        diagnostics=("semantic_gates_unavailable",),
    )


def _lifecycle_evaluation(result, config):
    records = result.metadata.records
    definitions = {
        r.id: r for r in records if getattr(r, "record_type", None) == "metric_definition"
    }
    runs = [r for r in records if getattr(r, "record_type", None) == "eval_run"]
    if not runs:
        raise ValueError("Evaluator returned no evaluation run")
    run = runs[-1]
    gates = []
    category = config.get("category", "extraction")
    category = "retrieval" if category in {"retrieval_evidence", "answer_quality"} else category
    for score in run.results:
        definition = definitions[score.metric_id]
        threshold = config.get("thresholds", {}).get(definition.name, definition.threshold)
        passed = (
            None
            if threshold is None or score.denominator == 0
            else (
                score.value <= threshold
                if definition.direction == "lower"
                else score.value >= threshold
            )
        )
        if score.failures or run.state != "complete":
            passed = False
        # A configured model judge remains a model assessment, even with labeled inputs.
        basis = "model" if run.judge_ref else "benchmark"
        gates.append(
            GateResult.model_validate(
                {
                    "id": definition.name,
                    "category": category,
                    "passed": passed,
                    "basis": basis,
                    "value": score.value,
                    "evaluator_revision": definition.scorer_revision,
                    "evidence_refs": (
                        run.id,
                        run.dataset_ref,
                        run.dataset_revision,
                        run.label_revision,
                    ),
                }
            )
        )
    return Evaluation(
        eligible=run.state == "complete", gates=tuple(gates), dataset_ref=run.dataset_ref
    )


def builtin_registry(
    *,
    parser=None,
    chunking=None,
    embeddings=None,
    extraction=None,
    evaluator=None,
    ontology=None,
    class_uris=None,
):
    parser, chunking = parser or ParserClient(), chunking or ChunkingClient()
    candidates = getattr(getattr(parser, "registry", None), "candidates", lambda: ())()
    engine = getattr(getattr(parser, "config", None), "engine", None)
    if any(
        getattr(candidate, "supports_attempt_observer", True) is False
        and (engine is None or candidate.capabilities.engine_id == engine)
        for candidate in candidates
    ):
        raise ValueError(
            "Unsupported governed parser: subprocess bridges cannot relay protected attempt capture"
        )
    registry = PluginRegistry()

    async def parse(inputs, context, config):
        config = dict(config)
        media_type = config.pop("media_type", "text/plain")
        state: dict = context.state() if hasattr(context, "state") else {}
        annotations = state.get("context", {}).get("annotations", {})
        options = {}
        if annotations.get("source_update"):
            from chunk_embed.provenance import SourceRecord

            media_type = annotations["source_media_type"]
            options = {
                "document_id": annotations["logical_document_id"],
                "source_records": (SourceRecord.model_validate(annotations["source_record"]),),
            }
        client = _configured(parser, config)
        method = getattr(client, "aparse", None) or client.parse
        return {
            "result": await _call(
                method,
                inputs["source"],
                context=context.sdk_context,
                media_type=media_type,
                **options,
            )
        }

    async def chunk(inputs, context, config):
        value = inputs["parsed"]
        value = value if isinstance(value, ParseResult) else ParseResult.model_validate(value)
        client = _configured(chunking, config)
        result = await _call(client.achunk, value.to_chunk_document(), context=context.sdk_context)
        return {
            "result": SourceRichChunkingResult(
                **result.model_dump(),
                source_document=result.source_document,
                source_status=value.document.quality.status,
                source_findings=tuple(
                    f.model_dump(mode="json") for f in value.document.quality.findings
                ),
                source_pages_complete=all(p.status == "accepted" for p in value.document.pages),
            )
        }

    async def embed(inputs, context, config):
        from chunk_embed.embeddings import EmbeddingClient, EmbeddingInput

        value = _chunked(inputs["chunked"])
        client = _configured(embeddings, config)
        if config and isinstance(client, EmbeddingClient):
            from chunk_embed.providers import HTTPProvider

            provider = embeddings.provider
            if isinstance(provider, HTTPProvider):
                provider = HTTPProvider(
                    client.config,
                    transport=provider.transport,
                    async_transport=provider.async_transport,
                )
            elif any(
                getattr(client.config, key) != getattr(embeddings.config, key)
                for key in ("provider", "model", "base_url", "dimensions")
            ):
                raise ValueError(
                    "Model identity overrides require a configurable HTTP embedding provider"
                )
            client = EmbeddingClient(
                client.config,
                provider=provider,
                cache=embeddings.cache,
                policy=embeddings.policy,
                sink=embeddings.sink,
                monitor=embeddings.monitor,
            )
        items = [
            EmbeddingInput(
                text=c.text,
                input_id=c.chunk_id,
                chunk_id=c.chunk_id,
                source_version_id=value.source_document.source.source_version_id,
                document_generation_id=value.chunk_set.document_generation_id,
                spans=tuple(c.spans),
                provenance=value.provenance,
            )
            for c in value.chunk_set.chunks
        ]
        return {"result": await _call(client.aembed_documents, items, context=context.sdk_context)}

    async def extract(inputs, context, config):
        client = _configured(extraction, config)
        provider_model = getattr(getattr(client, "provider", None), "capabilities", {}).get("model")
        if getattr(client.config, "model", None) and client.config.model != provider_model:
            raise ValueError("Extraction model override differs from injected provider")
        state: dict = context.state() if hasattr(context, "state") else {}
        annotations = state.get("context", {}).get("annotations", {})
        options = {"ontology": ontology, "class_uris": class_uris} if ontology is not None else {}
        if ontology is not None:
            await context.capture(
                "extraction_ontology",
                {
                    "ontology": ontology.model_dump(mode="json"),
                    "class_uris": class_uris,
                },
            )
        if annotations.get("source_update"):
            from entity_extract import ExtractionResult

            source = _chunked(inputs["chunked"]).source_document
            previous_id = annotations.get("previous_update_run")
            if previous_id:
                previous_report = context.orchestrator.get_report(
                    previous_id, tenant_id=context.tenant_id
                )
                outputs = context.orchestrator.result_outputs(
                    previous_report, tenant_id=context.tenant_id
                )
                previous = outputs.get(context.step_id + ".result")
                if previous is not None:
                    previous = (
                        previous
                        if isinstance(previous, ExtractionResult)
                        else ExtractionResult.model_validate(previous)
                    )
                    plan = await client.aplan_incremental(
                        previous, source, context=context.sdk_context, **options
                    )
                    await context.capture("incremental_update_plan", plan)
                    outcome = await client.aextract_incremental(
                        previous, source, plan=plan, context=context.sdk_context, **options
                    )
                    await context.capture("incremental_change_proposals", outcome.changes)
                    return {"result": outcome.result}
            return {
                "result": await _call(
                    client.aextract, source, context=context.sdk_context, **options
                )
            }
        return {
            "result": await _call(
                client.aextract, _chunked(inputs["chunked"]), context=context.sdk_context, **options
            )
        }

    async def evaluate(inputs, context, config):
        value = _chunked(inputs["chunked"])
        if evaluator is None:
            result = _structural(value)
        else:
            from entity_extract.evaluation import EvaluationClient

            if isinstance(evaluator, EvaluationClient):
                arguments = {k: v for k, v in config.items() if k != "thresholds"}
                predicted = arguments.pop("predicted", value)
                labeled = arguments.pop("labeled")
                raw = await _call(
                    evaluator.evaluate, predicted, labeled, context=context.sdk_context, **arguments
                )
                await context.capture("evaluation_evidence", raw)
                result = _lifecycle_evaluation(raw, config)
            else:
                raw = await _call(
                    getattr(evaluator, "evaluate", evaluator), value, context=context, config=config
                )
                await context.capture("evaluation_evidence", raw)
                result = (
                    raw
                    if isinstance(raw, Evaluation)
                    else _lifecycle_evaluation(raw, config)
                    if hasattr(raw, "metadata")
                    else Evaluation.model_validate(raw)
                )
        return {"evaluation": result}

    def register(id, execute, inputs, outputs, producer, resource="native"):
        from chunk_embed.embeddings import EmbeddingClient
        from entity_extract import ExtractionClient

        dependencies_complete = producer is None or type(producer) in (
            ParserClient,
            ChunkingClient,
            EmbeddingClient,
            ExtractionClient,
        )
        if id == "extract" and any(
            getattr(producer, name, None)
            for name in (
                "planner",
                "verifier",
                "resolver",
                "context_reader",
                "ontology_retriever",
                "strategies",
            )
        ):
            dependencies_complete = False
        captures: tuple[str, ...] = ("step_input", "step_output")
        if resource == "model":
            captures += ("request", "response")
            from chunk_embed.providers import HTTPProvider
            from entity_extract.providers import HTTPCompletionProvider

            if isinstance(
                getattr(producer, "provider", None), (HTTPProvider, HTTPCompletionProvider)
            ):
                captures += ("request.http", "response.http")
        registry.register(
            StepPlugin(
                id=id,
                revision=str(getattr(producer, "revision", "1")),
                execute=execute,
                inputs=inputs,
                outputs=outputs,
                resource=resource,
                configuration_digest=digest(
                    {
                        "producer": _producer(producer),
                        "ontology": ontology.model_dump(mode="json"),
                        "class_uris": class_uris,
                    }
                )
                if id == "extract" and ontology is not None
                else digest(_producer(producer)),
                captures=captures,
                dependencies_complete=dependencies_complete,
            )
        )

    register("parse", parse, {"source": "bytes"}, {"result": "parsed"}, parser)
    register("chunk", chunk, {"parsed": "parsed"}, {"result": "chunked"}, chunking)
    if embeddings is not None:
        register(
            "embed", embed, {"chunked": "chunked"}, {"result": "embedded"}, embeddings, "model"
        )
    if extraction is not None:
        register(
            "extract",
            extract,
            {"chunked": "chunked"},
            {"result": "extraction"},
            extraction,
            "model",
        )
    register("evaluate", evaluate, {"chunked": "chunked"}, {"evaluation": "evaluation"}, evaluator)
    return registry


def default_workflow(*, include_embeddings=False, include_extraction=False):
    steps = [
        StepSpec(
            id="parse", plugin="parse", inputs={"source": "$source"}, outputs={"result": "parsed"}
        ),
        StepSpec(
            id="chunk",
            plugin="chunk",
            inputs={"parsed": "parse.result"},
            outputs={"result": "chunked"},
        ),
    ]
    if include_embeddings:
        steps.append(
            StepSpec(
                id="embed",
                plugin="embed",
                inputs={"chunked": "chunk.result"},
                outputs={"result": "embedded"},
            )
        )
    if include_extraction:
        steps.append(
            StepSpec(
                id="extract",
                plugin="extract",
                inputs={"chunked": "chunk.result"},
                outputs={"result": "extraction"},
            )
        )
    steps.append(
        StepSpec(
            id="evaluate",
            plugin="evaluate",
            inputs={"chunked": "chunk.result"},
            outputs={"evaluation": "evaluation"},
            after=tuple(s.id for s in steps if s.id in {"embed", "extract"}),
        )
    )
    return WorkflowDefinition(id="document-knowledge", steps=tuple(steps))
