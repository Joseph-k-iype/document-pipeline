"""Explicit local synthetic SDK integration benchmark; requires provisioned optional assets.

Run in an environment with document-parser[anydoc,liteparse,images,pdf],
python-docx, python-pptx and openpyxl. Provision eng.traineddata beneath
.tools/parser-sdk-integrations/tessdata and install local LibreOffice first.
No assets are downloaded. Results never activate an engine profile.
"""

import errno
import hashlib
import importlib.metadata
import json
import platform
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from document_parser import ParserClient, ParserRegistry
from document_parser.adapters.anydoc import AnydocParser
from document_parser.adapters.liteparse import LiteParseParser
from document_parser.adapters.rendered import LiteParseOfficeParser
from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / ".tools/parser-sdk-integrations"
FIX = BASE / "fixtures"
FIX.mkdir(parents=True, exist_ok=True)
doc = Document()
doc.add_heading("Atlas Office Policy", 1)
doc.add_paragraph("Keep records for seven years. Unicode café Ω 😀.")
t = doc.add_table(rows=3, cols=2)
for row, vals in zip(
    t.rows, [("Metric", "Amount"), ("Revenue", "1,234.50"), ("Cost", "009.00")], strict=True
):
    for c, v in zip(row.cells, vals, strict=True):
        c.text = v
t.cell(0, 0).merge(t.cell(0, 1))
doc.save(FIX / "office.docx")
pres = Presentation()
slide = pres.slides.add_slide(pres.slide_layouts[6])
box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1))
box.text = "Atlas Slide One\nKeep records for seven years."
slide.notes_slide.notes_text_frame.text = "PRIVATE PRESENTER NOTE"
slide2 = pres.slides.add_slide(pres.slide_layouts[6])
slide2.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(1)).text = "Atlas Slide Two"
pres.save(FIX / "office.pptx")
wb = Workbook()
ws = wb.active
ws.title = "Ledger"
for vals in [
    ("Metric", "Amount"),
    ("Revenue", "1,234.50"),
    ("Leading", "009.00"),
    ("Formula", "=1+2"),
]:
    ws.append(vals)
ws["B5"] = 0.125
ws["B5"].number_format = "0.00%"
ws.merge_cells("A6:B6")
ws["A6"] = "Merged value"
hidden = wb.create_sheet("Hidden")
hidden.sheet_state = "hidden"
hidden["A1"] = "PRIVATE HIDDEN SHEET"
wb.save(FIX / "office.xlsx")
image = Image.new("RGB", (700, 200), "white")
ImageDraw.Draw(image).text((30, 60), "Atlas Image Policy seven years", fill="black")
image.save(FIX / "image.png")

pres = Presentation()
slide = pres.slides.add_slide(pres.slide_layouts[6])
slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "Atlas clean slide"
pres.save(FIX / "clean.pptx")
wb = Workbook()
wb.active.title = "Ledger"
wb.active.append(["Metric", "Amount"])
wb.active.append(["Revenue", "1,234.50"])
wb.save(FIX / "clean.xlsx")

control_code = "import ctypes,json; c=ctypes.CDLL(None,use_errno=True); f=c.socket(2,1,0); a=bytes([16,2,1,187,1,1,1,1])+b'\\0'*8; r=c.connect(f,ctypes.c_char_p(a),16); print(json.dumps({'operation':'libc.connect(1.1.1.1:443)','return':r,'errno':ctypes.get_errno()})); c.close(f)"
control = json.loads(
    subprocess.check_output(
        [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network*)",
            sys.executable,
            "-c",
            control_code,
        ],
        text=True,
    )
)
assert control["errno"] in (errno.EACCES, errno.EPERM), control
source_hashes_start = {
    str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
    for p in sorted((ROOT / "packages/document-parser/src").rglob("*.py"))
}

reg = ParserRegistry()
for plugin in (
    AnydocParser(),
    LiteParseParser(ocr=False),
    LiteParseParser(ocr=True, tessdata_path=BASE / "tessdata"),
    LiteParseOfficeParser(
        executable=shutil.which("soffice"), artifact_directory=BASE / "renditions"
    ),
):
    reg.register(plugin)
golden = json.loads((ROOT / "deployment/parser_sdk/goldens/manifest.json").read_text())
records = []


def audit(bundle):
    if bundle is None:
        return None
    return {
        "completeness": bundle.completeness,
        "durability": bundle.durability,
        "record_types": dict(Counter(type(x).__name__ for x in bundle.records)),
        "events": [e.model_dump(mode="json") for e in bundle.events],
        "edges": [e.model_dump(mode="json") for e in bundle.edges],
        "artifacts": [
            x.model_dump(mode="json")
            for x in bundle.records
            if type(x).__name__ in ("ArtifactVersion", "DerivationMapping", "ProcessingDefinition")
        ],
    }


