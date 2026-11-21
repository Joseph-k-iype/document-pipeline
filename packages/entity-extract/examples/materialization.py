"""Offline exact-plan recovery mechanics with explicitly nondurable memory stores."""

import argparse
import json
from pathlib import Path

from chunk_embed.provenance import ExecutionContext
from entity_extract import ExtractionClient
from entity_extract.graphs.memory import MemoryGraph
from entity_extract.materialization import MemoryWritePlanStore
from entity_extract.writing import reconcile_write, recover_write
from pipeline import FixtureCompletion


def run(output=None):
    graph = MemoryGraph("example-recovery")
    plans = MemoryWritePlanStore(tenant_id="example")
    client = ExtractionClient(
        {"strategy": "llm_joint"},
        provider=FixtureCompletion(),
        graph=graph,
        write_plan_store=plans,
    )
    result = client.extract("Alice works at Acme.", context=ExecutionContext(tenant_id="example"))
    written = client.write(result)
    before = graph.head()["revision"]
    # A fresh SDK client reads the accepted exact plan and authoritative markers.
    recovered = recover_write(
        ExtractionClient(graph=graph),
        written.plan_id,
        plan_store=plans,
        context=ExecutionContext(tenant_id="example"),
    )
    status = reconcile_write(
        ExtractionClient(graph=graph),
        written.plan_id,
        plan_store=plans,
        context=ExecutionContext(tenant_id="example"),
    )
    assert graph.head()["revision"] == before
    assert recovered.receipts == written.receipts
    assert not status.unobserved_operation_ids
    assert recovered.plan_durable is False
    if output:
        # Full plans contain source text; the caller chooses a protected location.
        destination = Path(output)
        destination.mkdir(parents=True, exist_ok=True)
        for name, model in (
            ("write_plan", plans.get(written.plan_id)),
            ("reconciliation", status),
        ):
            (destination / f"{name}.json").write_text(model.model_dump_json(indent=2) + "\n")
    return {
        "receipts": len(status.receipts),
        "reapplied_mutations": 0,
        "plan_durable": recovered.plan_durable,
        "coordination_durable": recovered.coordination_durable,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Explicit protected directory for full plan artifacts")
    print(json.dumps(run(parser.parse_args().output)))
