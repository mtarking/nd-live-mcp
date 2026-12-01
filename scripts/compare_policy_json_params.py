#!/usr/bin/env python3
"""Compare the NaC VXLAN encoding registry and Yamale schema with live ND templates.

`ansible-dc-vxlan/resources/policy_json_params.yml` declares, per NDFC policy
template, which `template_vars` keys are JSON-encoded structureArrays and the
field mappings of each entry. policy_json_params_schema.yml defines validation.
This script fetches every registry
template from a live ND (read-only GETs, same ND_* env as the MCP server) and
reports drift between the registry and what that ND release actually serves:

  * registry templates missing on the ND
  * registry keys that are not composite on the ND, and live composite
    parameters the registry does not map yet
  * per entry: live-only / registry-only fields and encoding shape mismatches
  * generated Yamale constraints vs live types, enums, unconditional mandatory
    flags, ranges, lengths and patterns, including nested structureArrays

Optionally it lists other templates of the same type/subtype that carry
JSON-encoded parameters (from a find_json_encoded_params.py report) as
registry candidates, apart from those NaC VXLAN does not cover
(nac_vxlan_scope.py), which are listed separately; and it saves each fetched
template's raw DSL content. With `--snapshot` it reads the templates from a
snapshot_templates.py folder instead of the live ND.

Usage:
    cd nd-live-mcp
    set -a; . ./.env; set +a
    .venv/bin/python scripts/compare_policy_json_params.py \
        --registry ../ansible-dc-vxlan/resources/policy_json_params.yml \
        --scan-report ../nd-native-templates-to-nac/4.3.1/json_encoded_params_report.json \
        --baseline-report scripts/json_encoded_params_report.json \
        --save-templates ../nd-native-templates-to-nac/4.3.1/templates \
        --output-md ../nd-native-templates-to-nac/4.3.1/policy_json_params_drift.md \
        --output-json ../nd-native-templates-to-nac/4.3.1/policy_json_params_drift.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import yaml

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from gen_policy_device_model import _walk, is_composite  # noqa: E402
from gen_policy_json_params_registry import schema_for_template  # noqa: E402
from nac_vxlan_scope import describe_scope, out_of_scope  # noqa: E402
from nd_template_dsl import parse_variables  # noqa: E402
from template_meta import Snapshot, template_tree  # noqa: E402

from nd.client import NdClient  # noqa: E402
from nd.config import NdConfig  # noqa: E402
from nd.errors import NdApiError  # noqa: E402


def split_valid(valid: Any) -> list[str]:
    """Normalise an ND `validValues` string ("a,b" / '"a","b"') into a list."""
    if not valid:
        return []
    if isinstance(valid, list):
        items = valid
    else:
        items = str(valid).split(",")
    return [str(v).strip().strip('"').strip("'").strip() for v in items if str(v).strip()]


def reg_spec(spec: Any) -> dict[str, Any]:
    """Normalise a registry field spec (plain NDFC name or mapping)."""
    return {"ndfc": spec} if isinstance(spec, str) else dict(spec)


def compare_fields(
    reg_fields: dict[str, Any],
    live_fields: list[dict[str, Any]],
    path: str,
) -> dict[str, Any]:
    """Diff one structureArray entry definition (registry vs live), recursively."""
    live_by = {f["name"]: f for f in live_fields}
    reg_by_ndfc: dict[str, tuple[str, dict[str, Any]]] = {}
    for snake_name, spec in reg_fields.items():
        norm = reg_spec(spec)
        reg_by_ndfc[norm["ndfc"]] = (snake_name, norm)

    result: dict[str, Any] = {
        "path": path,
        "live_only_fields": [
            {"ndfc": n, "type": f.get("type"), "mandatory": f.get("mandatory") == "true",
             "valid": split_valid(f.get("valid"))}
            for n, f in live_by.items() if n not in reg_by_ndfc
        ],
        "registry_only_fields": [
            {"field": sn, "ndfc": nd} for nd, (sn, _) in reg_by_ndfc.items() if nd not in live_by
        ],
        "enum_drift": [],
        "enum_unconstrained_in_registry": [],
        "enum_registry_only": [],
        "type_drift": [],
        "nested": [],
    }

    for nd_name, (snake_name, spec) in reg_by_ndfc.items():
        live = live_by.get(nd_name)
        if live is None:
            continue
        live_type = str(live.get("type") or "").lower()
        reg_type = spec.get("type")

        if reg_type == "structure_array":
            if "structure" not in live_type:
                result["type_drift"].append(
                    {"field": snake_name, "ndfc": nd_name, "registry": reg_type, "live": live.get("type")}
                )
                continue
            result["nested"].append(
                compare_fields(
                    spec.get("fields") or {},
                    live.get("fields") or [],
                    f"{path}.{snake_name}",
                )
            )
            continue
        if "structure" in live_type:
            result["type_drift"].append(
                {"field": snake_name, "ndfc": nd_name, "registry": reg_type or "scalar", "live": live.get("type")}
            )
            continue
        if reg_type in ("list", "csv") and not live_type.endswith("[]") and live_type != "string":
            result["type_drift"].append(
                {"field": snake_name, "ndfc": nd_name, "registry": reg_type, "live": live.get("type")}
            )
        if reg_type is None and live_type.endswith("[]"):
            result["type_drift"].append(
                {"field": snake_name, "ndfc": nd_name, "registry": "scalar", "live": live.get("type")}
            )
    result["mandatory_not_required"] = []
    result["required_not_mandatory"] = []
    result["unknown_required"] = []
    return result


def has_drift(node: dict[str, Any]) -> bool:
    keys = (
        "live_only_fields", "registry_only_fields", "enum_drift", "type_drift",
        "mandatory_not_required", "required_not_mandatory", "unknown_required",
    )
    return any(node.get(k) for k in keys) or any(has_drift(n) for n in node.get("nested", []))


def compare_schema(name: str, entry: dict[str, Any], tree: list[dict[str, Any]],
                   documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    root, expected = schema_for_template(name, entry, tree)
    actual_root, actual = documents
    differences = []
    if actual_root.get(name) != root:
        differences.append({"include": "(root)", "field": name,
                            "schema": actual_root.get(name), "live": root})
    for include, fields in expected.items():
        current = actual.get(include) or {}
        for field in dict.fromkeys([*fields, *current]):
            if current.get(field) != fields.get(field):
                differences.append({"include": include, "field": field,
                                    "schema": current.get(field), "live": fields.get(field)})
    return differences


def compare_template(client: NdClient, name: str, entry: dict[str, Any], save_dir: Path | None,
                     schema: list[dict[str, Any]]):
    record: dict[str, Any] = {"template": name, "on_nd": True, "keys": [],
                              "unmapped_live_params": [], "schema_drift": []}
    try:
        detail = client.manage_get(f"/configTemplates/{name}")
    except NdApiError as exc:
        if exc.status_code == 404:
            record["on_nd"] = False
            return record
        raise

    content = detail.get("content", "") or ""
    record["templateType"] = detail.get("templateType")
    record["templateSubType"] = detail.get("templateSubType")
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        (save_dir / f"{name}.template").write_text(content, encoding="utf-8")

    dsl_by_name = {f["name"]: f for f in parse_variables(content)}
    composite = [p for p in detail.get("parameters", []) if is_composite(p)]
    internal = {
        p.get("name") for p in composite
        if str((p.get("annotations") or {}).get("IsInternal", "")).strip('"').lower() == "true"
    }
    live_params = {p.get("name"): _walk(p, dsl_by_name.get(p.get("name"))) for p in composite}
    reg_keys = [jp["key"] for jp in entry.get("json_params", [])]
    record["internal_live_params"] = sorted(internal - set(reg_keys))

    for jp in entry.get("json_params", []):
        key = jp["key"]
        live = live_params.get(key)
        if live is None:
            record["keys"].append({"key": key, "status": "not_composite_on_nd"})
            continue
        diff = compare_fields(jp.get("fields") or {}, live["fields"], key)
        live_scalar_list = str(live["type"]).endswith("[]")
        if (jp.get("type") in ("csv", "list")) != live_scalar_list:
            diff["type_drift"].append(
                {"field": "(key)", "ndfc": key, "registry": jp.get("type") or "structure_array",
                 "live": live["type"]})
        diff.update({"key": key, "live_type": live["type"],
                     "status": "drift" if has_drift(diff) else "aligned"})
        record["keys"].append(diff)

    for pname, live in live_params.items():
        if pname not in reg_keys and pname not in internal:
            record["unmapped_live_params"].append(
                {"name": pname, "type": live["type"],
                 "fields": [
                     {"ndfc": f["name"], "type": f.get("type"),
                      "mandatory": f.get("mandatory") == "true", "valid": split_valid(f.get("valid"))}
                     for f in live["fields"]
                ]}
            )

    if not any(k.get("status") != "aligned" for k in record["keys"]):
        record["schema_drift"] = compare_schema(name, entry, template_tree(detail, content), schema)
    drift = (any(k.get("status") != "aligned" for k in record["keys"])
             or record["unmapped_live_params"] or record["schema_drift"])
    record["status"] = "drift" if drift else "aligned"
    return record


def candidates(scan: list[dict[str, Any]], baseline: list[dict[str, Any]] | None,
               registry: dict[str, Any], ttype: str, subtype: str) -> list[dict[str, Any]]:
    base_names = {r["name"] for r in baseline} if baseline is not None else None
    out = []
    for r in scan:
        if r["name"] in registry:
            continue
        if str(r.get("templateType")).lower() != ttype or str(r.get("templateSubType")).lower() != subtype:
            continue
        out.append({
            "template": r["name"],
            "new_vs_baseline": None if base_names is None else r["name"] not in base_names,
            "composite_parameters": r["composite_parameters"],
        })
    return out


def split_scope(client: NdClient, found: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate the candidates NaC VXLAN does not cover; scan reports carry no platforms."""
    kept, excluded = [], []
    for cand in found:
        detail = client.manage_get(f"/configTemplates/{cand['template']}")
        platforms = detail.get("supportedPlatforms")
        reason = out_of_scope(cand["template"], platforms, template_tree(detail, detail.get("content") or ""))
        if reason:
            excluded.append({**cand, "supported_platforms": platforms, "reason": reason})
        else:
            kept.append(cand)
    return kept, excluded


