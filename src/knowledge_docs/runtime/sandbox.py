"""Killable local parsing boundary. Deployment egress isolation is external.

Unlike to_thread cancellation, timeout terminates the child. Production workers
also require a container memory limit and a network-deny policy.
"""

import multiprocessing
import sys
import time

from monitoring_audit import extracted_carrier, inject_carrier
from pydantic import BaseModel

from ..contracts import ChunkOptions, ParseOptions, ProcessingContext, ProcessingResult
from ..errors import DeadlineExceededError, DocumentSDKError, ParserError, ProcessingCancelledError


def _worker(connection, payload, options):
    try:
        if sys.platform == "linux":
            import resource

            resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
            resource.setrlimit(resource.RLIMIT_FSIZE, (256 * 1024 * 1024, 256 * 1024 * 1024))
        from ..api import DocumentClient

        parser_config = options.pop("_parser_config", None)
        chunker_adapters = options.pop("_chunker_adapters", [])
        registry = None
        if parser_config:
            from .parsers import configured_registry

            registry = configured_registry(parser_config)
        types: list[tuple[str, type[BaseModel]]] = [
            ("parse", ParseOptions),
            ("chunk", ChunkOptions),
            ("context", ProcessingContext),
        ]
        for key, cls in types:
            if options.get(key) is not None:
                options[key] = cls.model_validate(options[key])
        client = DocumentClient(registry=registry)
        if chunker_adapters:
            from ..adapters.chunkers import register_library_chunkers

            register_library_chunkers(client.chunk_registry, chunker_adapters)
        carrier = options.pop("_telemetry_trace", {})
        with extracted_carrier(carrier):
            result = client.process(payload, **options)
        connection.send(("ok", result.model_dump_json()))
    except DocumentSDKError as exc:
        connection.send(("error", exc.as_dict()))
    except BaseException:
        connection.send(
            (
                "error",
                {"code": "parser_error", "message": "Isolated parser failed", "stage": "parse"},
            )
        )
    finally:
        connection.close()


class IsolatedDocumentExecutor:
    def __init__(self, parser_config=None, *, chunker_adapters=None):
        self.parser_config = parser_config
        self.chunker_adapters = list(chunker_adapters or [])

    def process(
        self, payload: bytes, *, timeout_seconds: float = 120, cancel_event=None, **options
    ):
        if timeout_seconds <= 0:
            raise DeadlineExceededError("Parser deadline expired")
        options = {
            k: (v.model_dump() if hasattr(v, "model_dump") else v) for k, v in options.items()
        }
        if self.parser_config:
            options["_parser_config"] = self.parser_config
        if self.chunker_adapters:
            options["_chunker_adapters"] = self.chunker_adapters
        options["_telemetry_trace"] = inject_carrier()
        context = multiprocessing.get_context("spawn")
        read, write = context.Pipe(duplex=False)
        child = context.Process(target=_worker, args=(write, payload, options), daemon=True)
        child.start()
        write.close()
        try:
            deadline = time.monotonic() + timeout_seconds
            while not read.poll(min(0.1, max(0, deadline - time.monotonic()))):
                if cancel_event is not None and cancel_event.is_set():
                    raise ProcessingCancelledError("Isolated processing was cancelled")
                if time.monotonic() >= deadline:
                    raise DeadlineExceededError(
                        "Isolated parser exceeded deadline and was terminated"
                    )
            try:
                status, result = read.recv()
            except EOFError as exc:
                raise ParserError("Isolated parser exited without an artifact") from exc
            if status == "error":
                from .. import errors

                error_type = next(
                    (
                        getattr(errors, n)
                        for n in dir(errors)
                        if isinstance(getattr(errors, n), type)
                        and issubclass(getattr(errors, n), DocumentSDKError)
                        and getattr(errors, n).code == result["code"]
                    ),
                    ParserError,
                )
                raise error_type(result["message"], stage=result.get("stage", "parse"))
            return ProcessingResult.model_validate_json(result)
        finally:
            read.close()
            child.join(timeout=0.2)
            if child.is_alive():
                child.terminate()
                child.join(timeout=1)
            if child.is_alive():
                child.kill()
                child.join(timeout=1)
