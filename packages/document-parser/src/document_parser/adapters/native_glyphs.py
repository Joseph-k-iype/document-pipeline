"""Recover named punctuation from explicit native PDF font encodings."""

import re
from collections import Counter

PUNCTUATION = {
    "parenleft": "(",
    "parenright": ")",
    "bracketleft": "[",
    "bracketright": "]",
    "braceleft": "{",
    "braceright": "}",
}


def font_glyph_maps(pdf, page):
    mappings: dict[str, dict] = {}
    for xref, _, subtype, base, *_ in page.get_fonts():
        if subtype != "Type1":
            continue
        kind, encoding = pdf.xref_get_key(xref, "Encoding")
        encoding_xref = int(encoding.split()[0]) if kind == "xref" else None
        if encoding_xref is None:
            continue
        kind, differences = pdf.xref_get_key(encoding_xref, "Differences")
        if kind != "array":
            continue
        code = None
        values = {}
        for token in re.findall(r"\d+|/[A-Za-z][A-Za-z0-9_.]*", differences):
            if token.isdigit():
                code = int(token)
            elif code is not None:
                glyph = token[1:]
                canonical = re.sub(r"(?:bigg?|Bigg?)$", "", glyph)
                if code < 32 and canonical in PUNCTUATION:
                    values[chr(code)] = {
                        "replacement": PUNCTUATION[canonical],
                        "glyph_name": glyph,
                        "encoding_xref": encoding_xref,
                        "font_xref": xref,
                    }
                code += 1
        name = base.split("+")[-1]
        for key in {name, name[:31], base[:31].split("+")[-1]}:
            if key in mappings and mappings[key] != values:
                mappings[key] = {}  # Ambiguous font identity is never guessed.
            else:
                mappings[key] = values
    return mappings


def recover_lines(lines, mappings):
    output, proof = [], []
    for line in lines:
        spans = []
        for span in line["spans"]:
            selected = mappings.get(span["font"], {})
            text = []
            for index, char in enumerate(span["text"]):
                mapping = selected.get(char)
                if mapping:
                    text.append(mapping["replacement"])
                    proof.append(
                        {
                            "font": span["font"],
                            "character_index": index,
                            "original_codepoint": ord(char),
                            **mapping,
                        }
                    )
                else:
                    text.append(char)
            spans.append({**span, "text": "".join(text)})
        output.append({**line, "spans": spans})
    return output, proof


def merge_inline_fragments(blocks, mappings):
    """Join touching native fragments around recovered delimiters, preserving spans."""
    lines = []
    for bi, block in enumerate(blocks):
        if block["type"] != 0:
            continue
        for li, line in enumerate(block["lines"]):
            if tuple(line.get("dir", (1, 0))) != (1, 0):
                continue
            glyph = any(
                char in mappings.get(span["font"], {})
                for span in line["spans"]
                for char in span["text"]
            )
            lines.append((bi, li, line, glyph))
    parent = list(range(len(lines)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (_, _, a, _) in enumerate(lines):
        ax0, ay0, ax1, ay1 = a["bbox"]
        for j in range(i):
            b = lines[j][2]
            bx0, by0, bx1, by1 = b["bbox"]
            overlap = min(ay1, by1) - max(ay0, by0)
            if overlap <= 0 or overlap < 0.65 * min(ay1 - ay0, by1 - by0):
                continue
            gap = max(ax0, bx0) - min(ax1, bx1)
            size = min(max(s["size"] for s in a["spans"]), max(s["size"] for s in b["spans"]))
            if -1 <= gap <= size * 0.75:
                parent[root(i)] = root(j)
    groups: dict[int, list] = {}
    for i, line in enumerate(lines):
        groups.setdefault(root(i), []).append(line)
    replacements = {}
    removed = set()
    proofs: dict[int, list] = {}
    for group in groups.values():
        if len(group) < 2 or not any(line[3] for line in group):
            continue
        group.sort(key=lambda entry: entry[2]["bbox"][0])
        owner_b, owner_l, owner, _ = group[0]
        spans = []
        previous = None
        for bi, li, line, _ in group:
            selected = [dict(s) for s in line["spans"]]
            if (
                previous is not None
                and line["bbox"][0] - previous > min(s["size"] for s in selected) * 0.2
            ):
                selected[0]["text"] = " " + selected[0]["text"]
            spans.extend(selected)
            previous = line["bbox"][2]
            if (bi, li) != (owner_b, owner_l):
                removed.add((bi, li))
        bbox = (
            min(entry[2]["bbox"][0] for entry in group),
            min(entry[2]["bbox"][1] for entry in group),
            max(entry[2]["bbox"][2] for entry in group),
            max(entry[2]["bbox"][3] for entry in group),
        )
        replacements[(owner_b, owner_l)] = {**owner, "bbox": bbox, "spans": spans}
        proofs.setdefault(owner_b, []).extend(
            {"bbox": list(entry[2]["bbox"]), "text": "".join(s["text"] for s in entry[2]["spans"])}
            for entry in group
        )
    output = []
    for bi, block in enumerate(blocks):
        if block["type"] != 0:
            output.append(block)
            continue
        selected = [
            replacements.get((bi, li), line)
            for li, line in enumerate(block["lines"])
            if (bi, li) not in removed
        ]
        if not selected:
            continue
        bbox = (
            min(entry["bbox"][0] for entry in selected),
            min(entry["bbox"][1] for entry in selected),
            max(entry["bbox"][2] for entry in selected),
            max(entry["bbox"][3] for entry in selected),
        )
        output.append(
            {
                **block,
                "lines": selected,
                "bbox": bbox,
                **({"native_inline_fragments": proofs[bi]} if bi in proofs else {}),
            }
        )
    return output


def recover_table_identifiers(page, table, rows):
    """Recover only exact single-token native identifiers with displaced underscores.

    The table detector can sort underscore glyphs below their original baseline.
    Native span order within the same cell supplies their position; an equal
    character multiset prevents an incomplete clip from becoming a new identifier.
    """
    recovered = [list(row) for row in rows]
    history = []
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is None or not re.search(r"(?:^|\n)[_ ]+\s*$", value):
                continue
            bbox = table.rows[r].cells[c]
            if bbox is None:
                continue
            native = page.get_text("dict", clip=bbox)
            lines = [line for block in native["blocks"] for line in block.get("lines", [])]
            if len(lines) != 1:
                continue
            text = "".join(span["text"] for span in lines[0]["spans"]).strip()
            if (
                not re.fullmatch(r"(?P<quote>[\"']?)[A-Za-z][A-Za-z0-9_./-]*(?P=quote)", text)
                or "_" not in text
            ):
                continue
            if Counter(re.sub(r"\s", "", value)) != Counter(text):
                continue
            recovered[r][c] = text
            history.append(
                {"row": r, "column": c, "original_text": value, "text": text, "bbox": tuple(bbox)}
            )
    return recovered, history
