"""Generate local profiles/bridge manifests and an explicit reviewable .env fragment.

Never reads or changes the application's .env. Paths and loopback ports are
configuration; reusable source templates contain no machine-specific paths.
"""

import argparse
import json
from pathlib import Path

from worker import file_digest, verify_assets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", default=".tools/parser-qualification")
    parser.add_argument("--docling-port", type=int, default=8811)
    parser.add_argument("--mineru-port", type=int, default=8813)
    args = parser.parse_args()
    root = Path(args.workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent
    services, lines = [], []
    for name, port in [("docling", args.docling_port), ("mineru-flash", args.mineru_port)]:
        profile = json.loads((source / f"{name}.profile.json").read_text())
        for model in profile["models"]:
            model["directory"] = str(root / model["directory"])
        for key in ["audit_path", "artifact_root", "mineru_config", "mineru_home"]:
            if key in profile:
                profile[key] = str(root / profile[key])
        verify_assets(profile["models"])
        if name == "docling":
            artifacts = Path(profile["artifact_root"])
            artifacts.mkdir(parents=True, exist_ok=True)
            for model in profile["models"]:
                link = artifacts / model["repo_id"].replace("/", "--")
                if not link.exists():
                    link.symlink_to(model["directory"], target_is_directory=True)
        else:
            Path(profile["mineru_home"]).mkdir(parents=True, exist_ok=True)
            Path(profile["mineru_config"]).write_text(
                "model:\n  source: local\n  base_dir: "
                + json.dumps(str(root / "models/mineru"))
                + "\n  small_backend: onnx\n  onnx_device: cpu\n"
            )
        profile_path = root / f"{name}-profile.json"
        profile_path.write_text(json.dumps(profile, indent=2) + "\n")
        engine = profile["engine"]
        bridge = dict(
            id=engine,
            endpoint=f"http://127.0.0.1:{port}/parse",
            version=profile["version"],
            model_revision="|".join(model["revision"] for model in profile["models"]),
            wire_format="docling-serve-v1" if engine == "docling" else "mineru-structured-v4",
            ocr=True,
            tables=True,
            regions=engine == "docling",
        )
        report = json.loads((source / "results" / f"{name}.json").read_text())
        report.update(
            bridge=bridge,
            models=profile["models"],
            activated=False,
            worker_files={
                file: file_digest(source / file) for file in ["worker.py", "tokenizer_guard.py"]
            },
            profile_sha256=file_digest(profile_path),
        )
        manifest_path = root / f"{name}-deployment-qualification.json"
        manifest_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        prefix = f"KDOCS_{engine.upper()}_"
        values = {
            "URL": bridge["endpoint"],
            "VERSION": bridge["version"],
            "MODEL_REVISION": bridge["model_revision"],
            "WIRE_FORMAT": bridge["wire_format"],
            "OCR_ENABLED": "true",
            "TABLES_ENABLED": "true",
            "REGIONS_ENABLED": str(bridge["regions"]).lower(),
            "QUALIFICATION_MANIFEST": str(manifest_path),
            "QUALIFICATION_SHA256": file_digest(manifest_path),
        }
        lines.extend(prefix + key + "=" + json.dumps(value) for key, value in values.items())
        services.append(
            dict(
                name=name,
                engine=engine,
                port=port,
                profile=str(profile_path),
                profile_sha256=file_digest(profile_path),
                qualification_manifest=str(manifest_path),
                qualification_sha256=file_digest(manifest_path),
                interpreter=str(root / f"{engine}-venv/bin/python"),
                worker_files=report["worker_files"],
            )
        )
    (root / "local-services.json").write_text(json.dumps(services, indent=2) + "\n")
    (root / "qualified-bridges.env").write_text("\n".join(lines) + "\n")
    print("Generated local-services.json and qualified-bridges.env; application .env unchanged.")


if __name__ == "__main__":
    main()
