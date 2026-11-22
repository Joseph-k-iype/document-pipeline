"""Loopback-only, serial Python-SDK qualification worker (not a production server).

The reference process communicates using existing ParserBridge wire contracts.
No SDK module is imported until main() runs in the isolated worker interpreter.
"""

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import re
import socket
import tempfile
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def file_digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(part)
    return checksum.hexdigest()


def verify_assets(records):
    for record in records:
        if not record["repo_id"].startswith(("docling-project/", "opendatalab/")):
            raise ValueError("Model repository is not an approved official publisher")
        if not re.fullmatch("[0-9a-f]{40}", record["revision"]):
            raise ValueError("Model revision must be an immutable commit")
        if not record["files"]:
            raise ValueError("Model asset manifest is empty")
        directory = Path(record["directory"]).resolve()
        for item in record["files"]:
            path = (directory / item["path"]).resolve()
            if not path.is_relative_to(directory):
                raise ValueError("Model asset path escapes its pinned directory")
            if not path.is_file():
                raise ValueError(f"Model asset missing: {item['path']}")
            if path.stat().st_size != item["bytes"] or file_digest(path) != item["sha256"]:
                raise ValueError(f"Model asset checksum differs: {item['path']}")


def docling_converter(config):
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.object_detection_engine_options import (
        OnnxRuntimeObjectDetectionEngineOptions,
    )
    from docling.datamodel.pipeline_options import (
        LayoutObjectDetectionOptions,
        OcrMacOptions,
        PdfPipelineOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.datamodel.stage_model_specs import ObjectDetectionModelSpec
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions(
        artifacts_path=Path(config["artifact_root"]),
        do_ocr=True,
        do_table_structure=True,
        table_structure_options=TableStructureOptions(mode=TableFormerMode.FAST),
        layout_options=LayoutObjectDetectionOptions(
            model_spec=ObjectDetectionModelSpec(
                name="pinned_heron_onnx",
                repo_id="docling-project/docling-layout-heron-onnx",
                revision=config["models"][0]["revision"],
            ),
            engine_options=OnnxRuntimeObjectDetectionEngineOptions(),
        ),
        ocr_options=OcrMacOptions(),
        accelerator_options=AcceleratorOptions(num_threads=2, device=AcceleratorDevice.CPU),
        document_timeout=120,
        enable_remote_services=False,
    )
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
    )

    def convert(payload):
        from docling.datamodel.base_models import DocumentStream

        result = converter.convert(
            DocumentStream(name="qualification.pdf", stream=io.BytesIO(payload))
        )
        return {"document": {"json_content": result.document.export_to_dict()}}

    return convert


def export_mineru(result):
    """Pin the 4.2.3 SDK table-body representation without parsing Markdown.

    structured_content() renders tables as lossy Markdown in this SDK version.
    The typed MiddleJson table_body retains actual SDK-produced HTML/spans.
    Match page/table ordering and original geometry before carrying that HTML
    into our existing structured-v4 bridge representation. Never guess cells.
    """
    exported = result.structured_content()
    source_pages = {page["page_idx"]: page for page in result.to_dict()["pages"]}
    for page in exported["pages"]:
        if page["page_idx"] not in source_pages:
            raise ValueError("SDK table export has an unknown source page")
        source_tables = [
            block for block in source_pages[page["page_idx"]]["blocks"] if block["type"] == "table"
        ]
        target_tables = [block for block in page["blocks"] if block["type"] == "table"]
        if len(source_tables) != len(target_tables):
            raise ValueError("SDK table export changed canonical table membership")
        for source, target in zip(source_tables, target_tables, strict=True):
            if tuple(source.get("bbox", [])) != tuple(target.get("bbox", [])):
                raise ValueError("SDK table export changed canonical table geometry")
            bodies = [
                child["content"] for child in source["content"] if child["type"] == "table_body"
            ]
            if (
                len(bodies) != 1
                or not isinstance(bodies[0], str)
                or "<table" not in bodies[0].lower()
            ):
                raise ValueError("SDK table body does not contain exact table HTML")
            target["content"] = bodies[0]
            target["content_format"] = "sdk_table_body_html"
        for block in page["blocks"]:
            if block["type"] == "paragraph_title":
                block["type"] = "title"
    exported["bridge_export_revision"] = "mineru-4.2.3-table-body-html-v1"
    return exported


