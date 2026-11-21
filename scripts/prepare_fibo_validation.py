"""Bounded provenance-preserving preparation of one pinned FIBO dependency closure.

No XML entity parser is enabled: only literal absolute-IRI namespace macros are
substituted once, after rejecting every other DTD construct.
"""

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

from pyoxigraph import (
    CanonicalizationAlgorithm,
    Dataset,
    NamedNode,
    RdfFormat,
    Triple,
    parse,
    serialize,
)

HERE = Path(".knowledge_docs/real-finance/ontology-financial-services").resolve()
CACHED_ORIGINALS = HERE / "original"
SOURCE = Path(".knowledge_docs/real-finance/sources/fibo-master_2026Q3").resolve()
FIBO = "https://spec.edmcouncil.org/fibo/ontology/"
COMMONS = "https://www.omg.org/spec/Commons/"
LCC = "https://www.omg.org/spec/LCC/"
COMMIT = "2d73435a4419b66b7c9f44cb9763e35fe8ac7890"
MAX_BYTES = 8 * 1024 * 1024
MAX_TRIPLES = 100000
MAX_DEPTH = 8
IMPORTS = NamedNode("http://www.w3.org/2002/07/owl#imports")
VERSION_IRI = NamedNode("http://www.w3.org/2002/07/owl#versionIRI")


def safe_namespace_macros(raw):
    text = raw.decode("utf-8")
    if "<!DOCTYPE" not in text:
        if "<!ENTITY" in text:
            raise ValueError("Entity declaration without the expected internal subset")
        return text
    matches = list(re.finditer(r"<!DOCTYPE\s+rdf:RDF\s*\[([\s\S]*?)\]\s*>", text))
    if len(matches) != 1 or text.count("<!DOCTYPE") != 1:
        raise ValueError("Only one internal RDF namespace macro subset is accepted")
    match = matches[0]
    subset = match.group(1)
    declaration = re.compile(
        r'<!ENTITY\s+([A-Za-z_][A-Za-z0-9_.-]*)\s+"(https?://[^"<>&%\s]+)"\s*>'
    )
    entities = {}
    for item in declaration.finditer(subset):
        name, value = item.groups()
        if name in entities:
            raise ValueError("Duplicate entity")
        entities[name] = value
    if declaration.sub("", subset).strip():
        raise ValueError("External, parameter, nested or non-IRI DTD constructs rejected")
    text = text[: match.start()] + text[match.end() :]
    # Single replacement pass; values cannot contain references by validation.
    text = re.sub(r"&([A-Za-z_][A-Za-z0-9_.-]*);", lambda m: entities.get(m[1], m[0]), text)
    remaining = set(re.findall(r"&([A-Za-z_][A-Za-z0-9_.-]*);", text))
    if remaining - {"amp", "lt", "gt", "apos", "quot"}:
        raise ValueError("Undeclared entity references")
    return text


def read_graph(raw, fmt, iri):
    data = safe_namespace_macros(raw) if fmt == "xml" else raw
    return set(
        parse(
            input=data,
            format=RdfFormat.RDF_XML if fmt == "xml" else RdfFormat.TURTLE,
            base_iri=iri,
            without_named_graphs=True,
            rename_blank_nodes=True,
        )
    )


def turtle_bytes(graph):
    triples = (Triple(q.subject, q.predicate, q.object) for q in graph)
    return serialize(triples, format=RdfFormat.TURTLE)


def objects(graph, predicate):
    return sorted({q.object.value for q in graph if q.predicate == predicate})


def canonical(graph):
    dataset = Dataset(graph)
    dataset.canonicalize(CanonicalizationAlgorithm.RDFC_1_0)
    return dataset


