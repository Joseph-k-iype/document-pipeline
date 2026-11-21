"""Run the opt-in reference suites from an importable multiprocessing main."""

import argparse
import os
from pathlib import Path


def main():
    import pytest

    from knowledge_docs.configuration import read_env

    parser = argparse.ArgumentParser()
    parser.add_argument("--temporal", action="store_true")
    parser.add_argument("--objects", action="store_true")
    parser.add_argument("--jena", action="store_true")
    parser.add_argument(
        "--gcs",
        action="store_true",
        help="Include the slower optional GCS emulator conformance case",
    )
    args = parser.parse_args()
    env = read_env()
    os.environ["KDOCS_INTEGRATION"] = "1"
    if args.objects:
        os.environ["KDOCS_OBJECT_INTEGRATION"] = "1"
        for target, source in (
            ("KDOCS_TEST_MINIO_ACCESS_KEY", "MINIO_ACCESS_KEY"),
            ("KDOCS_TEST_MINIO_SECRET_KEY", "MINIO_SECRET_KEY"),
        ):
            if env.get(source):
                os.environ[target] = env[source]
    if args.temporal:
        os.environ["KDOCS_TEMPORAL_INTEGRATION"] = "1"
    if args.jena and env.get("KDOCS_JENA"):
        os.environ["KDOCS_JENA"] = str(Path(env["KDOCS_JENA"]).resolve())
    command = ["tests/integration", "-q", "-rs"]
    if not args.gcs:
        command += ["-k", "not gcs"]
    raise SystemExit(pytest.main(command))


if __name__ == "__main__":
    main()
