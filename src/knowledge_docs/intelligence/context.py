"""Deterministic native context packing; whole qualified items are indivisible."""

import json

from ..knowledge import ContextItem


def pack_context(items, *, max_codepoints, max_utf8_bytes):
    accepted: list[ContextItem] = []
    omitted: list[str] = []
    for item in items:
        encoded = json.dumps(
            [i.model_dump(mode="json") for i in [*accepted, item]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(encoded) > max_codepoints or len(encoded.encode()) > max_utf8_bytes:
            if "native_context_budget" not in omitted:
                omitted.append("native_context_budget")
            continue
        accepted.append(item)
    encoded = json.dumps(
        [i.model_dump(mode="json") for i in accepted], ensure_ascii=False, separators=(",", ":")
    )
    return accepted, omitted, len(encoded), len(encoded.encode())