def run(engine, path, overrides=None, expected=None):
    config = {
        "engine": engine,
        "require_qualified": False,
        "deadline_seconds": 60,
        **(overrides or {}),
    }
    start = time.perf_counter()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    rec = {"engine": engine, "fixture": path.name, "source_sha256": sha, "config": config}
    try:
        result = ParserClient(config, registry=reg).parse(path)
        doc = result.document
        text = "\n".join(b.text for b in doc.blocks)
        cells = [c.text for t in doc.tables for c in t.cells]
        rec.update(
            state="returned",
            document=doc.model_dump(mode="json"),
            routing_attempts=list(result.routing_attempts),
            profile=result.profile.model_dump(mode="json"),
            provenance=audit(result.provenance),
        )
        chunk = result.to_chunk_document()
        rec["checks"] = {
            "source_descriptor_sha256": doc.source.sha256 == sha,
            "source_version_consistent": all(
                e.source_version_id == doc.source.source_version_id for e in doc.evidence
            ),
            "chunk_document_accepted": True,
            "chunk_document_blocks": len(chunk.blocks),
            "tables": len(doc.tables),
            "cell_texts": cells,
            "evidence_precisions": sorted({e.precision for e in doc.evidence}),
        }
        if expected:
            rec["checks"]["missing_text"] = [s for s in expected["expected_text"] if s not in text]
            rec["checks"]["missing_cells"] = [
                s for s in expected["expected_cells"] if s not in cells
            ]
            rec["checks"]["fixture_exact_values_passed"] = not (
                rec["checks"]["missing_text"] or rec["checks"]["missing_cells"]
            )
            if path.name == "rotated.pdf":
                phrases = [
                    "Atlas Policy Notice",
                    "Providers retain records for seven years.",
                    "Report an incident within 24 hours.",
                ]
                positions = [text.find(s) for s in phrases]
                rec["checks"]["logical_line_order_passed"] = min(
                    positions
                ) >= 0 and positions == sorted(positions)
                if not rec["checks"]["logical_line_order_passed"]:
                    rec["qualification_outcome"] = "failed_reading_order"
        conv = doc.extensions.get("conversion")
        if conv:
            rendition = Path(conv["local_path"])
            rec["checks"]["rendition_file_digest_matches"] = (
                rendition.is_file()
                and hashlib.sha256(rendition.read_bytes()).hexdigest() == conv["rendition_sha256"]
            )
            rec["checks"]["conversion_source_reattached"] = (
                doc.source.sha256 == sha and doc.source.media_type != "application/pdf"
            )
            rec["checks"]["geometry_marked_rendered"] = all(
                e.locator.get("coordinate_space") == "rendered_pdf"
                and e.locator.get("rendition_sha256") == conv["rendition_sha256"]
                for e in doc.evidence
            )
    except BaseException as exc:
        rec.update(
            state="error",
            error_type=type(exc).__name__,
            code=getattr(exc, "code", None),
            message=str(exc),
            details=getattr(exc, "details", {}),
            provenance=audit(getattr(exc, "provenance", None)),
        )
        partial = getattr(exc, "partial_result", None)
        if partial:
            rec["partial_document"] = partial.document.model_dump(mode="json")
    rec["seconds"] = round(time.perf_counter() - start, 4)
    records.append(rec)
    print(
        json.dumps(
            {
                k: v
                for k, v in rec.items()
                if k
                in (
                    "engine",
                    "fixture",
                    "state",
                    "error_type",
                    "code",
                    "message",
                    "details",
                    "checks",
                    "seconds",
                    "qualification_outcome",
                )
            }
        ),
        flush=True,
    )


for engine in ("liteparse_native", "liteparse_tesseract"):
    for f in golden["fixtures"]:
        run(engine, ROOT / "deployment/parser_sdk/goldens" / f["path"], expected=f)
for path in sorted(FIX.glob("*.docx")) + sorted(FIX.glob("*.pptx")) + sorted(FIX.glob("*.xlsx")):
    for engine in ("native_office", "anydoc_native", "liteparse_office_rendered"):
        run(engine, path)
run("anydoc_native", FIX / "office.pptx", {"include_notes": True})
run("native_office", FIX / "office.pptx", {"include_notes": True, "required_precision": "slide"})
run("native_office", FIX / "office.xlsx", {"include_hidden": True, "required_precision": "cell"})
run("liteparse_office_rendered", FIX / "office.pptx", {"required_precision": "slide"})
run("liteparse_office_rendered", FIX / "office.xlsx", {"required_precision": "cell"})
run("liteparse_tesseract", FIX / "image.png")
report = {
    "date": "2026-11-20",
    "python": platform.python_version(),
    "platform": platform.platform(),
    "sandbox": "Optional adapter SDK workers enforce Seatbelt deny network*; supervisor parent is outside sandbox because macOS restricts exec of ps",
    "native_network_control": control,
    "package_versions": {d.metadata["Name"]: d.version for d in importlib.metadata.distributions()},
    "sdk_source_hashes_start": source_hashes_start,
    "sdk_source_hashes": {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted((ROOT / "packages/document-parser/src").rglob("*.py"))
    },
    "qualification_limits": [
        "Synthetic fixtures only; no representative corpus, concurrency or recovery qualification.",
        "require_qualified=False deliberately measures unqualified adapter execution; no qualification manifests were created.",
        "Optional workers enforce Seatbelt network denial and tokenizer import guard; parent supervisor is outside sandbox; native code is not instrumented for tokenization.",
    ],
    "records": records,
}
target = ROOT / "deployment/parser_sdk/results/sdk-integrations.json"
report["source_changed_during_run"] = (
    report["sdk_source_hashes_start"] != report["sdk_source_hashes"]
)
report["outer_sandbox_supervisor_failure"] = {
    "exception": "PermissionError EPERM executing ps -axo pgid=,rss=",
    "affected": "All 31 outer-sandboxed calls failed before adapter acceptance",
    "resolution": "Run supervisor outside sandbox; optional adapter subprocesses retain their own native egress isolation",
}
target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
print("SAVED", target, flush=True)
