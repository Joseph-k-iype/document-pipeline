"""Reject embedded relational fallbacks in first-party Python execution paths."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = re.compile(r"^sqlite(?:\+[A-Za-z0-9_]+)?://", re.IGNORECASE)
issues = []
for folder in ("src", "packages", "tests", "scripts", "examples", "benchmarks"):
    for path in (ROOT / folder).rglob("*.py"):
        if any(part in (".venv", "node_modules", "dist", "__pycache__") for part in path.parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                modules = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                modules = []
            if any(
                name == "sqlite3" or name.startswith("sqlalchemy.dialects.sqlite")
                for name in modules
            ):
                issues.append(
                    f"{path.relative_to(ROOT)}:{node.lineno}: unsupported database import"
                )
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and URL.match(node.value)
            ):
                issues.append(f"{path.relative_to(ROOT)}:{node.lineno}: unsupported database URL")
if issues:
    raise SystemExit("\n".join(issues))
print("PostgreSQL-only persistence guard passed")
