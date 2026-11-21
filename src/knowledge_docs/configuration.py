"""Explicit .env loading without shell execution, interpolation or import effects."""

import os
import re
import shlex
from pathlib import Path

from .errors import InputValidationError


def read_env(path: str | Path = ".env") -> dict[str, str]:
    values = dict(os.environ)
    file = Path(path)
    if not file.exists():
        return values
    for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise InputValidationError(f"Invalid .env assignment at line {number}")
        try:
            lexer = shlex.shlex(value, posix=True)
            lexer.whitespace_split = True
            lexer.commenters = "#"
            values[key] = " ".join(lexer)
        except ValueError as exc:
            raise InputValidationError(f"Invalid .env quoting at line {number}") from exc
    return values
