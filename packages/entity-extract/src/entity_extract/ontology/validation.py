"""SDK SHACL subset v1. This is deliberately not a full SHACL implementation."""

import re
from collections import defaultdict
from typing import Any

from .manager import RDF, RDFS, SH, _backend
from .models import ValidationReport, ValidationViolation

XSD = "http://www.w3.org/2001/XMLSchema#"


def validate_subset(data_quads, shape_quads, deadline, start):
    ox, _ = _backend()
    data: dict[Any, dict[str, set[Any]]] = defaultdict(lambda: defaultdict(set))
    shapes: dict[Any, dict[str, set[Any]]] = defaultdict(lambda: defaultdict(set))
    for quad in data_quads:
        data[quad.subject][quad.predicate.value].add(quad.object)
    for quad in shape_quads:
        shapes[quad.subject][quad.predicate.value].add(quad.object)
    unsupported = set()
    allowed = {
        "NodeShape",
        "PropertyShape",
        "targetClass",
        "targetNode",
        "property",
        "path",
        "minCount",
        "maxCount",
        "datatype",
        "class",
        "nodeKind",
        "in",
        "closed",
        "ignoredProperties",
        "pattern",
        "flags",
        "message",
        "severity",
        "name",
        "description",
        "order",
        "group",
    }
    for _subject, predicates in shapes.items():
        for predicate, objects in predicates.items():
            if predicate.startswith(SH) and predicate[len(SH) :] not in allowed:
                unsupported.add(f"Unsupported SHACL predicate: {predicate}")
            if predicate == SH + "path" and any(not isinstance(o, ox.NamedNode) for o in objects):
                unsupported.add("Only direct IRI property paths are supported")
            if predicate == SH + "property" and any(o not in shapes for o in objects):
                unsupported.add("Referenced property shape has no definition")
        for local in (
            "path",
            "minCount",
            "maxCount",
            "datatype",
            "class",
            "nodeKind",
            "in",
            "closed",
            "ignoredProperties",
            "pattern",
            "flags",
            "severity",
        ):
            if len(predicates.get(SH + local, set())) > 1:
                unsupported.add(f"Shape has multiple sh:{local} values")

    def one(predicates, local):
        return next(iter(predicates.get(SH + local, set())), None)

    def rdf_list(head):
        result, seen = [], set()
        while head != ox.NamedNode(RDF + "nil"):
            if head in seen or head not in shapes:
                unsupported.add("Malformed or cyclic RDF list in shape")
                return []
            seen.add(head)
            first = shapes[head].get(RDF + "first", set())
            rest = shapes[head].get(RDF + "rest", set())
            if len(first) != 1 or len(rest) != 1:
                unsupported.add("Malformed RDF list in shape")
                return []
            result.append(next(iter(first)))
            head = next(iter(rest))
        return result

    node_kinds = {
        SH + name
        for name in (
            "IRI",
            "Literal",
            "BlankNode",
            "BlankNodeOrIRI",
            "BlankNodeOrLiteral",
            "IRIOrLiteral",
        )
    }
    patterns = {}
    for subject, predicates in shapes.items():
        deadline(start)
        for local in ("targetClass", "datatype", "class", "nodeKind"):
            if any(not isinstance(v, ox.NamedNode) for v in predicates.get(SH + local, set())):
                unsupported.add(f"sh:{local} requires IRI values")
        datatype = one(predicates, "datatype")
        supported_datatypes = {
            XSD + local
            for local in (
                "string",
                "boolean",
                "integer",
                "nonNegativeInteger",
                "positiveInteger",
                "nonPositiveInteger",
                "negativeInteger",
                "byte",
                "short",
                "int",
                "long",
                "unsignedByte",
                "unsignedShort",
                "unsignedInt",
                "unsignedLong",
                "decimal",
                "float",
                "double",
            )
        } | {RDF + "langString"}
        if datatype is not None and getattr(datatype, "value", None) not in supported_datatypes:
            unsupported.add("Datatype is outside the SDK lexical-validation subset")
        if SH + "path" in predicates and SH + "property" in predicates:
            unsupported.add("Nested property shapes are unsupported")
        if any(
            getattr(t, "value", "").startswith(SH)
            and t.value not in {SH + "NodeShape", SH + "PropertyShape"}
            for t in predicates.get(RDF + "type", set())
        ):
            unsupported.add("Unsupported SHACL shape or constraint type")
        kind = one(predicates, "nodeKind")
        if kind is not None and getattr(kind, "value", None) not in node_kinds:
            unsupported.add("Unsupported sh:nodeKind value")
        for local in ("minCount", "maxCount"):
            value = one(predicates, local)
            if value is not None and (
                not isinstance(value, ox.Literal)
                or value.datatype.value != XSD + "integer"
                or not re.fullmatch(r"\+?\d+", value.value)
            ):
                unsupported.add(f"sh:{local} requires a nonnegative xsd:integer")
        closed = one(predicates, "closed")
        if closed is not None and (
            not isinstance(closed, ox.Literal)
            or closed.datatype.value != XSD + "boolean"
            or closed.value not in ("true", "false", "1", "0")
        ):
            unsupported.add("sh:closed requires xsd:boolean")
        for local in ("in", "ignoredProperties"):
            value = one(predicates, local)
            if value is not None:
                entries = rdf_list(value)
                if local == "ignoredProperties" and any(
                    not isinstance(v, ox.NamedNode) for v in entries
                ):
                    unsupported.add("sh:ignoredProperties requires a list of IRIs")
        pattern = one(predicates, "pattern")
        flags = one(predicates, "flags")
        if flags is not None and pattern is None:
            unsupported.add("sh:flags requires sh:pattern")
        if pattern is not None:
            # Python regex differs from SPARQL/XPath regex. Admit a small explicit
            # common subset, excluding constructs with expensive backtracking.
            if (
                not isinstance(pattern, ox.Literal)
                or len(pattern.value) > 256
                or re.search(r"[(){}|+*\\]", pattern.value)
            ):
                unsupported.add("Pattern is outside the bounded SDK regex subset")
                continue
            flag_text = flags.value if isinstance(flags, ox.Literal) else ""
            if flags is not None and (
                not isinstance(flags, ox.Literal) or any(c not in "ims" for c in flag_text)
            ):
                unsupported.add("Unsupported pattern flags; supported flags are i, m, s")
                continue
            try:
                bits = (
                    (re.I if "i" in flag_text else 0)
                    | (re.M if "m" in flag_text else 0)
                    | (re.S if "s" in flag_text else 0)
                )
                patterns[subject] = re.compile(pattern.value, bits)
            except re.error:
                unsupported.add("Invalid pattern in shape")
        if one(predicates, "path") is None and any(
            subject in p.get(SH + "property", set()) for p in shapes.values()
        ):
            unsupported.add("Property shape requires a direct sh:path")
    if unsupported:
        return ValidationReport(conforms=False, unsupported=sorted(unsupported))

    def instance_of(node, target):
        pending = list(data[node].get(RDF + "type", set()))
        seen = set()
        while pending:
            cls = pending.pop()
            if cls == target:
                return True
            if cls not in seen:
                seen.add(cls)
                pending.extend(data[cls].get(RDFS + "subClassOf", set()))
        return False

    violations = []

    def violation(focus, shape, component, message, path=None, value=None):
        severity = one(shapes[shape], "severity")
        messages = shapes[shape].get(SH + "message", set())
        violations.append(
            ValidationViolation(
                focus_node=str(focus),
                path=path.value if path is not None else None,
                value=str(value) if value is not None else None,
                source_shape=str(shape),
                constraint=SH + component + "ConstraintComponent",
                message=sorted(v.value for v in messages)[0] if messages else message,
                severity=severity.value if severity else SH + "Violation",
            )
        )

    def check(focus, shape):
        deadline(start)
        predicates = shapes[shape]
        path = one(predicates, "path")
        values = data[focus].get(path.value, set()) if path is not None else {focus}
        for local, comparison, component in (
            ("minCount", lambda n, bound: n < bound, "MinCount"),
            ("maxCount", lambda n, bound: n > bound, "MaxCount"),
        ):
            bound = one(predicates, local)
            if bound is not None and comparison(len(values), int(bound.value)):
                violation(focus, shape, component, f"{local} constraint failed", path)
        for value in sorted(values, key=str):
            deadline(start)
            datatype = one(predicates, "datatype")
            if datatype is not None and (
                not isinstance(value, ox.Literal)
                or value.datatype != datatype
                or not valid_lexical(value, datatype.value)
            ):
                violation(
                    focus, shape, "Datatype", "Literal datatype constraint failed", path, value
                )
            cls = one(predicates, "class")
            if cls is not None and (isinstance(value, ox.Literal) or not instance_of(value, cls)):
                violation(focus, shape, "Class", "Class membership constraint failed", path, value)
            kind = one(predicates, "nodeKind")
            if kind is not None:
                actual = (
                    "IRI"
                    if isinstance(value, ox.NamedNode)
                    else "BlankNode"
                    if isinstance(value, ox.BlankNode)
                    else "Literal"
                )
                permitted = kind.value[len(SH) :].split("Or")
                if actual not in permitted:
                    violation(focus, shape, "NodeKind", "Node kind constraint failed", path, value)
            member_list = one(predicates, "in")
            if member_list is not None and value not in rdf_list(member_list):
                violation(focus, shape, "In", "Value is not in the allowed RDF list", path, value)
            pattern = patterns.get(shape)
            if pattern is not None and (
                isinstance(value, ox.BlankNode) or not pattern.search(value.value)
            ):
                violation(focus, shape, "Pattern", "Pattern constraint failed", path, value)
        closed = one(predicates, "closed")
        if closed is not None and closed.value in ("true", "1"):
            permitted = {
                one(shapes[p], "path").value for p in predicates.get(SH + "property", set())
            }
            ignored = one(predicates, "ignoredProperties")
            if ignored is not None:
                permitted.update(v.value for v in rdf_list(ignored))
            for predicate, objects in sorted(data[focus].items()):
                if predicate not in permitted:
                    for value in sorted(objects, key=str):
                        violation(
                            focus,
                            shape,
                            "Closed",
                            "Predicate not permitted by closed shape",
                            ox.NamedNode(predicate),
                            value,
                        )
        for child in sorted(predicates.get(SH + "property", set()), key=str):
            check(focus, child)

    # Recursive sh:property is unsupported rather than allowing recursion loops.
    def cyclic(shape, seen):
        if shape in seen:
            return True
        return any(
            cyclic(child, seen | {shape}) for child in shapes[shape].get(SH + "property", set())
        )

    if any(cyclic(shape, set()) for shape in list(shapes)):
        return ValidationReport(
            conforms=False, unsupported=["Recursive sh:property is unsupported"]
        )
    for shape, predicates in list(shapes.items()):
        targets = set(predicates.get(SH + "targetNode", set()))
        for cls in predicates.get(SH + "targetClass", set()):
            targets.update(node for node in list(data) if instance_of(node, cls))
        for focus in sorted(targets, key=str):
            check(focus, shape)
    return ValidationReport(conforms=not violations, violations=violations)


