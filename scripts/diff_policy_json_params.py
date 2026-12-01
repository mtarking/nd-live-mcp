#!/usr/bin/env python3
"""Summarise policy encoding and validation changes against an older registry.

Writes a Markdown change report (templates, keys and fields added/removed,
allowed-value, required and type changes, recursing into nested
structureArrays) — e.g. for the pull request that updates the registry.

Usage:
    cd nd-live-mcp
    git -C ../ansible-dc-vxlan show HEAD:resources/policy_json_params.yml > /tmp/old.yml
    .venv/bin/python scripts/diff_policy_json_params.py /tmp/old.yml \
        ../ansible-dc-vxlan/resources/policy_json_params.yml --output-md changes.md
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path
from typing import Any

import yaml
import yamale


def norm(spec: Any) -> dict[str, Any]:
    return {"ndfc": spec} if isinstance(spec, str) else spec


def codes(items: list[Any]) -> str:
    return ", ".join(f"`{i}`" for i in items) if items else "—"


def validation_view(registry: dict[str, Any], schema: Any) -> dict[str, Any]:
    """Read validation metadata from Yamale for comparison with older registries."""
    view = copy.deepcopy(registry)

    def core(validator: Any) -> Any:
        return validator.validators[0] if validator.tag == "any" else validator

    def fields(mapping: dict[str, Any], validators: dict[str, Any]) -> list[str]:
        required = []
        for name, raw in list(mapping.items()):
            validator = validators[name]
            if validator.is_required:
                required.append(name)
            base = core(validator)
            spec = dict(norm(raw))
            if base.tag == "enum":
                spec["enum"] = list(base.args)
            elif base.tag in ("int", "bool"):
                spec["type"] = base.tag
            elif spec.get("type") == "structure_array":
                child = schema.includes[base.validators[0].include_name].dict
                needed = fields(spec["fields"], child)
                if needed:
                    spec["required"] = needed
            mapping[name] = spec["ndfc"] if set(spec) == {"ndfc"} else spec
        return required

    for template, entry in view.items():
        validators = schema.includes[schema.dict[template].include_name].dict
        for param in entry["json_params"]:
            validator = validators[param["key"]]
            if validator.is_required:
                param["mandatory"] = True
            if "fields" in param:
                base = core(validator)
                child = schema.includes[base.validators[0].include_name].dict
                needed = fields(param["fields"], child)
                if needed:
                    param["required"] = needed
    return view


def diff_fields(old: dict[str, Any], new: dict[str, Any], old_req: list[str], new_req: list[str],
                path: str, out: list[str]) -> None:
    added = [n for n in new if n not in old]
    removed = [n for n in old if n not in new]
    if added:
        out.append(f"- `{path}` — added: " + ", ".join(f"`{n}` (`{norm(new[n])['ndfc']}`)" for n in added))
    if removed:
        out.append(f"- `{path}` — removed: " + ", ".join(f"`{n}` (`{norm(old[n])['ndfc']}`)" for n in removed))
    newly_typed: dict[str, list[str]] = {}
    for name in [n for n in new if n in old]:
        a, b = norm(old[name]), norm(new[name])
        if a.get("type") is None and b.get("type") in ("int", "bool"):
            newly_typed.setdefault(b["type"], []).append(name)
        elif a.get("type") != b.get("type"):
            out.append(f"- `{path}.{name}` — type `{a.get('type') or 'scalar'}` → `{b.get('type') or 'scalar'}`")
        if a.get("ndfc") != b.get("ndfc"):
            out.append(f"- `{path}.{name}` — NDFC field `{a.get('ndfc')}` → `{b.get('ndfc')}`")
        ea, eb = [str(v) for v in a.get("enum") or []], [str(v) for v in b.get("enum") or []]
        if ea != eb:
            plus = [v for v in eb if v not in ea]
            minus = [v for v in ea if v not in eb]
            if plus or minus:
                out.append(f"- `{path}.{name}` — allowed values added: {codes(plus)}; removed: {codes(minus)}")
        if b.get("type") == "structure_array" and a.get("type") == "structure_array":
            diff_fields(a.get("fields") or {}, b.get("fields") or {}, a.get("required") or [],
                        b.get("required") or [], f"{path}.{name}", out)
    newly = [n for n in new_req if n not in old_req]
    dropped = [n for n in old_req if n not in new_req and n in new]
    if newly or dropped:
        out.append(f"- `{path}` — now required: {codes(newly)}; no longer required: {codes(dropped)}")
    if newly_typed:
        kinds = {"int": "an integer", "bool": "true/false"}
        out.append(f"- `{path}` — now checked as " + "; as ".join(
            f"{kinds[kind]}: {codes(names)}" for kind, names in sorted(newly_typed.items(), key=lambda i: i[0] != "int")))


def report(old: dict[str, Any], new: dict[str, Any]) -> str:
    def totals(reg: dict[str, Any]) -> tuple[int, int, int]:
        keys = [p for e in reg.values() for p in e.get("json_params", [])]
        return len(reg), len(keys), sum(len(p.get("fields") or {}) for p in keys)

    (ot, ok, of), (nt, nk, nf) = totals(old), totals(new)
    lines = [
        "# Policy JSON params encoding and validation changes", "",
        "The new registry contains encoding mappings only. Validation metadata below is read",
        "from its generated sibling `policy_json_params_schema.yml`, not removed from support.",
        "That schema also adds ND numeric ranges, text lengths/patterns and IP/MAC validation.", "",
        "| | Before | After |", "| --- | --- | --- |",
        f"| Templates | {ot} | {nt} |", f"| Encoded keys | {ok} | {nk} |", f"| Top-level fields | {of} | {nf} |", "",
    ]
    added = [t for t in new if t not in old]
    removed = [t for t in old if t not in new]
    changed = [t for t in new if t in old and new[t] != old[t]]
    if added:
        lines += [f"## Added templates ({len(added)})", "", "| Template | Keys |", "| --- | --- |"]
        for t in added:
            keys = ", ".join(f"`{p['key']}`" + (" (csv)" if p.get("type") == "csv" else "")
                             for p in new[t]["json_params"])
            lines.append(f"| `{t}` | {keys} |")
        lines.append("")
    if removed:
        lines += [f"## Removed templates ({len(removed)})", "", codes(removed), ""]
    if changed:
        lines += [f"## Changed templates ({len(changed)})", ""]
        for t in changed:
            lines += [f"### `{t}`", ""]
            old_keys = {p["key"]: p for p in old[t]["json_params"]}
            new_keys = {p["key"]: p for p in new[t]["json_params"]}
            body: list[str] = []
            for key in [k for k in new_keys if k not in old_keys]:
                p = new_keys[key]
                body.append(f"- added key `{key}`" + (
                    " (csv)" if p.get("type") == "csv" else f" with {len(p.get('fields') or {})} fields"))
            for key in [k for k in old_keys if k not in new_keys]:
                body.append(f"- removed key `{key}`")
            for key in [k for k in new_keys if k in old_keys]:
                a, b = old_keys[key], new_keys[key]
                if bool(a.get("mandatory")) != bool(b.get("mandatory")):
                    body.append(f"- `{key}` — " + ("now mandatory" if b.get("mandatory") else "no longer mandatory"))
                diff_fields(a.get("fields") or {}, b.get("fields") or {}, a.get("required") or [],
                            b.get("required") or [], key, body)
            lines += body + [""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--schema", type=Path,
                        help="Defaults to policy_json_params_schema.yml beside the new registry.")
    parser.add_argument("--output-md", type=Path)
    args = parser.parse_args()
    schema = yamale.make_schema(str(args.schema or args.new.with_name("policy_json_params_schema.yml")))
    new = validation_view(yaml.safe_load(args.new.read_text(encoding="utf-8")) or {}, schema)
    text = report(yaml.safe_load(args.old.read_text(encoding="utf-8")) or {}, new)
    if args.output_md:
        args.output_md.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote {args.output_md}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
