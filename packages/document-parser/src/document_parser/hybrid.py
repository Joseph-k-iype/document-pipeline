"""Page-local routing with explicit subset artifacts and a new composite generation."""

import base64
import io

from chunk_embed.identity import digest, identifier
from chunk_embed.provenance import ArtifactVersion, DerivationMapping

from .contracts import (
    ContentBlock,
    Contract,
    DocumentArtifact,
    Page,
    ParseQualityReport,
    ParserCapabilities,
    QualityFinding,
)
from .errors import InputValidationError
from .validation import validate
from .workers import invoke


class PageSubsets(Contract):
    page_count: int
    pages: tuple[tuple[int, str], ...]


class SplitPDF:
    is_splitter = True

    def parse(self, payload, source, config):
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(io.BytesIO(payload))
        selected = config.target_pages or tuple(range(1, len(reader.pages) + 1))
        if any(p > len(reader.pages) for p in selected):
            raise InputValidationError("Requested page is outside the source")
        pages = []
        for number in sorted(selected):
            writer = PdfWriter()
            writer.add_page(reader.pages[number - 1])
            output = io.BytesIO()
            writer.write(output)
            pages.append((number, base64.b64encode(output.getvalue()).decode("ascii")))
        return PageSubsets(page_count=len(reader.pages), pages=tuple(pages))


def parse_hybrid(client, payload, source, config, session, remaining, cancel, profile=None):
    split = invoke(
        SplitPDF(),
        payload,
        source,
        config,
        remaining(),
        cancel,
        audit_session=session,
        action="split_pdf",
    )
    selected = tuple(number for number, _ in split.pages)
    children = []
    routes = []
    captured_id = identifier(
        "captured-artifact", source.document_id, source.sha256, source.media_type
    )
    for number, encoded in split.pages:
        remaining()
        subset = base64.b64decode(encoded, validate=True)
        sha = digest(subset)
        subset_artifact = ArtifactVersion(
            id=identifier("page-subset", source.sha256, number, sha),
            logical_artifact_id=source.document_id,
            artifact_kind="converted",
            content_sha256=sha,
            source_version_id=source.source_version_id,
            media_type="application/pdf",
            size_bytes=len(subset),
            tenant_id=session.context.tenant_id,
        )
        session.record(subset_artifact)
        session.edge(captured_id, subset_artifact.id, "subset_as")
        child_source = source.model_copy(
            update={"sha256": sha, "source_version_id": sha, "byte_size": len(subset)}
        )
        child_config = config.model_copy(update={"strategy": "auto", "target_pages": ()})
        child, attempts = client._route(
            subset,
            child_source,
            child_config,
            session,
            remaining,
            cancel,
            input_artifact_id=subset_artifact.id,
        )
        for attempt in attempts:
            routes.append({**attempt, "source_page": number})
        children.append((number, child, subset_artifact))
    gen = identifier(
        "composite-parse-v1", source.sha256, config, [(n, d.generation_id) for n, d, _ in children]
    )
    pages: list[Page] = []
    blocks: list[ContentBlock] = []
    tables, evidence = [], []
    findings: list[QualityFinding] = []
    producers = {}
    for number, child, artifact in children:
        session.edge(child.generation_id, gen, "assembled_as")
        producers[child.parser_id] = {
            "version": child.parser_version,
            "config_digest": child.config_digest,
        }
        bids = {
            b.block_id: identifier("composite-block", gen, number, b.block_id) for b in child.blocks
        }
        eids = {
            e.evidence_id: identifier("composite-evidence", gen, number, e.evidence_id)
            for e in child.evidence
        }
        tids = {
            t.table_id: identifier("composite-table", gen, number, t.table_id) for t in child.tables
        }
        pages.extend(p.model_copy(update={"page_number": number}) for p in child.pages)
        for ev in child.evidence:
            locator = {
                **ev.locator,
                "source_page_number": number,
                "subset_page_number": ev.page_number,
                "subset_artifact_id": artifact.id,
                "subset_sha256": artifact.content_sha256,
            }
            if locator.get("table_id") in tids:
                locator["table_id"] = tids[locator["table_id"]]
            evidence.append(
                ev.model_copy(
                    update={
                        "evidence_id": eids[ev.evidence_id],
                        "source_version_id": source.source_version_id,
                        "page_number": number,
                        "locator": locator,
                    }
                )
            )
        for block in child.blocks:
            blocks.append(
                block.model_copy(
                    update={
                        "block_id": bids[block.block_id],
                        "page_number": number,
                        "reading_order": len(blocks),
                        "evidence_refs": [eids[e] for e in block.evidence_refs],
                        "parent_section_id": None,
                        "section_path": [],
                        "extensions": {
                            **block.extensions,
                            "original_section_path": block.section_path,
                            "section_continuity": "page_local",
                        },
                    }
                )
            )
        for table in child.tables:
            tables.append(
                table.model_copy(
                    update={
                        "table_id": tids[table.table_id],
                        "block_id": bids[table.block_id],
                        "evidence_refs": [eids[e] for e in table.evidence_refs],
                        "cells": [
                            c.model_copy(
                                update={"evidence_refs": [eids[e] for e in c.evidence_refs]}
                            )
                            for c in table.cells
                        ],
                    }
                )
            )
        findings.extend(
            f.model_copy(update={"page_number": number}) for f in child.quality.findings
        )
        mapping = DerivationMapping(
            id=identifier("page-map", session.context.run_id, gen, number),
            run_id=session.context.run_id,
            operation_id=session.context.operation_id,
            input_ids=(artifact.id,),
            output_ids=tuple(bids.values()),
            transformation="page_parse",
            evidence_refs=tuple(eids.values()),
        )
        session.record(mapping)
        for bid in bids.values():
            session.edge(artifact.id, bid, "parsed_as")
    document = DocumentArtifact(
        schema_version="1.1",
        document_id=source.document_id,
        generation_id=gen,
        source=source,
        parser_id="hybrid",
        parser_version="1",
        config_digest=digest(config),
        pages=pages,
        blocks=blocks,
        tables=tables,
        evidence=evidence,
        quality=ParseQualityReport(
            status="partial"
            if any(d.quality.status != "complete" for _, d, _ in children)
            else "complete",
            findings=findings,
        ),
        extensions={
            "composite_producers": producers,
            "source_page_count": split.page_count,
            "selected_pages": sorted(selected),
            "section_continuity": "page_local",
            "cross_page_table_joining": False,
        },
    )
    validate(
        document,
        source,
        config,
        ParserCapabilities(
            engine_id="hybrid",
            version="1",
            formats=["application/pdf"],
            tables=True,
            bounding_boxes=True,
        ),
        page_count=split.page_count,
    )
    return document, routes
