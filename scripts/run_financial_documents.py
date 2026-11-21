"""Run public financial PDFs with the configured SDK, real stores and real models.

Inputs must already be downloaded and ontology dependencies locally pinned.
The isolated tenant is persistent for inspection. This is not accuracy qualification.
"""

import argparse
import hashlib
import json
import time
import uuid
from pathlib import Path

from knowledge_docs.runtime.client import DocumentRuntime, RuntimeSettings
from knowledge_docs.runtime.security import Principal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default=".env")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--ontology", type=Path, required=True, help="closure-manifest.json")
    parser.add_argument("--documents", type=Path, nargs="+", required=True)
    parser.add_argument("--class-uri", action="append", help="exact class scope; omitted means all")
    parser.add_argument("--parser", default="docling")
    parser.add_argument("--output-limit", type=int, default=8192, choices=[4096, 8192, 16384])
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--allow-external-processing", action="store_true", required=True)
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    state_path = args.root / "run.json"
    state = (
        json.loads(state_path.read_text())
        if state_path.exists()
        else {
            "tenant_id": "finance_validation_" + uuid.uuid4().hex,
            "actor_id": "finance-validation",
            "started": time.time(),
            "jobs": [],
        }
    )
    settings = RuntimeSettings.from_env(args.env).model_copy(
        update={
            "data_dir": args.root / "runtime",
            "job_queue": state["tenant_id"],
            "concurrency": 2,
            "model_concurrency": 4,
        }
    )
    runtime = DocumentRuntime(settings)
    actor = Principal(
        tenant_id=state["tenant_id"],
        actor_id=state["actor_id"],
        roles=["operator", "curator", "viewer"],
    )
    if runtime.provider is None or not hasattr(runtime.provider, "config"):
        parser.error("Configure the OpenRouter provider in .env")
    runtime.provider.config = runtime.provider.config.model_copy(
        update={
            "max_completion_tokens": args.output_limit,
        }
    )
    if not state["jobs"]:
        manifest = json.loads(args.ontology.read_text())
        if not manifest["closure_complete"] or manifest["failures"]:
            parser.error("The pinned ontology import closure is incomplete")
        dependencies = {}
        root_payload = None
        for item in manifest["files"]:
            path = (args.ontology.parent / item["turtle"]).resolve()
            if not path.is_relative_to(args.ontology.parent.resolve()):
                parser.error("Ontology manifest path escapes its bundle")
            payload = path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != item["turtle_sha256"]:
                parser.error("Ontology artifact checksum differs")
            if item["iri"] == manifest["root"]:
                root_payload = payload
            else:
                dependencies[item["iri"]] = payload.decode("utf-8")
        if root_payload is None:
            parser.error("Ontology manifest has no root")
        ontology = runtime.upload_ontology(
            "FIBO-FinancialServicesEntities-2026Q3.ttl",
            root_payload,
            actor,
            name="FIBO pinned financial validation",
            dependencies=dependencies,
        )
        state.update(
            ontology_version_id=ontology["version_id"],
            model=settings.openrouter_model,
            output_limit=args.output_limit,
            native_extraction=settings.extraction_options.model_dump(),
            source_files=[],
        )
        for path in args.documents:
            payload = path.read_bytes()
            state["source_files"].append(
                {"name": path.name, "sha256": hashlib.sha256(payload).hexdigest()}
            )
            for mode in ["open", "guided"]:
                job = runtime.submit_files(
                    [(mode + "-" + path.name, "application/pdf", payload)],
                    actor,
                    allow_external_processing=True,
                    parser=args.parser,
                    ontology_version_id=ontology["version_id"] if mode == "guided" else None,
                    extraction_scope={"class_uris": args.class_uri} if mode == "guided" else None,
                )[0]
                state["jobs"].append({**job, "mode": mode})
        state_path.write_text(json.dumps(state, indent=2))
    elif args.retry:
        for index, job in enumerate(state["jobs"]):
            current = runtime.ledger.get("job", job["id"], tenant=actor.tenant_id)["payload"]
            if current["state"] == "failed":
                state["jobs"][index] = {**runtime.retry_job(job["id"], actor), "mode": job["mode"]}
        state_path.write_text(json.dumps(state, indent=2))
    for _ in range(16):
        runtime.run_pending()
        results = []
        for job in state["jobs"]:
            current = runtime.ledger.get("job", job["id"], tenant=actor.tenant_id)["payload"]
            result = {
                key: current.get(key)
                for key in ["id", "document_id", "name", "state", "stage", "error"]
            }
            result["mode"] = job["mode"]
            try:
                document = runtime.document(job["document_id"], actor)
                (args.root / (job["document_id"] + ".document.json")).write_text(
                    json.dumps(document, indent=2)
                )
                result["quality"] = document["metadata"]["quality"]
                candidates = runtime.candidate_details(job["document_id"], actor)
                (args.root / (job["document_id"] + ".candidates.json")).write_text(
                    candidates.model_dump_json(indent=2)
                )
                result.update(
                    entities=len(candidates.entities),
                    assertions=len(candidates.assertions),
                    complete=candidates.complete,
                    windows=len(candidates.window_manifest),
                    usage=candidates.usage,
                )
            except Exception as exc:
                result["inspection_error"] = type(exc).__name__
            results.append(result)
        state.update(
            results=results,
            elapsed_seconds=time.time() - state["started"],
            semantic_accuracy_qualified=False,
            automatic_approval_enabled=False,
        )
        state_path.write_text(json.dumps(state, indent=2))
        print(json.dumps(results, indent=2), flush=True)
        if all(item["state"] in ["complete", "failed", "cancelled"] for item in results):
            raise SystemExit(0 if all(item["state"] == "complete" for item in results) else 2)
        time.sleep(2)
    raise SystemExit(
        "Validation remained queued; inspect durable jobs and retry without recapturing"
    )


if __name__ == "__main__":
    main()