def verify_existing():
    """Read-only canonical comparison: never rewrites manifests or artifacts."""
    manifest = json.loads((HERE / "closure-manifest.json").read_text())
    report = []
    for item in manifest["files"]:
        original = (HERE / item["original"]).read_bytes()
        derived = (HERE / item["turtle"]).read_bytes()
        fmt = "xml" if item["original"].endswith(".rdf") else "turtle"
        left = canonical(read_graph(original, fmt, item["iri"]))
        right = canonical(read_graph(derived, "turtle", item["iri"]))
        same = left == right
        row = {
            "iri": item["iri"],
            "equivalent": same,
            "original_sha256_matches_manifest": hashlib.sha256(original).hexdigest()
            == item["sha256"],
            "turtle_sha256_matches_manifest": hashlib.sha256(derived).hexdigest()
            == item["turtle_sha256"],
        }
        if not same:
            # A small term-level diff is useful for explaining exact fidelity.
            # Canonical IDs can differ across changed graphs; never treat all
            # changed blank-node labels as independent semantic differences.
            row["original_only"] = [str(q) for q in set(left) - set(right)][:8]
            row["derived_only"] = [str(q) for q in set(right) - set(left)][:8]
        report.append(row)
    print(
        json.dumps(
            {
                "parser": "PyOxigraph",
                "canonicalization": "RDFC-1.0",
                "read_only": True,
                "files": len(report),
                "equivalent": sum(x["equivalent"] for x in report),
                "results": report,
            },
            indent=2,
        )
    )
    return all(
        row["equivalent"]
        and row["original_sha256_matches_manifest"]
        and row["turtle_sha256_matches_manifest"]
        for row in report
    )


def main():
    global HERE, SOURCE, CACHED_ORIGINALS
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument(
        "--source-root", type=Path, default=SOURCE, help="extracted pinned FIBO source archive"
    )
    args.add_argument(
        "--verify-existing", action="store_true", help="read-only source/TTL canonical comparison"
    )
    args.add_argument(
        "--prepare",
        action="store_true",
        help="explicitly prepare new derived artifacts and manifest",
    )
    args.add_argument(
        "--output-dir", type=Path, help="required new output directory for preparation"
    )
    args.add_argument(
        "--root",
        default=FIBO + "FBC/FunctionalEntities/RegulatoryAgencies/",
        help="canonical root ontology IRI in the pinned FIBO catalog",
    )
    options = args.parse_args()
    SOURCE = options.source_root.resolve()
    if options.output_dir is not None:
        CACHED_ORIGINALS = options.output_dir.resolve() / "original"
    if options.verify_existing:
        if options.output_dir is not None:
            HERE = options.output_dir.resolve()
        raise SystemExit(0 if verify_existing() else 1)
    if not options.prepare:
        args.error("choose --verify-existing or explicit --prepare")
    if options.output_dir is None:
        args.error("--prepare requires --output-dir to preserve active artifacts")
    HERE = options.output_dir.resolve()
    if (HERE / "closure-manifest.json").exists():
        args.error("output manifest already exists; choose a new output directory")
    HERE.mkdir(parents=True, exist_ok=True)
    prepare(options.root)