class SnapshotClient:
    """Answers `/configTemplates/<name>` from a snapshot_templates.py folder."""

    def __init__(self, snap: Snapshot) -> None:
        self.snap = snap

    def manage_get(self, path: str) -> dict[str, Any]:
        name = path.rsplit("/", 1)[-1]
        if name not in self.snap.details:
            raise NdApiError(f"{name} is not in the snapshot", status_code=404)
        return {**self.snap.details[name], "content": self.snap.content(name)}


def collect(client: Any, registry: dict[str, Any], schema: list[dict[str, Any]],
            args: argparse.Namespace, scan: list[dict[str, Any]] | None,
            baseline: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None,
                                                            list[dict[str, Any]] | None]:
    templates = []
    for idx, (name, entry) in enumerate(registry.items(), start=1):
        print(f"[{idx}/{len(registry)}] {name}", file=sys.stderr)
        templates.append(compare_template(client, name, entry, args.save_templates, schema))
    if scan is None:
        return templates, None, None
    found = candidates(scan, baseline, registry, args.candidate_type.lower(), args.candidate_subtype.lower())
    return (templates, *split_scope(client, found))


def git_describe(path: Path) -> dict[str, str | None]:
    def run(*args: str) -> str | None:
        try:
            return subprocess.run(
                ["git", "-C", str(path.parent), *args], capture_output=True, text=True, check=True
            ).stdout.strip() or None
        except (OSError, subprocess.CalledProcessError):
            return None

    return {
        "commit": run("log", "-1", "--format=%H", "--", path.name),
        "head": run("rev-parse", "HEAD"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": "yes" if run("status", "--porcelain", "--", path.name) else "no",
    }


# -- Markdown ----------------------------------------------------------------


def _codes(items: list[str]) -> str:
    return ", ".join(f"`{i}`" for i in items) if items else "—"


def _md_node(lines: list[str], node: dict[str, Any]) -> None:
    path = node["path"]
    if node["live_only_fields"]:
        lines.append(f"- **`{path}` — fields on ND, not in registry:**")
        for f in node["live_only_fields"]:
            extra = f" enum: {_codes(f['valid'])}" if f["valid"] else ""
            mand = " (mandatory)" if f["mandatory"] else ""
            lines.append(f"  - `{f['ndfc']}` ({f['type']}){mand}{extra}")
    if node["registry_only_fields"]:
        lines.append(
            f"- **`{path}` — registry fields not on ND:** "
            + ", ".join(f"`{f['field']}` → `{f['ndfc']}`" for f in node["registry_only_fields"])
        )
    for e in node["enum_drift"]:
        lines.append(
            f"- **`{path}.{e['field']}` enum** — on ND only: {_codes(e['live_only'])}; "
            f"registry only: {_codes(e['registry_only'])}"
        )
    for t in node["type_drift"]:
        lines.append(
            f"- **`{path}.{t['field']}` type** — registry `{t['registry']}`, ND `{t['live']}`"
        )
    if node["mandatory_not_required"]:
        lines.append(
            f"- `{path}` — mandatory on ND but not in `required`: {_codes(node['mandatory_not_required'])}"
        )
    if node["required_not_mandatory"]:
        lines.append(
            f"- `{path}` — in `required` but not unconditionally mandatory on ND: "
            f"{_codes(node['required_not_mandatory'])}"
        )
    if node["unknown_required"]:
        lines.append(f"- `{path}` — `required` names no field: {_codes(node['unknown_required'])}")
    for e in node["enum_unconstrained_in_registry"]:
        lines.append(
            f"- _info:_ `{path}.{e['field']}` is free-form in the registry; ND lists "
            f"{len(e['live_values'])} valid values: {_codes(e['live_values'])}"
        )
    for e in node["enum_registry_only"]:
        lines.append(
            f"- _info:_ `{path}.{e['field']}` has a registry enum; ND exposes no validValues"
        )
    for child in node["nested"]:
        _md_node(lines, child)


def render_markdown(report: dict[str, Any]) -> str:
    nd, reg = report["nd"], report["registry"]
    captured = nd.get("captured")
    lines = [
        f"# policy_json_params.yml vs ND {nd.get('version') or ''} {'templates' if captured else 'live templates'}",
        "",
        f"- **Registry:** `{reg['path']}` — commit `{reg.get('commit')}` "
        f"(checkout `{reg.get('branch')}` @ `{(reg.get('head') or '')[:7]}`, "
        f"uncommitted changes: {reg.get('dirty')})",
        f"- **ND:** `{nd['host']}` — Nexus Dashboard `{nd.get('version')}`"
        + (f", templates captured {captured}" if captured else ""),
        f"- **Generated:** {report['generated']} by `nd-live-mcp/scripts/compare_policy_json_params.py` "
        + ("(offline, from the `snapshot_templates.py` snapshot)" if captured else "(read-only GETs)"),
        "",
        f"- **Yamale schema:** `{report.get('schema', {}).get('path', '')}`",
        "",
        "Encoding fields are compared by NDFC nvPair name. The generated Yamale schema is",
        "compared with live types, enums, unconditional mandatory flags, ranges, lengths and",
        "patterns. Nested fields use API metadata with the template DSL as fallback.",
        "Conditional requirements remain with ND.",
        "",
        "## Summary",
        "",
        "| Template | On ND | Keys (registry → aligned) | Unmapped ND keys | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for t in report["templates"]:
        if not t["on_nd"]:
            lines.append(f"| `{t['template']}` | **no** | — | — | missing on ND |")
            continue
        aligned = sum(1 for k in t["keys"] if k.get("status") == "aligned")
        unmapped = _codes([u["name"] for u in t["unmapped_live_params"]])
        if t.get("internal_live_params"):
            unmapped += f" (internal, not authored: {_codes(t['internal_live_params'])})"
        lines.append(
            f"| `{t['template']}` | yes | {len(t['keys'])} → {aligned} | {unmapped} | {t['status']} |"
        )

    lines += ["", "## Details", ""]
    for t in report["templates"]:
        if t["on_nd"] and t["status"] == "aligned" and not any(
            k.get("enum_unconstrained_in_registry") or k.get("enum_registry_only") for k in t["keys"]
        ):
            continue
        lines.append(f"### `{t['template']}`")
        lines.append("")
        if not t["on_nd"]:
            lines += ["Template is not present on this ND.", ""]
            continue
        for k in t["keys"]:
            if k["status"] == "not_composite_on_nd":
                lines.append(f"- **`{k['key']}` — not a composite parameter on this ND**")
                continue
            _md_node(lines, k)
        for change in t.get("schema_drift", []):
            lines.append(f"- **Yamale `{change['include']}.{change['field']}`**")
            lines.append(f"  - Schema: `{change['schema']}`")
            lines.append(f"  - Live ND: `{change['live']}`")
        for u in t["unmapped_live_params"]:
            lines.append(f"- **Unmapped ND parameter `{u['name']}` ({u['type']})** — fields:")
            for f in u["fields"]:
                extra = f" enum: {_codes(f['valid'])}" if f["valid"] else ""
                mand = " (mandatory)" if f["mandatory"] else ""
                lines.append(f"  - `{f['ndfc']}` ({f['type']}){mand}{extra}")
        lines.append("")

    cands = report.get("candidates")
    if cands is not None:
        lines += [
            "## Registry candidates",
            "",
            f"Other `{report['candidate_scope']}` templates on this ND with JSON-encoded parameters "
            "that the registry does not cover.",
            "",
        ]
        if cands:
            lines += ["| Template | New vs baseline scan | JSON-encoded parameters |", "| --- | --- | --- |"]
        else:
            lines.append("None.")
        for c in cands:
            new = {True: "yes", False: "no", None: "n/a"}[c["new_vs_baseline"]]
            params = "<br>".join(
                f"`{p['name']}` ({p['parameterType']})" for p in c["composite_parameters"]
            )
            lines.append(f"| `{c['template']}` | {new} | {params} |")
        lines.append("")
    excluded = report.get("out_of_scope")
    if excluded:
        lines += [
            "## Out of scope for NaC VXLAN",
            "",
            "Templates with JSON-encoded parameters that NaC VXLAN does not cover: templates "
            f"{describe_scope(lambda s: f'`{s}`')}. They are left out of the registry and the documentation.",
            "",
            "| Template | Reason | Supported platforms | JSON-encoded parameters |",
            "| --- | --- | --- | --- |",
        ]
        for c in excluded:
            params = "<br>".join(f"`{p['name']}` ({p['parameterType']})" for p in c["composite_parameters"])
            platforms = ", ".join(c.get("supported_platforms") or []) or "—"
            lines.append(f"| `{c['template']}` | {c['reason']} | {platforms} | {params} |")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--schema", type=Path,
                        help="Yamale schema (default: policy_json_params_schema.yml beside --registry).")
    parser.add_argument("--scan-report", type=Path, help="find_json_encoded_params.py JSON for candidates.")
    parser.add_argument("--baseline-report", type=Path, help="Older scan JSON to flag new candidates.")
    parser.add_argument("--candidate-type", default="policy")
    parser.add_argument("--candidate-subtype", default="device")
    parser.add_argument("--save-templates", type=Path, help="Write each registry template's DSL here.")
    parser.add_argument("--snapshot", type=Path,
                        help="Compare with a snapshot_templates.py folder instead of the live ND (offline).")
    parser.add_argument("--output-md", type=Path)
    parser.add_argument("--output-json", type=Path)
    args = parser.parse_args()

    registry = yaml.safe_load(args.registry.read_text(encoding="utf-8")) or {}
    schema_path = args.schema or args.registry.with_name("policy_json_params_schema.yml")
    schema = list(yaml.safe_load_all(schema_path.read_text(encoding="utf-8")))
    if len(schema) != 2 or not all(isinstance(doc, dict) for doc in schema):
        raise SystemExit("The policy Yamale schema must have exactly two mapping documents.")
    if set(schema[0]) != set(registry):
        raise SystemExit("The registry and Yamale schema must cover the same template names.")
    scan = json.loads(args.scan_report.read_text(encoding="utf-8")) if args.scan_report else None
    baseline = json.loads(args.baseline_report.read_text(encoding="utf-8")) if args.baseline_report else None
    if args.snapshot:
        snap = Snapshot(args.snapshot)
        nd = {"host": snap.source["host"], "version": snap.source["nd_version"], "captured": snap.source["captured"]}
        templates, in_scope, excluded = collect(SnapshotClient(snap), registry, schema, args, scan, baseline)
    else:
        config = NdConfig.from_env()
        with NdClient(config) as client:
            try:
                version = client.get("", "/version.json").get("build_version")
            except Exception:  # noqa: BLE001 - version is informational only
                version = None
            nd = {"host": config.host, "version": version}
            templates, in_scope, excluded = collect(client, registry, schema, args, scan, baseline)

    report: dict[str, Any] = {
        "generated": date.today().isoformat(),
        "nd": nd,
        "registry": {"path": str(args.registry), **git_describe(args.registry.resolve())},
        "schema": {"path": str(schema_path), **git_describe(schema_path.resolve())},
        "templates": templates,
    }
    if scan is not None:
        report["candidate_scope"] = f"{args.candidate_type}/{args.candidate_subtype}"
        report["candidates"] = in_scope
        report["out_of_scope"] = excluded

    aligned = sum(1 for t in templates if t.get("status") == "aligned")
    print(f"{aligned}/{len(templates)} registry template(s) aligned with ND {nd['version']}.")
    if args.output_json:
        args.output_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote JSON report -> {args.output_json}")
    if args.output_md:
        args.output_md.write_text(render_markdown(report), encoding="utf-8")
        print(f"Wrote Markdown report -> {args.output_md}")
    return 0 if aligned == len(templates) and not in_scope else 1


if __name__ == "__main__":
    raise SystemExit(main())
