"""Bind each assessment/repair slot to its candidate identity in the wire schema."""

from ..errors import ValidationFailure


def keyed_schema(schema, stage, ids):
    if stage in {"structured_generate", "structured_coverage"}:
        for name in ("ResourceCandidate", "LiteralCandidate"):
            definition = schema["$defs"][name]
            definition["properties"].pop("id", None)
            definition["required"] = [key for key in definition.get("required", []) if key != "id"]
        return schema
    if stage not in {"structured_assess", "structured_repair"}:
        return schema
    field = "decisions" if stage == "structured_assess" else "candidates"
    names = ("Judgment",) if field == "decisions" else ("ResourceCandidate", "LiteralCandidate")
    for name in names:
        definition = schema["$defs"][name]
        definition["properties"].pop("id", None)
        if "required" in definition:
            definition["required"] = [p for p in definition["required"] if p != "id"]
    value = (
        {"$ref": "#/$defs/Judgment"}
        if field == "decisions"
        else {"anyOf": [{"$ref": "#/$defs/" + n} for n in names]}
    )
    schema["properties"][field] = {
        "type": "object",
        "properties": {cid: value for cid in ids},
        "required": list(ids),
        "additionalProperties": False,
    }
    return schema


def keyed_response(content, stage, ids, *, allow_list=False):
    if stage in {"structured_generate", "structured_coverage"}:
        records = content.get("candidates")
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValidationFailure("Structured generation requires complete candidate records")
        values = []
        for index, record in enumerate(records):
            if "id" in record:
                if not allow_list:
                    raise ValidationFailure(
                        "Structured generation identities are assigned by the SDK"
                    )
                values.append(record)
            else:
                values.append({**record, "id": f"{stage}-{index}"})
        return {"candidates": values}
    if stage not in {"structured_assess", "structured_repair"}:
        return content
    field = "decisions" if stage == "structured_assess" else "candidates"
    records = content.get(field)
    if isinstance(records, list) and allow_list:
        return content  # Deterministic injected fixtures retain their small DTO seam.
    if not isinstance(records, dict) or set(records) != set(ids):
        raise ValidationFailure(
            "Structured mapped response omitted or invented candidate identities"
        )
    values = []
    for cid in ids:
        record = records[cid]
        if not isinstance(record, dict) or "id" in record:
            raise ValidationFailure("Structured mapped response has an invalid candidate slot")
        values.append({**record, "id": cid})
    return {field: values}
