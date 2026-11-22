"""Download immutable official model snapshots inside an isolated SDK environment."""

import argparse
import json
from pathlib import Path

from worker import verify_assets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["docling", "mineru-flash", "mineru"], required=True)
    parser.add_argument("--workspace", default=".tools/parser-qualification")
    args = parser.parse_args()
    from huggingface_hub import snapshot_download

    root = Path(args.workspace).resolve()
    profile = json.loads(Path(__file__).with_name(f"{args.profile}.profile.json").read_text())
    for model in profile["models"]:
        model["directory"] = str(root / model["directory"])
        snapshot_download(
            repo_id=model["repo_id"],
            revision=model["revision"],
            allow_patterns=[item["path"] for item in model["files"]],
            local_dir=model["directory"],
        )
    verify_assets(profile["models"])
    print("Pinned official model assets downloaded and verified; run configure.py next.")


if __name__ == "__main__":
    main()
