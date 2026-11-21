import threading
import time

from knowledge_docs import DocumentClient
from knowledge_docs.parsing import NativeTextParser, ParserRegistry


def test_batch_is_parallel_bounded_and_isolates_file_errors():
    class MeasuredParser(NativeTextParser):
        active = peak = 0
        lock = threading.Lock()

        def parse(self, *args):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                time.sleep(0.03)
                return super().parse(*args)
            finally:
                with self.lock:
                    self.active -= 1

    measured = MeasuredParser()
    registry = ParserRegistry()
    registry.register(measured)
    result = list(
        DocumentClient(registry=registry).process_batch(
            [b"first", b"second", b"", b"fourth"], concurrency=2, media_type="text/plain"
        )
    )
    assert 1 < measured.peak <= 2
    assert sorted(r.index for r in result) == [0, 1, 2, 3]
    assert next(r for r in result if r.index == 2).error["code"] == "invalid_input"
    assert len([r for r in result if r.result]) == 3


def test_batch_does_not_eagerly_materialize_unbounded_inputs():
    consumed = []

    def sources():
        for i in range(100):
            consumed.append(i)
            yield str(i).encode()

    items = DocumentClient().process_batch(sources(), concurrency=2, media_type="text/plain")
    first = next(items)
    assert first.result is not None
    assert len(consumed) <= 8
    items.close()


def test_waiting_layout_files_do_not_occupy_native_processing_slots(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    from knowledge_docs.api import BatchOptions
    from knowledge_docs.contracts import ParserCapabilities

    event = threading.Event()
    layout_waits = []

    class Layout:
        capabilities = ParserCapabilities(
            engine_id="layout_fixture", version="1", formats=["application/pdf"]
        )

        def parse(self, payload, source, options):
            layout_waits.append(event.wait(0.4))
            return (
                NativeTextParser()
                .parse(b"Layout text.", source, options)
                .model_copy(update={"parser_id": "layout_fixture"})
            )

    class Native(NativeTextParser):
        def parse(self, *args):
            event.set()
            return super().parse(*args)

    path = tmp_path / "fixture.pdf"
    c = Canvas(str(path))
    c.drawString(50, 700, "Layout fixture.")
    c.save()
    registry = ParserRegistry()
    registry.register(Layout())
    registry.register(Native())
    registry.priority = ["layout_fixture"]
    results = list(
        DocumentClient(registry=registry).process_batch(
            [path, path, path, b"x" * 20000],
            batch=BatchOptions(concurrency=3, layout_concurrency=1),
            media_type="text/plain",
        )
    )
    assert len(results) == 4 and all(r.result for r in results)
    assert layout_waits and all(layout_waits)
