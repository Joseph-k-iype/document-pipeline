import hashlib
import json
from typing import Any

from pydantic import BaseModel


def digest(value: bytes | str | Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if not isinstance(value, (str, bytes)):
        value = json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=lambda item: (
                item.model_dump(mode="json") if isinstance(item, BaseModel) else str(item)
            ),
        )
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def identifier(kind: str, *parts: Any) -> str:
    return f"{kind}_{digest(parts)[:32]}"