def prepare(root):
    catalog = ET.parse(SOURCE / "catalog-v001.xml")
    mapping = {n.attrib["name"]: n.attrib["uri"] for n in catalog.getroot()}
    if root not in mapping or not root.startswith(FIBO):
        raise ValueError("Root must be an ontology in the pinned FIBO catalog")
    queue = deque([(root, 0)])
    seen = set()
    records, failures = [], []
    total_bytes = 0
    union = set()
    while queue:
        iri, depth = queue.popleft()
        if iri in seen:
            continue
        seen.add(iri)
        if depth > MAX_DEPTH:
            failures.append({"iri": iri, "depth": depth, "error": "depth limit"})
            continue
        if iri.startswith(FIBO):
            relative = mapping.get(iri)
            if not relative:
                failures.append({"iri": iri, "depth": depth, "error": "not in pinned FIBO catalog"})
                continue
            source = SOURCE / relative
            raw = source.read_bytes()
            rel = Path("FIBO") / relative.removeprefix("./")
            url = f"https://raw.githubusercontent.com/edmcouncil/fibo/{COMMIT}/{relative.removeprefix('./')}"
            fmt = "xml"
        else:
            if iri.startswith(COMMONS):
                tail = iri[len(COMMONS) :].rstrip("/")
                url = COMMONS + "20250801/" + tail + ".ttl"
                rel = Path("Commons") / (tail + ".ttl")
                fmt = "turtle"
            elif iri.startswith(LCC):
                tail = iri[len(LCC) :].rstrip("/")
                url = LCC + "20211101/" + tail + ".rdf"
                rel = Path("LCC") / (tail + ".rdf")
                fmt = "xml"
            else:
                failures.append(
                    {
                        "iri": iri,
                        "depth": depth,
                        "error": "external namespace not approved for fetch",
                    }
                )
                continue
            original = HERE / "original" / rel
            original.parent.mkdir(parents=True, exist_ok=True)
            cached = CACHED_ORIGINALS / rel
            if cached.exists():
                raw = cached.read_bytes()
            elif original.exists():
                raw = original.read_bytes()
            else:
                fetched = subprocess.run(
                    ["curl", "-fLsS", "--max-time", "25", "--max-filesize", str(MAX_BYTES), url],
                    capture_output=True,
                )
                if fetched.returncode:
                    failures.append(
                        {"iri": iri, "depth": depth, "url": url, "error": fetched.stderr.decode()}
                    )
                    continue
                raw = fetched.stdout
        if total_bytes + len(raw) > MAX_BYTES:
            failures.append({"iri": iri, "depth": depth, "error": "aggregate original byte limit"})
            continue
        total_bytes += len(raw)
        original = HERE / "original" / rel
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(raw)
        try:
            graph = read_graph(raw, fmt, iri)
        except Exception as exc:
            failures.append({"iri": iri, "url": url, "depth": depth, "error": str(exc)})
            continue
        if len(union) + len(graph) > MAX_TRIPLES:
            failures.append({"iri": iri, "depth": depth, "error": "triple upper-bound limit"})
            continue
        derived = HERE / "turtle" / rel.with_suffix(".ttl")
        derived.parent.mkdir(parents=True, exist_ok=True)
        derived.write_bytes(turtle_bytes(graph))
        imports = objects(graph, IMPORTS)
        union.update(graph)
        records.append(
            {
                "iri": iri,
                "depth": depth,
                "url": url,
                "original": str(original.relative_to(HERE)),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "triples": len(graph),
                "turtle": str(derived.relative_to(HERE)),
                "turtle_sha256": hashlib.sha256(derived.read_bytes()).hexdigest(),
                "version_iris": objects(graph, VERSION_IRI),
                "imports": imports,
            }
        )
        print(depth, len(records), len(graph), iri, flush=True)
        for imported in imports:
            queue.append((imported, depth + 1))

    root_name = root.rstrip("/").rsplit("/", 1)[-1]
    root_slug = re.sub(r"(?<!^)(?=[A-Z])", "-", root_name).lower()
    union_path = HERE / (root_slug + "-closure.ttl")
    union_path.write_bytes(turtle_bytes(union))
    manifest = {
        "parser": "PyOxigraph",
        "prepared_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "root": root,
        "fibo_commit": COMMIT,
        "external_policy": {
            "Commons": "official 1.3 date-pinned 20250801",
            "LCC": "official 1.2 date-pinned 20211101",
        },
        "limits": {"bytes": MAX_BYTES, "triples": MAX_TRIPLES, "import_depth": MAX_DEPTH},
        "loaded_files": len(records),
        "original_bytes": total_bytes,
        "union_triples": len(union),
        "union_file": union_path.name,
        "union_bytes": union_path.stat().st_size,
        "union_sha256": hashlib.sha256(union_path.read_bytes()).hexdigest(),
        "closure_complete": not failures,
        "failures": failures,
        "files": records,
    }
    (HERE / "closure-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({k: v for k, v in manifest.items() if k != "files"}, indent=2))


if __name__ == "__main__":
    main()
