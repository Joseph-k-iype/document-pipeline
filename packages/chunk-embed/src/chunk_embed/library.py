"""Explicit optional library range planners with native SDK evidence and budgets.

No optional distribution is imported by registration or cache identity reads.
Qualified versions and configurations come from the repository's chunker audit.
"""

import importlib
from copy import deepcopy
from importlib import metadata

from .chunking import chunk_document
from .errors import CapabilityUnavailableError, EvidenceIntegrityError, ValidationFailure
from .strategies import ChunkerRegistry, ChunkStrategy

ADAPTER_REVISION = "native-ranges-v1"
_QUALIFIED = {
    "langchain_recursive": {"langchain-text-splitters": "1.1.3", "langchain-core": "1.8.4"},
    "chonkie_fast": {"chonkie": "1.7.0", "chonkie-core": "0.10.2"},
}
_CONFIGURATIONS = {
    "langchain_recursive": {
        "length_function": "python_len",
        "separators": ["\n\n", "\n", " ", ""],
        "keep_separator": "end",
        "strip_whitespace": False,
        "chunk_overlap": 0,
        "add_start_index": True,
    },
    "chonkie_fast": {
        "delimiters": "\n.?",
        "pattern": None,
        "prefix": False,
        "consecutive": False,
        "forward_fallback": True,
        "target_bytes": "minimum of reserved native character target and byte budget",
    },
}


class LibraryChunker:
    def __init__(self, name):
        self.name = name

    def cache_identity(self):
        versions = {}
        for distribution, qualified in _QUALIFIED[self.name].items():
            try:
                installed = metadata.version(distribution)
            except metadata.PackageNotFoundError as exc:
                raise CapabilityUnavailableError(
                    f"Optional chunker {self.name!r} requires {distribution}=={qualified}"
                ) from exc
            if installed != qualified:
                raise CapabilityUnavailableError(
                    f"Chunker distribution {distribution}=={installed} is not qualified; "
                    f"install the audited version {qualified}"
                )
            versions[distribution] = installed
        return {
            "provider": self.name,
            "adapter_revision": ADAPTER_REVISION,
            "versions": versions,
            "configuration": deepcopy(_CONFIGURATIONS[self.name]),
        }

    def __call__(self, document, options):
        if options.overlap_chars:
            raise ValidationFailure("Qualified library range planners require zero overlap")
        identity = self.cache_identity()
        module = "langchain_text_splitters" if self.name == "langchain_recursive" else "chonkie"
        try:
            library = importlib.import_module(module)
        except ImportError as exc:
            raise CapabilityUnavailableError(
                f"Optional chunker {self.name!r} has unavailable dependencies"
            ) from exc

        def plan(text, chars, byte_budget):
            if not text:
                return []
            if self.name == "langchain_recursive":
                splitter = library.RecursiveCharacterTextSplitter(
                    chunk_size=chars,
                    chunk_overlap=0,
                    length_function=len,
                    separators=["\n\n", "\n", " ", ""],
                    keep_separator="end",
                    strip_whitespace=False,
                    add_start_index=True,
                )
                values = [
                    (part.metadata.get("start_index"), part.page_content)
                    for part in splitter.create_documents([text])
                ]
                ranges = []
                for start, content in values:
                    if (
                        isinstance(start, bool)
                        or not isinstance(start, int)
                        or not isinstance(content, str)
                    ):
                        raise EvidenceIntegrityError(
                            "Library chunk lacks native source position and text"
                        )
                    end = start + len(content)
                    if text[start:end] != content:
                        raise EvidenceIntegrityError(
                            "Library chunk text differs from its source span"
                        )
                    ranges.append((start, end))
                return ranges
            splitter = library.FastChunker(
                chunk_size=min(chars, byte_budget),
                delimiters="\n.?",
                pattern=None,
                prefix=False,
                consecutive=False,
                forward_fallback=True,
            )
            ranges = []
            for part in splitter.chunk(text):
                start, end = part.start_index, part.end_index
                if (
                    isinstance(start, bool)
                    or isinstance(end, bool)
                    or not isinstance(start, int)
                    or not isinstance(end, int)
                    or not isinstance(part.text, str)
                    or text[start:end] != part.text
                ):
                    raise EvidenceIntegrityError(
                        "Library chunk text differs from its native source span"
                    )
                ranges.append((start, end))
            return ranges

        return chunk_document(document, options, range_planner=plan, planner_identity=identity)


def register_library_chunkers(registry: ChunkerRegistry, names: list[str]):
    """Register only explicitly requested, isolated per-client implementations."""
    if not isinstance(names, list) or any(name not in _QUALIFIED for name in names):
        raise CapabilityUnavailableError("Unknown optional library chunker selection")
    for name in dict.fromkeys(names):
        label = (
            "LangChain recursive passages"
            if name == "langchain_recursive"
            else "Chonkie byte passages"
        )
        registry.register(
            ChunkStrategy(
                id=name,
                label=label,
                category="Library",
                description="Library source ranges with SDK tables, clauses, evidence and native limits.",
                version=ADAPTER_REVISION,
            ),
            LibraryChunker(name),
        )
    return registry
