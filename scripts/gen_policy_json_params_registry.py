#!/usr/bin/env python3
"""Generate the NaC VXLAN encoding registry and Yamale schema from an ND snapshot.

Reads a snapshot written by `snapshot_templates.py` (API detail for every
policy/device template plus each template's raw content) and emits one
registry entry per template that has a JSON-encoded/array parameter:

  * top-level structureArray  -> `- key: <PARAM>` with `fields`;
    prep_006 sends `{"<PARAM>": [ {FIELD: "value"} ]}` (every ND template
    decodes the value keyed by its own parameter name).
  * top-level string[]/ipAddress[] -> `- key: <PARAM>` with `type: csv`;
    ND passes these as comma-separated strings (templateCli `foreach`, Jython
    `.split(",")`).
  * nested structureArray field -> `type: structure_array` (stringified
    `{"<FIELD>": [...]}`, the shape route_map_enhanced/sgm decode).
  * nested string[]/ipAddress[] field -> `type: csv` (templates split on ",").
  * Types, enums, mandatory flags, ranges, lengths and patterns are emitted into
    policy_json_params_schema.yml, not the encoding registry.

Field order follows the template DSL (the order ND shows); fields that already
exist in the current registry keep their snake_case name and position, so
existing user data keeps working. Internal (`IsInternal=true`) top-level
parameters are not authored by users and are skipped; internal fields inside a
structureArray are kept because templates expect the full field set. Templates
outside NaC VXLAN's scope (see nac_vxlan_scope.py) are not generated.

Usage:
    cd nd-live-mcp
    .venv/bin/python scripts/gen_policy_json_params_registry.py \
        --snapshot ../nd-native-templates-to-nac/4.3.1 \
        --registry ../ansible-dc-vxlan/resources/policy_json_params.yml
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any

import yaml
import yamale

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from gen_policy_device_model import _walk, is_composite, snake  # noqa: E402
from nac_vxlan_scope import describe_scope, out_of_scope  # noqa: E402
from nd_template_dsl import parse_variables  # noqa: E402
from template_meta import Snapshot, template_tree  # noqa: E402

ENUM_FLOW_MAX = 85
RULE = "# " + "\u2550" * 78

HEADER = """\
{rule}
# Policy JSON Params — structured -> NDFC JSON-encoded nvPair registry
#
# Consumed by:
#   - plugins/action/common/prepare_plugins/prep_006_policy_json_params.py
#       Encodes structured template_vars into the JSON string NDFC expects.
#   - roles/validate/files/rules/common/550_policy_json_params.py
#       Selects the encoded keys; validates them with policy_json_params_schema.yml.
#
# Lets users author NDFC "structureArray" nvPairs (e.g. ip_acl ACES) as native,
# typed YAML lists instead of hand-escaped JSON strings. The prepare plugin
# converts each declared param into {{"<wrapper_key>": [ {{NDFC_FIELD: "value"}} ]}}
# and json-encodes it; ndfc_policy.j2 then emits it as a quoted scalar. Vars may
# be authored inline under template_vars or in an external .yml/.yaml file via
# the NaC `filename` convention — prep_006 loads the file before encoding.
#
# Entries are generated from the policy/device templates of Nexus Dashboard
# {nd_version} (captured {captured}): every template with a structureArray or
# string[]/ipAddress[] parameter that NaC VXLAN covers. Template, parameter and
# NDFC field names come from that release;
# existing snake_case field names are kept. NDFC nvPair names are preserved
# exactly; fields map snake_case -> nvPair name.
#
{scope}
#
# Entry schema (per NDFC template_name):
#   json_params:                  # list of template_vars keys that are encoded
#     - key: <TEMPLATE_VARS_KEY>  # key under policy.template_vars holding the list
#       wrapper_key: <STR>        # optional; top-level JSON key (defaults to key)
#       fields:                   # snake_case (user) field -> NDFC nvPair field.
#                                 # The full field set NDFC expects. Omitted
#                                 # scalar fields become ""; complex fields
#                                 # retain their empty-container encoding.
#     - key: <TEMPLATE_VARS_KEY>  # NDFC string[]/ipAddress[] template parameter:
#       type: csv                 # YAML list of scalars -> comma-separated string
#
# Each `fields` value is one of:
#   1. NDFC field name (str)                        -> scalar nvPair
#   2. {{ndfc: <NAME>, type: list}}                   -> scalar list -> JSON array
#   3. {{ndfc: <NAME>, type: csv}}                    -> YAML list -> comma-
#                                                      separated string; NDFC
#                                                      "string[]"/"ipAddress[]"
#                                                      fields are read as CSV
#                                                      (e.g. route_map_enhanced
#                                                      prefixListNames).
#   4. {{ndfc: <NAME>, type: structure_array,        -> NESTED structureArray;
#        wrapper_key: <STR>, fields: {{...}}}}            fields recurse
#
# Validation is defined in policy_json_params_schema.yml, generated alongside
# this file. Rule 550 uses Yamale in strict mode before prep_006 encodes values.
#
# Complex fields (type list/structure_array) are JSON-stringified by default
# (NDFC nvPair values are strings). Add `stringify: false` to embed an inline
# nested JSON value instead. Example of a nested structureArray field:
#
#   entries:
#     type: structure_array
#     ndfc: entries
#     wrapper_key: entries
#     fields:
#       action: ACTION
#       sequence_number: SEQUENCE_NUMBER
#       rule_entries:                 # nested structureArray within each entry
#         type: structure_array
#         ndfc: RULE_ENTRIES
#         fields:
#           rule_type: RULE_TYPE
#           prefix_list_names: {{ndfc: PREFIX_LIST_NAMES, type: csv}}
#
# Backward compatible: if a user still supplies the value as a raw string
# it is left untouched (only list values are encoded).
{rule}
"""


def split_valid(valid: Any) -> list[str]:
    if not valid:
        return []
    items = valid if isinstance(valid, list) else str(valid).split(",")
    return [str(v).strip().strip('"').strip("'").strip() for v in items if str(v).strip()]


def ndfc_of(spec: Any) -> str:
    return spec if isinstance(spec, str) else spec["ndfc"]


def is_internal(param: dict[str, Any]) -> bool:
    value = (param.get("annotations") or {}).get("IsInternal", "")
    return str(value).strip().strip('"').lower() == "true"


def merge_order(dsl_names: list[str], existing: list[str], present: list[str]) -> list[str]:
    """Existing names keep their order; new names go after their DSL predecessor."""
    result = [n for n in existing if n in present]
    for idx, name in enumerate(dsl_names):
        if name in result or name not in present:
            continue
        prev = next((p for p in reversed(dsl_names[:idx]) if p in result), None)
        result.insert(result.index(prev) + 1 if prev else 0, name)
    result += [n for n in present if n not in result]
    return result


class Builder:
    def __init__(self) -> None:
        self.notes: list[str] = []
        self.reused = 0
        self.generated = 0

    def fields(self, fields: list[dict[str, Any]], dsl_node: dict[str, Any] | None,
               existing: dict[str, Any] | None, path: str) -> tuple[dict[str, Any], list[str]]:
        existing = existing or {}
        by_ndfc = {ndfc_of(spec): (name, spec) for name, spec in existing.items()}
        live = {f["name"]: f for f in fields}
        dsl_children = {f["name"]: f for f in (dsl_node or {}).get("fields") or []}
        order = merge_order(list(dsl_children), [ndfc_of(s) for s in existing.values()], list(live))

        out: dict[str, Any] = {}
        required: list[str] = []
        for ndfc in order:
            field = live[ndfc]
            if ndfc in by_ndfc:
                name, old = by_ndfc[ndfc]
                self.reused += 1
            else:
                name, old = snake(ndfc), None
                self.generated += 1
            if name in out:
                raise SystemExit(f"{path}: snake_case collision on {name!r} ({ndfc})")
            ftype = str(field.get("type") or "").lower()
            if "struct" in ftype:
                if "array" not in ftype:
                    raise SystemExit(f"{path}.{ndfc}: single (non-array) struct is not supported")
                sub, _ = self.fields(
                    field.get("fields") or [], dsl_children.get(ndfc),
                    old.get("fields") if isinstance(old, dict) else None, f"{path}.{name}",
                )
                spec: Any = {"type": "structure_array", "ndfc": ndfc}
                for extra in ("wrapper_key", "stringify"):
                    if isinstance(old, dict) and extra in old:
                        spec[extra] = old[extra]
                spec["fields"] = sub
            elif ftype.endswith("[]"):
                spec = {"ndfc": ndfc, "type": "csv"}
            else:
                spec = ndfc
            if str(field.get("mandatory", "")).strip('"').lower() == "true":
                required.append(name)
            out[name] = spec
        return out, required

    def template(self, detail: dict[str, Any], content: str,
                 existing: dict[str, Any] | None) -> dict[str, Any] | None:
        dsl = {f["name"]: f for f in parse_variables(content)}
        params = {p["name"]: p for p in detail.get("parameters") or [] if is_composite(p)}
        old_params = {jp["key"]: jp for jp in (existing or {}).get("json_params", [])}
        order = merge_order(list(dsl), list(old_params), list(params))

        json_params = []
        for key in order:
            param = params[key]
            if is_internal(param):
                self.notes.append(f"{detail['name']}.{key}: internal parameter skipped")
                continue
            ptype = str(param.get("parameterType") or "").lower()
            if "struct" in ptype and "array" not in ptype:
                raise SystemExit(f"{detail['name']}.{key}: single (non-array) struct is not supported")
            entry: dict[str, Any] = {"key": key}
            old = old_params.get(key) or {}
            if ptype.endswith("[]"):
                entry["type"] = "csv"
            else:
                walked = _walk(param, dsl.get(key))
                if "wrapper_key" in old:
                    entry["wrapper_key"] = old["wrapper_key"]
                entry["fields"], _ = self.fields(
                    walked["fields"], dsl.get(key), old.get("fields"), f"{detail['name']}.{key}")
            json_params.append(entry)
        return {"json_params": json_params} if json_params else None


# -- YAML emitter --------------------------------------------------------------


def scalar(value: Any) -> str:
    text = str(value)
    plain = (
        text != ""
        and text == text.strip()
        and not text[0].isdigit()
        and not re.search(r"[:#\[\]{},&*!|>'\"%@`]", text)
        and not text.startswith(("-", "?"))
    )
    if plain:
        try:
            plain = yaml.safe_load(text) == text
        except yaml.YAMLError:
            plain = False
    return text if plain else "'" + text.replace("'", "''") + "'"


def flow(values: list[Any]) -> str:
    return "[" + ", ".join(scalar(v) for v in values) + "]"


def emit_fields(fields: dict[str, Any], indent: int) -> list[str]:
    pad = " " * indent
    lines: list[str] = []
    for name, spec in fields.items():
        if isinstance(spec, str):
            lines.append(f"{pad}{name}: {scalar(spec)}")
            continue
        lines.append(f"{pad}{name}:")
        inner = " " * (indent + 2)
        if spec.get("type") == "structure_array":
            lines.append(f"{inner}type: structure_array")
            lines.append(f"{inner}ndfc: {scalar(spec['ndfc'])}")
            for extra in ("wrapper_key", "stringify"):
                if extra in spec:
                    value = spec[extra]
                    lines.append(f"{inner}{extra}: {str(value).lower() if isinstance(value, bool) else scalar(value)}")
            lines.append(f"{inner}fields:")
            lines += emit_fields(spec["fields"], indent + 4)
            if spec.get("required"):
                lines.append(f"{inner}required: {flow(spec['required'])}")
            continue
        lines.append(f"{inner}ndfc: {scalar(spec['ndfc'])}")
        if "type" in spec:
            lines.append(f"{inner}type: {spec['type']}")
        if "enum" in spec:
            line = f"{inner}enum: {flow(spec['enum'])}"
            if len(line) <= ENUM_FLOW_MAX:
                lines.append(line)
            else:
                lines.append(f"{inner}enum:")
                lines += [f"{inner}  - {scalar(v)}" for v in spec["enum"]]
    return lines


def emit(registry: dict[str, Any]) -> str:
    lines: list[str] = []
    for template, entry in registry.items():
        lines.append(f"{template}:")
        lines.append("  json_params:")
        for jp in entry["json_params"]:
            lines.append(f"    - key: {scalar(jp['key'])}")
            if "wrapper_key" in jp:
                lines.append(f"      wrapper_key: {scalar(jp['wrapper_key'])}")
            if "type" in jp:
                lines.append(f"      type: {jp['type']}")
            if jp.get("mandatory"):
                lines.append("      mandatory: true")
            if "fields" in jp:
                lines.append("      fields:")
                lines += emit_fields(jp["fields"], 8)
            if jp.get("required"):
                lines.append(f"      required: {flow(jp['required'])}")
        lines.append("")
    return "\n".join(lines)


IP_TYPES = {
    "ipaddress", "ipaddresswithoutprefix", "ipv4address", "ipv6address",
    "ipv4addresswithoutprefix", "ipv6addresswithoutprefix",
    "ipv4addresswithsubnet", "ipv6addresswithsubnet", "ipv6addresswithprefix",
    "ipaddresswithsubnet", "ipaddresswithprefix",
}


def literal(value: Any) -> str:
    """Adjacent Python string literals keep long ND regexes intact and readable."""
    if not isinstance(value, str):
        return repr(value)
    parts: list[str] = []
    chunk = ""
    for char in value:
        if chunk and len(ascii(chunk + char)) > 100:
            parts.append(ascii(chunk))
            chunk = ""
        chunk += char
    return "\n".join(parts + [ascii(chunk)])


def call(tag: str, args: list[str] | None = None, **kwargs: Any) -> str:
    parts = (args or []) + [f"{k}={literal(v)}" for k, v in kwargs.items()]
    body = ", ".join(parts)
    if "\n" in body or len(tag) + len(body) > 100:
        return f"{tag}(\n  " + ",\n  ".join(part.replace("\n", "\n  ") for part in parts) + "\n)"
    return f"{tag}({body})"


def scalar_validator(node: dict[str, Any], **options: Any) -> str:
    """Native Yamale constraints; ND-specific IP shape is metadata for rule 550."""
    kind = node["type"].lower()
    values = node.get("valid") or []
    if values:
        return call("enum", [literal(v) for v in values], **options)
    if kind in ("integer", "long"):
        limits = {k: int(node[k]) for k in ("min", "max") if node.get(k) not in (None, "")}
        return call("int", **limits, **options)
    if kind == "boolean":
        return call("bool", **options)
    if kind in IP_TYPES:
        version = {"ipv4": 4, "ipv6": 6}.get(kind[:4])
        return call("ip", **({"version": version} if version else {}), nd_type=kind, **options)
    if kind == "macaddress":
        return call("mac", **options)
    if kind not in ("string", "interface", "interfacerange", "integerrange"):
        raise ValueError(f"{node['name']}: unsupported ND scalar type {node['type']!r}")
    limits = {key: int(node[source]) for key, source in (("min", "min_length"), ("max", "max_length"))
              if node.get(source) not in (None, "")}
    if str(node.get("mandatory", "")).lower() == "true":
        limits["min"] = max(1, limits.get("min", 0))
    if node.get("regex"):
        re.compile(node["regex"])
        limits["matches"] = node["regex"]
    return call("str", **limits, **options)


def schema_for_template(template: str, entry: dict[str, Any],
                        tree: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Build includes using the registry's canonical names, never a second snake conversion."""
    includes: dict[str, Any] = {}
    root_name = f"policy_{template}"

    def validator(node: dict[str, Any], spec: Any, path: str, top: bool = False) -> str:
        kind = node["type"].lower()
        options: dict[str, Any] = {}
        if str(node.get("mandatory", "")).lower() != "true":
            options["required"] = False
        if kind == "ipaddresslist":
            options["nd_type"] = kind
        hint = node.get("description") or node.get("display")
        if hint:
            options["desc"] = hint
        native_options = {} if top else options
        if isinstance(spec, dict) and spec.get("type") == "structure_array":
            fields(spec["fields"], node.get("fields") or [], path)
            base = call("list", [call("include", [literal(path)])], min=1, **native_options)
        elif kind.endswith("[]"):
            item = dict(node, type=node["type"][:-2], mandatory="true")
            base = call("list", [validator(item, None, path + "_item")], **native_options)
        elif kind == "ipaddresslist":
            item = dict(node, type="ipAddressWithoutPrefix", mandatory="true", valid=[])
            base = call("list", [validator(item, None, path + "_item")], min=1, **native_options)
        else:
            base = scalar_validator(node, **native_options)
        if top:
            return call("any", [base, "str(min=1)"], **options)
        return base

    def fields(mapping: dict[str, Any], nodes: list[dict[str, Any]], path: str) -> None:
        by_name = {n["name"]: n for n in nodes}
        includes[path] = {
            name: validator(by_name[ndfc_of(spec)], spec, f"{path}_{name}")
            for name, spec in mapping.items()
        }

    by_name = {n["name"]: n for n in tree}
    includes[root_name] = {}
    for param in entry["json_params"]:
        key = param["key"]
        spec = dict(param, type="structure_array") if "fields" in param else param
        includes[root_name][key] = validator(by_name[key], spec, f"{root_name}_{key}", top=True)
    return call("include", [literal(root_name)], required=False), includes