def mineru_converter(config):
    os.environ["MINERU_CONFIG"] = config["mineru_config"]
    os.environ["MINERU_HOME"] = config["mineru_home"]
    os.environ["MINERU_MODEL_SOURCE"] = "local"
    os.environ["MINERU_MODEL_SMALL_BACKEND"] = "onnx"
    os.environ["MINERU_MODEL_ONNX_DEVICE"] = "cpu"
    from mineru.parser import parse

    def convert(payload):
        with tempfile.TemporaryDirectory(prefix="kdocs-qualification-") as directory:
            path = Path(directory) / "qualification.pdf"
            path.write_bytes(payload)
            result = parse(path, tier=config["tier"], ocr_mode="auto", image_analysis=False)
            return export_mineru(result)

    return convert


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--port", type=int, default=8811)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    verify_assets(config["models"])
    actual_version = importlib.metadata.version(config["sdk_package"])
    if actual_version != config["sdk_version"]:
        raise ValueError("Installed parser SDK version differs from pinned profile")
    if args.check_only:
        print(
            json.dumps(
                {
                    "state": "assets_verified",
                    "qualification": "pending",
                    "sdk_version": actual_version,
                }
            )
        )
        return
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["DO_NOT_TRACK"] = "1"
    from tokenizer_guard import install_tokenizer_guard

    tokenizer_attempts = install_tokenizer_guard()
    network_attempts = []

    def blocked_connection(*args, **kwargs):
        network_attempts.append({"operation": "outbound_socket_connection"})
        raise RuntimeError(
            "Qualification parser runtime forbids outbound Python socket connections"
        )

    socket.socket.connect = blocked_connection
    socket.socket.connect_ex = blocked_connection
    socket.getaddrinfo = blocked_connection
    convert = (
        docling_converter(config) if config["engine"] == "docling" else mineru_converter(config)
    )
    audit_path = Path(config["audit_path"])

    def persist_audit():
        audit_path.write_text(
            json.dumps(
                {"tokenizer_attempts": tokenizer_attempts, "network_attempts": network_attempts},
                indent=2,
            )
        )

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, value, status=200):
            data = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != "/health":
                self.send_json({"error": "unknown_route"}, 404)
                return
            self.send_json(
                {
                    "engine": config["engine"],
                    "version": config["version"],
                    "state": "configured",
                    "qualification": "pending",
                    "assets": "verified",
                    "tokenizer_guard": "installed",
                }
            )

        def do_POST(self):
            if self.path != "/parse":
                self.send_json({"error": "unknown_route"}, 404)
                return
            started = time.monotonic()
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 16 * 1024 * 1024:
                    raise ValueError("Qualification request byte budget exceeded")
                message = BytesParser(policy=policy.default).parsebytes(
                    f"Content-Type: {self.headers.get('Content-Type')}\r\nMIME-Version: 1.0\r\n\r\n".encode()
                    + self.rfile.read(size)
                )
                payloads = [
                    part.get_payload(decode=True)
                    for part in message.iter_parts()
                    if part.get_param("name", header="content-disposition") == "files"
                ]
                if len(payloads) != 1 or not payloads[0].lstrip().startswith(b"%PDF-"):
                    raise ValueError("Qualification worker requires exactly one PDF")
                result = convert(payloads[0])
                if tokenizer_attempts or network_attempts:
                    raise RuntimeError("Qualification policy guard recorded a prohibited attempt")
                persist_audit()
                self.send_json(result)
                print(
                    json.dumps({"event": "parse_completed", "seconds": time.monotonic() - started}),
                    flush=True,
                )
            except Exception as error:
                persist_audit()
                self.send_json(
                    {
                        "error": {
                            "code": "sdk_profile_failed_closed",
                            "exception_type": type(error).__name__,
                            "message": str(error),
                        }
                    },
                    503,
                )
                print(
                    json.dumps(
                        {
                            "event": "parse_failed",
                            "exception_type": type(error).__name__,
                            "message": str(error),
                        }
                    ),
                    flush=True,
                )

    persist_audit()
    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(
        json.dumps(
            {
                "event": "listening",
                "engine": config["engine"],
                "port": server.server_port,
                "version": config["version"],
            }
        ),
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