def valid_lexical(value, datatype):
    """Conservative lexical checks for common extraction datatypes."""
    lexical = value.value
    if datatype == XSD + "boolean":
        return lexical in {"true", "false", "1", "0"}
    integer_ranges = {
        "byte": (-128, 127),
        "short": (-32768, 32767),
        "int": (-(2**31), 2**31 - 1),
        "long": (-(2**63), 2**63 - 1),
        "unsignedByte": (0, 255),
        "unsignedShort": (0, 65535),
        "unsignedInt": (0, 2**32 - 1),
        "unsignedLong": (0, 2**64 - 1),
    }
    local = datatype[len(XSD) :] if datatype.startswith(XSD) else ""
    if (
        local
        in {
            "integer",
            "nonNegativeInteger",
            "positiveInteger",
            "nonPositiveInteger",
            "negativeInteger",
        }
        | integer_ranges.keys()
    ):
        if not re.fullmatch(r"[+-]?\d+", lexical):
            return False
        number = int(lexical)
        if local in integer_ranges:
            low, high = integer_ranges[local]
            return low <= number <= high
        return {
            "nonNegativeInteger": number >= 0,
            "positiveInteger": number > 0,
            "nonPositiveInteger": number <= 0,
            "negativeInteger": number < 0,
        }.get(local, True)
    if local == "decimal":
        return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", lexical))
    if local in {"float", "double"}:
        return bool(
            re.fullmatch(r"(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[+-]?INF|NaN)", lexical)
        )
    return True