def build_schema(registry: dict[str, Any], snap: Snapshot) -> tuple[dict[str, str], dict[str, Any]]:
    root: dict[str, str] = {}
    includes: dict[str, Any] = {}
    for template, entry in registry.items():
        root[template], additions = schema_for_template(template, entry, snap.tree(template))
        overlap = set(includes) & set(additions)
        if overlap:
            raise ValueError(f"Yamale include name collision: {sorted(overlap)}")
        includes.update(additions)
    return root, includes


class SchemaDumper(yaml.SafeDumper):
    pass


def schema_string(dumper: yaml.SafeDumper, value: str) -> Any:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


SchemaDumper.add_representer(str, schema_string)


def license_block(registry_text: str) -> str:
    """Everything before the documentation banner (the collection's license header)."""
    idx = registry_text.find("# \u2550")
    return registry_text[:idx] if idx > 0 else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--snapshot", type=Path, required=True,
                        help="Folder with policy_device_templates.json and templates/.")
    parser.add_argument("--registry", type=Path, required=True,
                        help="Current policy_json_params.yml (names, license header).")
    parser.add_argument("--out", type=Path, help="Output path (default: --registry).")
    parser.add_argument("--schema-out", type=Path,
                        help="Yamale schema output (default: policy_json_params_schema.yml beside --out).")
    parser.add_argument("--proposal-out", type=Path,
                        help="Snapshot schema copy (default: <snapshot>/policy_device_templates.proposal.yaml).")
    parser.add_argument("--report", type=Path, help="Write a JSON summary here.")
    args = parser.parse_args(argv)

    snap = json.loads((args.snapshot / "policy_device_templates.json").read_text(encoding="utf-8"))
    current_text = args.registry.read_text(encoding="utf-8")
    current = yaml.safe_load(current_text) or {}

    builder = Builder()
    registry: dict[str, Any] = {}
    excluded: dict[str, str] = {}
    for detail in sorted(snap["templates"], key=lambda t: t["name"].lower()):
        if not any(is_composite(p) for p in detail.get("parameters") or []):
            continue
        content = (args.snapshot / "templates" / f"{detail['name']}.template").read_text(encoding="utf-8")
        reason = out_of_scope(detail["name"], detail.get("supportedPlatforms"), template_tree(detail, content))
        if reason:
            excluded[detail["name"]] = reason
            continue
        entry = builder.template(detail, content, current.get(detail["name"]))
        if entry:
            registry[detail["name"]] = entry
        else:
            builder.notes.append(f"{detail['name']}: no user-authored encoded parameter; skipped")

    dropped = sorted(set(current) - set(registry) - set(excluded))
    if dropped:
        builder.notes.append(f"templates removed (not served by this release): {dropped}")
    if excluded:
        builder.notes.append(f"{len(excluded)} out-of-scope templates not generated: "
                             + ", ".join(f"{name} ({why})" for name, why in excluded.items()))

    source = snap["source"]
    scope = textwrap.fill(f"Not covered by NaC VXLAN, so not listed: templates {describe_scope()}.",
                          width=80, initial_indent="# ", subsequent_indent="# ",
                          break_on_hyphens=False, break_long_words=False)
    text = license_block(current_text) + HEADER.format(
        rule=RULE, nd_version=source["nd_version"], captured=source["captured"], scope=scope,
    ) + "\n" + emit(registry)
    if yaml.safe_load(text) != registry:
        raise SystemExit("Emitted YAML does not round-trip to the generated registry.")

    out = args.out or args.registry
    schema_out = args.schema_out or out.with_name("policy_json_params_schema.yml")
    proposal_out = args.proposal_out or args.snapshot / "policy_device_templates.proposal.yaml"
    documents = build_schema(registry, Snapshot(args.snapshot))
    schema_text = license_block(current_text) + (
        "# Policy JSON Params - generated Yamale validation schema\n"
        f"# ND {source['nd_version']}, snapshot captured {source['captured']}.\n"
        "# Generated with policy_json_params.yml by gen_policy_json_params_registry.py.\n"
        "# Root keys are template_name values; includes use canonical registry field names.\n"
        "# Native Yamale validators enforce types, enums, ranges, lengths and patterns.\n"
        "# Scalars use native types; no environment-placeholder regex unions are emitted.\n"
        "# Rule 550's scalar adapters exempt unresolved env_var_ placeholders at runtime.\n"
        "# any(list(...), str(...)) is retained only for raw top-level string compatibility.\n"
        "# desc is an error hint; nd_type lets rule 550 distinguish bare IPs/prefixes\n"
        "# and normalize comma-separated IP lists. These metadata keywords are not\n"
        "# additional native Yamale constraints; use rule 550 for the full NaC contract.\n"
        "# Rule 550 drops known empty fields and normalizes numeric text/enum values\n"
        "# in a validation-only copy. Raw top-level strings retain pass-through support.\n"
        "# Conditional requirements and switch/interface existence stay with ND.\n"
        f"{scope}\n"
    ) + yaml.dump_all(documents, Dumper=SchemaDumper, sort_keys=False, width=160, allow_unicode=False)
    yamale.make_schema(content=schema_text)
    out.write_text(text, encoding="utf-8")
    schema_out.write_text(schema_text, encoding="utf-8")
    proposal_out.write_text(schema_text, encoding="utf-8")
    n_keys = sum(len(e["json_params"]) for e in registry.values())
    print(f"Wrote {out}: {len(registry)} templates, {n_keys} keys "
          f"({builder.reused} field names reused, {builder.generated} generated)")
    print(f"Wrote {schema_out} and {proposal_out}: {len(documents[1])} Yamale includes")
    for note in builder.notes:
        print(f"note: {note}")
    if args.report:
        args.report.write_text(json.dumps({
            "source": source, "templates": len(registry), "keys": n_keys,
            "fields_reused": builder.reused, "fields_generated": builder.generated,
            "out_of_scope": excluded, "notes": builder.notes,
        }, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
