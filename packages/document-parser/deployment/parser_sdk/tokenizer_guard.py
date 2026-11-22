"""Fail closed if an isolated parser SDK attempts local text tokenization.

Never imported by the reference package. Model workers may contain transitive
SDK dependencies, but those packages are not permitted to tokenize source text.
The guard is installed before importing the parser SDK or constructing models.
"""

import importlib


class TokenizerUseBlocked(RuntimeError):
    pass


def install_tokenizer_guard(*, importer=importlib.import_module):
    audit = []

    def denied(entrypoint):
        def reject(*args, **kwargs):
            audit.append({"entrypoint": entrypoint})
            raise TokenizerUseBlocked(f"Local text tokenizer execution blocked: {entrypoint}")

        return reject

    class ForbiddenMeta(type):
        def __getattr__(cls, name):
            return denied(f"tokenizers.Tokenizer.{name}")

    class ForbiddenTokenizer(metaclass=ForbiddenMeta):
        def __new__(cls, *args, **kwargs):
            return denied("tokenizers.Tokenizer.constructor")()

    try:
        tokenizers = importer("tokenizers")
    except ImportError:
        tokenizers = None
    if tokenizers is not None:
        for name in dir(tokenizers):
            if "Tokenizer" in name:
                setattr(tokenizers, name, ForbiddenTokenizer)
    try:
        transformers = importer("transformers")
    except ImportError:
        transformers = None
    if transformers is not None:
        for name in (
            "AutoTokenizer",
            "PreTrainedTokenizerBase",
            "PreTrainedTokenizerFast",
            "PreTrainedTokenizer",
        ):
            cls = getattr(transformers, name, None)
            if cls is None:
                continue
            for method in (
                "from_pretrained",
                "tokenize",
                "encode",
                "encode_plus",
                "batch_encode_plus",
                "decode",
                "batch_decode",
                "__call__",
            ):
                if hasattr(cls, method):
                    if method == "from_pretrained":
                        setattr(cls, method, classmethod(denied(f"transformers.{name}.{method}")))
                    else:
                        setattr(cls, method, denied(f"transformers.{name}.{method}"))
    try:
        sentencepiece = importer("sentencepiece")
    except ImportError:
        sentencepiece = None
    if sentencepiece is not None and hasattr(sentencepiece, "SentencePieceProcessor"):
        sentencepiece.SentencePieceProcessor = ForbiddenTokenizer
    try:
        tiktoken = importer("tiktoken")
    except ImportError:
        tiktoken = None
    if tiktoken is not None:
        for name in ("get_encoding", "encoding_for_model", "Encoding"):
            if hasattr(tiktoken, name):
                setattr(tiktoken, name, denied(f"tiktoken.{name}"))
    return audit
