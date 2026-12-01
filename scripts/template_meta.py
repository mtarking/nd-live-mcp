"""Documented parameter trees for ND config templates from a snapshot.

Merges the ND API parameter metadata (top level and first structure level,
with annotations and metaProperties) with the template DSL, which is the only
source for structures nested deeper than the API expands. Every node is a
dict with: name, type, display, description, mandatory ("true", "false", an
expression or ""), show, internal, section, default, valid (list), min, max,
min_length, max_length, regex and, for structureArrays, fields.

Used by the policy JSON params documentation and example tooling; reads only
files written by snapshot_templates.py.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from nd_template_dsl import parse_variables


def unquote(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return text.replace('\\"', '"').strip()


def split_valid(valid: Any) -> list[str]:
    if not valid:
        return []
    items = valid if isinstance(valid, list) else str(valid).split(",")
    return [str(v).strip().strip('"').strip("'").strip() for v in items if str(v).strip()]


def is_composite_type(ptype: str) -> bool:
    t = (ptype or "").lower()
    return "struct" in t or "array" in t or t.endswith("[]")


def _node(name: str, ptype: str, ann: dict[str, Any], meta: dict[str, Any],
          default: Any = None) -> dict[str, Any]:
    # The ND API HTML-escapes annotation values (the template DSL does not).
    ann = {k: html.unescape(unquote(v)) for k, v in (ann or {}).items()}
    meta = {k: unquote(v) for k, v in (meta or {}).items()}
    return {
        "name": name,
        "type": ptype or "",
        "display": ann.get("DisplayName", ""),
        "description": ann.get("Description", ""),
        "mandatory": ann.get("IsMandatory", ""),
        "show": ann.get("IsShow", ""),
        "internal": ann.get("IsInternal", "").lower() == "true",
        "section": ann.get("Section", ""),
        "default": meta.get("defaultValue", unquote(default) if default not in (None, "") else ""),
        "valid": split_valid(meta.get("validValues")),
        "min": meta.get("min", ""),
        "max": meta.get("max", ""),
        "min_length": meta.get("minLength", ""),
        "max_length": meta.get("maxLength", ""),
        "regex": meta.get("regularExpr", ""),
    }


def _from_dsl(field: dict[str, Any]) -> dict[str, Any]:
    node = _node(field["name"], field.get("type", ""), field.get("annotations") or {},
                 field.get("meta") or {})
    if field.get("valid") and not node["valid"]:
        node["valid"] = split_valid(field["valid"])
    if field.get("fields") is not None:
        node["fields"] = [_from_dsl(f) for f in field["fields"]]
    return node


def _ordered(nodes: list[dict[str, Any]], dsl_order: list[str]) -> list[dict[str, Any]]:
    rank = {name: i for i, name in enumerate(dsl_order)}
    return sorted(nodes, key=lambda n: (rank.get(n["name"], len(rank)), nodes.index(n)))


def _from_api(param: dict[str, Any], dsl: dict[str, Any] | None) -> dict[str, Any]:
    node = _node(param.get("name", ""), param.get("parameterType", ""), param.get("annotations") or {},
                 param.get("metaProperties") or {}, param.get("defaultValue"))
    dsl_children = {f["name"]: f for f in (dsl or {}).get("fields") or []}
    sub = param.get("structureParameters") or {}
    if sub:
        children = [_from_api(v, dsl_children.get(v.get("name", k))) for k, v in sub.items()]
        node["fields"] = _ordered(children, list(dsl_children))
    elif "struct" in node["type"].lower() and dsl is not None:
        node["fields"] = [_from_dsl(f) for f in dsl.get("fields") or []]
    return node


def template_tree(detail: dict[str, Any], content: str) -> list[dict[str, Any]]:
    """Top-level parameters of one template, in template (DSL) order."""
    dsl = {f["name"]: f for f in parse_variables(content)}
    params = [_from_api(p, dsl.get(p.get("name"))) for p in detail.get("parameters") or []]
    return _ordered(params, list(dsl))


def find(nodes: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((n for n in nodes if n["name"] == name), None)


_TOKEN = re.compile(r"\s*(?:(&&|\|\||==|!=|!|\(|\))|'([^']*)'|\"([^\"]*)\"|([^\s=!()&|'\"]+))")


def evaluate(expr: str, values: dict[str, str]) -> bool | None:
    """Evaluate an ND IsMandatory/IsShow condition such as `A==x && (B!='' || C==true)`.

    Left operands are looked up in `values` (unset -> ""); right operands are
    literals. Returns None when the expression cannot be parsed.
    """
    tokens: list[tuple[str, str]] = []
    pos, text = 0, expr.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match or match.end() == pos:
            return None
        op, single, double, word = match.groups()
        if op:
            tokens.append(("op", op))
        elif single is not None or double is not None:
            tokens.append(("lit", single if single is not None else double))
        else:
            tokens.append(("word", word))
        pos = match.end()

    def operand(idx: int, left: bool) -> tuple[str | None, int]:
        kind, value = tokens[idx]
        if kind == "op":
            raise ValueError(value)
        if kind == "word" and left:
            return values.get(value.strip("$")), idx + 1
        return value, idx + 1

    def same(left: str | None, right: str | None) -> bool:
        if left is None or right is None:
            other = right if left is None else left
            return other is None or other.lower() in ("null", "")
        return left.lower() == right.lower()

    def atom(idx: int) -> tuple[bool, int]:
        if tokens[idx] == ("op", "("):
            result, idx = disjunction(idx + 1)
            if idx >= len(tokens) or tokens[idx] != ("op", ")"):
                raise ValueError("missing )")
            return result, idx + 1
        if tokens[idx] == ("op", "!"):
            result, idx = atom(idx + 1)
            return not result, idx
        left, idx = operand(idx, True)
        if idx < len(tokens) and tokens[idx] in (("op", "=="), ("op", "!=")):
            negate = tokens[idx][1] == "!="
            right, idx = operand(idx + 1, False)
            return same(left, right) != negate, idx
        return (left or "").lower() == "true", idx

    def conjunction(idx: int) -> tuple[bool, int]:
        result, idx = atom(idx)
        while idx < len(tokens) and tokens[idx] == ("op", "&&"):
            other, idx = atom(idx + 1)
            result = result and other
        return result, idx

    def disjunction(idx: int) -> tuple[bool, int]:
        result, idx = conjunction(idx)
        while idx < len(tokens) and tokens[idx] == ("op", "||"):
            other, idx = conjunction(idx + 1)
            result = result or other
        return result, idx

    try:
        result, idx = disjunction(0)
    except (ValueError, IndexError):
        return None
    return result if idx == len(tokens) else None


def required_now(node: dict[str, Any], values: dict[str, str]) -> bool:
    """True when the node is mandatory outright or its condition holds for `values`."""
    flag = node.get("mandatory", "")
    if flag.lower() in ("true", "false", ""):
        return flag.lower() == "true"
    return evaluate(flag, values) is True


def shown(node: dict[str, Any], values: dict[str, str]) -> bool:
    return not node.get("show") or evaluate(node["show"], values) is not False


def as_text(value: Any) -> str:
    if isinstance(value, list):
        return ",".join("{}" if isinstance(v, dict) else as_text(v) for v in value)
    return str(value).lower() if isinstance(value, bool) else str(value)


def effective(nodes: list[dict[str, Any]], chosen: dict[str, Any]) -> dict[str, str | None]:
    """Values ND's UI evaluates conditions against.

    A parameter holds its chosen value; otherwise its default while it is
    shown, and null (None) while hidden. Visibility depends on other values,
    so this iterates to a fixed point.
    """
    values: dict[str, str | None] = {k: as_text(v) for k, v in chosen.items()}
    for _ in range(6):
        changed = False
        for node in nodes:
            if node["name"] in chosen:
                continue
            value = node.get("default") if shown(node, values) else None
            if values.get(node["name"], "") != value:
                values[node["name"]] = value
                changed = True
        if not changed:
            break
    return values


def violations(value: Any, node: dict[str, Any]) -> list[str]:
    """ND constraint violations (valid values, range, length, regex) for one scalar."""
    text = as_text(value)
    out = []
    if node.get("valid") and text not in node["valid"]:
        out.append(f"{text!r} not in {node['valid']}")
    if node.get("type", "").lower() in ("integer", "long"):
        try:
            number = int(text)
            if node.get("min") and number < int(float(node["min"])):
                out.append(f"{number} < min {node['min']}")
            if node.get("max") and number > int(float(node["max"])):
                out.append(f"{number} > max {node['max']}")
        except ValueError:
            out.append(f"{text!r} is not an integer")
    if node.get("min_length") and len(text) < int(node["min_length"]):
        out.append(f"shorter than {node['min_length']}")
    if node.get("max_length") and len(text) > int(node["max_length"]):
        out.append(f"longer than {node['max_length']}")
    if node.get("regex"):
        try:
            if not re.fullmatch(node["regex"], text):
                out.append(f"{text!r} does not match {node['regex']}")
        except re.error:
            pass
    return out


class Snapshot:
    """Lazy access to a snapshot folder written by snapshot_templates.py."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        data = json.loads((folder / "policy_device_templates.json").read_text(encoding="utf-8"))
        self.source: dict[str, Any] = data["source"]
        self.details: dict[str, dict[str, Any]] = {t["name"]: t for t in data["templates"]}
        self._trees: dict[str, list[dict[str, Any]]] = {}

    def content(self, name: str) -> str:
        return (self.folder / "templates" / f"{name}.template").read_text(encoding="utf-8")

    def tree(self, name: str) -> list[dict[str, Any]]:
        if name not in self._trees:
            self._trees[name] = template_tree(self.details[name], self.content(name))
        return self._trees[name]
