"""Explicit parser registration; availability is not qualification."""

from typing import Any

from .errors import EngineUnavailableError, ValidationFailure
from .native import NativeTextParser, PyPdfParser


class ParserRegistry:
    def __init__(self, *, builtins=True):
        self._plugins = {}
        if builtins:
            self.register(NativeTextParser())
            self.register(QualifiedPyPdfParser())
            from .adapters.formats import NativeHTMLParser, NativeOfficeParser

            self.register(NativeHTMLParser())
            self.register(NativeOfficeParser())

    def register(self, plugin):
        engine_id = plugin.capabilities.engine_id
        if engine_id in self._plugins:
            raise ValidationFailure("Parser engine is already registered")
        self._plugins[engine_id] = plugin

    def get(self, name):
        try:
            return self._plugins[name]
        except KeyError as exc:
            raise EngineUnavailableError("Requested parser is not registered") from exc

    def capabilities(self):
        return [plugin.capabilities for plugin in self._plugins.values()]

    def candidates(self):
        return tuple(self._plugins.values())


def configured_registry(profiles):
    import inspect

    from .qualification import load_qualification

    registry = ParserRegistry()
    plugin: Any
    for profile in profiles:
        if profile.engine == "anydoc_native":
            from .adapters.anydoc import AnydocParser

            plugin = AnydocParser()
        elif profile.engine in {"liteparse_native", "liteparse_tesseract"}:
            from .adapters.liteparse import LiteParseParser

            plugin = LiteParseParser(
                ocr=profile.engine == "liteparse_tesseract", tessdata_path=profile.tessdata_path
            )
        elif profile.engine == "liteparse_office_rendered":
            from .adapters.rendered import LiteParseOfficeParser

            if not profile.executable or not profile.artifact_directory:
                raise ValidationFailure(
                    "Rendered Office profile requires executable and artifact_directory"
                )
            plugin = LiteParseOfficeParser(
                executable=profile.executable, artifact_directory=profile.artifact_directory
            )
        elif profile.engine == "pymupdf":
            plugin = LazyLayoutParser()
        else:
            if not profile.endpoint or not profile.version:
                raise ValidationFailure("Heavy engine profiles require a versioned local bridge")
            from .adapters.bridge import ParserBridge

            plugin = ParserBridge(
                profile.engine,
                profile.endpoint,
                version=profile.version,
                wire_format=profile.wire_format,
                ocr=profile.ocr,
                tables=profile.tables,
                regions=profile.regions,
            )
        if profile.qualification_manifest:
            receipt = load_qualification(
                profile.qualification_manifest,
                profile.qualification_sha256,
                engine_id=plugin.capabilities.engine_id,
                engine_version=plugin.capabilities.version,
                adapter_file=inspect.getfile(type(plugin)),
            )
            plugin.capabilities = plugin.capabilities.model_copy(
                update={
                    "qualification": "local_fixture_passed",
                    "qualification_manifest_sha256": profile.qualification_sha256,
                }
            )
            plugin.qualification_receipt = receipt
            plugin.qualification_path = profile.qualification_manifest
            plugin.qualification_sha256 = profile.qualification_sha256
        registry.register(plugin)
    return registry


class LazyLayoutParser:
    requires_offline_sandbox = True

    def __init__(self):
        from importlib.metadata import PackageNotFoundError, version

        from .contracts import ParserCapabilities

        try:
            installed = version("pymupdf")
        except PackageNotFoundError:
            installed = "not_installed"
        self.capabilities = ParserCapabilities(
            engine_id="pymupdf",
            version=installed,
            formats=["application/pdf"],
            tables=True,
            bounding_boxes=True,
            available=installed != "not_installed",
            qualification="pending",
        )

    def parse(self, payload, source, options):
        from .adapters.layout import PyMuPDFParser

        return PyMuPDFParser().parse(payload, source, options)


class QualifiedPyPdfParser(PyPdfParser):
    @property
    def capabilities(self):
        caps = super().capabilities
        return (
            caps.model_copy(update={"qualification": "passed"}) if caps.version == "7.1.1" else caps
        )
