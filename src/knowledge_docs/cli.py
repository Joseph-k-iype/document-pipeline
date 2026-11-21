import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .api import DocumentClient
from .contracts import ChunkOptions, ChunkSet, DocumentArtifact, ProcessingResult
from .errors import DocumentSDKError


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="kdocs",
        description="Offline document intelligence. No external processing is implicit.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("inspect", "parse", "process", "chunk", "validate"):
        command = sub.add_parser(name)
        command.add_argument("source")
        command.add_argument("--output", "-o", default="-")
        if name in ("parse", "process"):
            command.add_argument("--engine", default="auto")
            command.add_argument("--format", choices=["json", "markdown"], default="json")
        if name in ("chunk", "process"):
            command.add_argument("--target-chars", type=int, default=1800)
            command.add_argument("--max-chars", type=int, default=2600)
    sub.add_parser("engines")
    args = parser.parse_args(argv)
    client = DocumentClient()
    try:
        if args.command == "engines":
            payload = json.dumps(
                [c.model_dump() for c in client.inspect_capabilities()], indent=2
            ).encode()
        elif args.command == "inspect":
            payload = client.profile(args.source).model_dump_json(indent=2).encode()
        elif args.command == "validate":
            obj = json.loads(Path(args.source).read_text())
            DocumentArtifact.model_validate(obj.get("document", obj))
            payload = b'{"valid": true}'
        else:
            options = ChunkOptions(
                target_chars=getattr(args, "target_chars", 1800),
                max_chars=getattr(args, "max_chars", 2600),
            )
            if args.command == "chunk":
                obj = json.loads(Path(args.source).read_text())
                result: ChunkSet | DocumentArtifact | ProcessingResult = client.chunk(
                    DocumentArtifact.model_validate(obj.get("document", obj)), options
                )
            elif args.command == "parse":
                result = client.parse(args.source, engine=args.engine)
            else:
                from .contracts import ParseOptions

                result = client.process(
                    args.source, parse=ParseOptions(strategy=args.engine), chunk=options
                )
            payload = client.export(result, getattr(args, "format", "json"))
        output = getattr(args, "output", "-")
        if output == "-":
            sys.stdout.buffer.write(payload + b"\n")
        else:
            Path(output).write_bytes(payload)
        return 0
    except DocumentSDKError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 3 if exc.retryable else 2
    except (ValueError, OSError, ValidationError) as exc:
        print(json.dumps({"code": "invalid_input", "message": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
