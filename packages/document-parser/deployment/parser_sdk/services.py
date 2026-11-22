"""Start/status/stop durable local loopback SDK processes from pinned configuration."""

import argparse
import json
import os
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

from worker import file_digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--config", default=".tools/parser-qualification/local-services.json")
    args = parser.parse_args()
    config = Path(args.config).resolve()
    source = Path(__file__).resolve().parent
    for service in json.loads(config.read_text()):
        pid_path = config.parent / f"{service['name']}.pid"
        if args.action == "stop":
            if pid_path.exists():
                pid = int(pid_path.read_text())
                process = subprocess.run(
                    ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True
                )
                if (
                    str(source / "worker.py") in process.stdout
                    and service["profile"] in process.stdout
                ):
                    os.kill(pid, signal.SIGTERM)
                pid_path.unlink()
            continue
        if args.action == "start":
            for field, digest in [
                ("profile", "profile_sha256"),
                ("qualification_manifest", "qualification_sha256"),
            ]:
                if file_digest(service[field]) != service[digest]:
                    raise ValueError(
                        "Pinned local service configuration changed; rerun qualification"
                    )
            for file, digest in service["worker_files"].items():
                if file_digest(source / file) != digest:
                    raise ValueError("Pinned worker changed; rerun qualification")
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{service['port']}/health", timeout=1
                ) as response:
                    health = json.load(response)
                if (
                    health.get("version")
                    != json.loads(Path(service["profile"]).read_text())["version"]
                ):
                    raise ValueError("Port occupied by another parser profile")
            except (OSError, TimeoutError):
                with (config.parent / f"{service['name']}-service.log").open("ab") as log:
                    process = subprocess.Popen(
                        [
                            service["interpreter"],
                            str(source / "worker.py"),
                            "--config",
                            service["profile"],
                            "--port",
                            str(service["port"]),
                        ],
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                        cwd=source,
                    )
                pid_path.write_text(str(process.pid))
                time.sleep(1)
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{service['port']}/health", timeout=2
            ) as response:
                health = json.load(response)
            print(
                json.dumps(
                    {
                        "name": service["name"],
                        "state": health["state"],
                        "version": health["version"],
                        "qualification": "local_fixture_passed",
                    }
                )
            )
        except (OSError, TimeoutError):
            print(json.dumps({"name": service["name"], "state": "starting_or_unavailable"}))


if __name__ == "__main__":
    main()
