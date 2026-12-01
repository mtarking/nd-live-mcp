#!/usr/bin/env python3
"""Add starter descriptions and examples to policy_json_params_docs/templates.yml.

For every registry template without an entry, writes ND's template description
and an example policy built from the snapshot metadata: every unconditionally
mandatory parameter, each registry key with one entry (its required fields
plus up to two optional fields that have an ND default) and two values for
comma-separated list keys. Sample values honour ND defaults, valid values,
min/max, length limits and regular expressions. Existing entries are kept
verbatim; the file is rewritten in registry order. Review the output — the
HTML generator re-validates every example before publishing.

Usage:
    cd nd-live-mcp
    .venv/bin/python scripts/scaffold_policy_json_params_docs.py \
        --registry ../ansible-dc-vxlan/resources/policy_json_params.yml \
        --snapshot ../nd-native-templates-to-nac/4.3.1
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from gen_policy_device_model import snake  # noqa: E402
from template_meta import Snapshot, effective, required_now, shown, violations  # noqa: E402

META = _SCRIPTS / "policy_json_params_docs" / "templates.yml"

TYPE_SAMPLES = {
    "ipv4address": "10.1.1.1", "ipaddress": "10.1.1.1", "ipaddresswithoutprefix": "10.1.1.1",
    "ipv4addresswithoutprefix": "10.1.1.1", "ipv6address": "2001:db8::1",
    "ipv6addresswithoutprefix": "2001:db8::1", "ipv4addresswithsubnet": "10.1.1.0/24",
    "ipaddresswithsubnet": "10.1.1.0/24", "ipaddresswithprefix": "10.1.1.0/24",
    "ipv6addresswithprefix": "2001:db8::/64", "ipv6addresswithsubnet": "2001:db8::/64",
    "ipaddresslist": "10.1.1.1", "interface": "Ethernet1/1", "interfacerange": "Ethernet1/1-2",
    "macaddress": "0000.1111.2222", "integerrange": "100-110",
}
NAME_HINTS = [
    ({"password", "secret", "passphrase"}, "ExampleKey123"),
    ({"desc", "description", "remark", "comment"}, "Managed by NaC"),
    ({"vrf"}, "blue"),
    ({"loopback"}, "loopback0"),
    ({"interface", "intf", "ifname", "if"}, "Ethernet1/1"),
    ({"port"}, "443"),
    ({"rt", "target", "targets", "community", "communities"}, "65001:100"),
    ({"asn", "as"}, "65001"),
    ({"ipv6", "v6"}, "2001:db8::1"),
    ({"prefix", "subnet", "network"}, "10.1.0.0/16"),
    ({"ip", "addr", "address", "server", "host", "peer", "neighbor", "gateway", "nexthop"}, "10.1.1.1"),
    ({"vlan"}, "100"),
    ({"seq", "sequence"}, "10"),
    ({"user", "username"}, "admin"),
]
FALLBACKS = ["example", "EXAMPLE", "any", "10.1.1.1", "10.1.1.0/24", "2001:db8::1", "2001:db8::/64",
             "Ethernet1/1", "1"]


def name_like(name: str) -> str:
    base = re.sub(r"_(name|id)$", "", snake(name))
    return (base.replace("_", "-").upper() or "EXAMPLE") + "-1"


def candidates(node: dict[str, Any]) -> list[Any]:
    ptype = node.get("type", "").lower()
    name = node.get("name", "")
    tokens = set(snake(name).split("_"))
    out: list[Any] = []
    if node.get("valid"):
        if node.get("default") in node["valid"]:
            out.append(node["default"])
        out += [v for v in node["valid"] if v.lower() not in ("none", "")] + node["valid"]
        return out
    if ptype == "boolean":
        return [node["default"] == "true"] if node.get("default") in ("true", "false") else [True]
    if ptype in ("integer", "long"):
        if re.fullmatch(r"-?\d+", node.get("default") or ""):
            out.append(int(node["default"]))
        hints = {"seq": 10, "sequence": 10, "vlan": 100, "asn": 65001, "priority": 100, "port": 443, "mtu": 9216}
        out += [v for k, v in hints.items() if k in tokens]
        lo = int(float(node["min"])) if node.get("min") else None
        out += [max(lo, 1) if lo is not None else 1, lo, 10, 100]
        return [v for v in out if v is not None]
    if node.get("default"):
        out.append(node["default"])
    if ptype in TYPE_SAMPLES:
        out.append(TYPE_SAMPLES[ptype])
    out += [sample for keys, sample in NAME_HINTS if keys & tokens]
    out += [name_like(name)] + FALLBACKS
    return out


def sample(node: dict[str, Any], problems: list[str], where: str) -> Any:
    for value in candidates(node):
        if not violations(value, node):
            return value
    problems.append(f"{where}: no sample satisfies ND constraints")
    return candidates(node)[0]


def second(value: Any) -> Any:
    """A distinct second list item: bump the last number in the sample."""
    match = re.search(r"(\d+)(?!.*\d)", str(value))
    if not match:
        return f"{value}-2"
    return str(value)[: match.start()] + str(int(match.group(1)) + 1) + str(value)[match.end():]


def value_for(spec: Any, node: dict[str, Any], problems: list[str], where: str) -> Any:
    kind = None if isinstance(spec, str) else spec.get("type")
    if kind == "structure_array":
        return [entry(spec["fields"], spec.get("required") or [], node.get("fields") or [], problems, where)]
    if kind in ("csv", "list"):
        first = sample(dict(node, type=node.get("type", "").rstrip("[]")), problems, where)
        return [first, second(first)]
    return sample(node, problems, where)


def choose(specs: dict[str, tuple[str, Any]], nodes: list[dict[str, Any]], always: list[str],
           problems: list[str], where: str) -> dict[str, Any]:
    """Pick values: `always` + unconditional/conditional mandatory + two illustrative defaults."""
    by_ndfc = {n["name"]: n for n in nodes}
    node_of = lambda ndfc: by_ndfc.get(ndfc, {"name": ndfc, "type": "string"})  # noqa: E731
    chosen: dict[str, Any] = {}
    for ndfc in always:
        chosen[ndfc] = value_for(specs[ndfc][1], node_of(ndfc), problems, f"{where}.{specs[ndfc][0]}")
    for _ in range(6):
        values = effective(nodes, chosen)
        pending = [n for n in specs if n not in chosen and n in by_ndfc
                   and required_now(by_ndfc[n], values) and shown(by_ndfc[n], values)]
        for ndfc in pending:
            chosen[ndfc] = value_for(specs[ndfc][1], node_of(ndfc), problems, f"{where}.{specs[ndfc][0]}")
        if not pending:
            break
    values = effective(nodes, chosen)
    extras = []
    for ndfc, (_, spec) in specs.items():
        node = by_ndfc.get(ndfc)
        structured = isinstance(spec, dict) and spec.get("type") in ("structure_array", "csv", "list")
        if (ndfc in chosen or node is None or structured or not node.get("default") or node.get("internal")
                or node.get("type", "").lower() == "boolean" or not shown(node, values)):
            continue
        extras.append(ndfc)
    for ndfc in extras[:2]:
        chosen[ndfc] = value_for(specs[ndfc][1], node_of(ndfc), problems, f"{where}.{specs[ndfc][0]}")
    if not chosen:
        # Nothing mandatory and no defaults: show the first visible simple fields instead.
        values = effective(nodes, chosen)
        simple = [n for n, (_, spec) in specs.items() if n in by_ndfc and not by_ndfc[n].get("internal")
                  and not (isinstance(spec, dict) and spec.get("type") == "structure_array")
                  and by_ndfc[n].get("type", "").lower() != "boolean" and shown(by_ndfc[n], values)]
        for ndfc in simple[:3]:
            chosen[ndfc] = value_for(specs[ndfc][1], node_of(ndfc), problems, f"{where}.{specs[ndfc][0]}")
    return chosen


def entry(fields: dict[str, Any], required: list[str], nodes: list[dict[str, Any]],
          problems: list[str], where: str) -> dict[str, Any]:
    specs = {(s if isinstance(s, str) else s["ndfc"]): (name, s) for name, s in fields.items()}
    always = [ndfc for ndfc, (name, _) in specs.items() if name in required]
    chosen = choose(specs, nodes, always, problems, where)
    return {name: chosen[ndfc] for ndfc, (name, _) in specs.items() if ndfc in chosen}


def example(template: str, spec: dict[str, Any], tree: list[dict[str, Any]], problems: list[str]) -> str:
    keys = {jp["key"]: jp for jp in spec["json_params"]}
    user = [n for n in tree if not n["internal"]]
    specs: dict[str, tuple[str, Any]] = {}
    for node in user:
        jp = keys.get(node["name"])
        if jp is None:
            specs[node["name"]] = (node["name"], node["name"])
        elif jp.get("type") in ("csv", "list"):
            specs[node["name"]] = (node["name"], {"ndfc": node["name"], "type": jp["type"]})
        else:
            specs[node["name"]] = (node["name"], {"ndfc": node["name"], "type": "structure_array",
                                                  "fields": jp["fields"], "required": jp.get("required") or []})
    chosen = choose(specs, user, [k for k in specs if k in keys], problems, template)
    tvars = {name: chosen[name] for name in specs if name in chosen}
    doc = {"vxlan": {"policy": {"policies": [{
        "name": template.upper().replace("_", "-"), "template_name": template, "template_vars": tvars}]}}}

    class Dumper(yaml.SafeDumper):
        def increase_indent(self, flow: bool = False, indentless: bool = False):  # noqa: ARG002
            return super().increase_indent(flow, False)

    return yaml.dump(doc, Dumper=Dumper, sort_keys=False, default_flow_style=False, width=1000)


def blocks(text: str) -> tuple[list[str], dict[str, str]]:
    """Split templates.yml into its leading comment lines and per-template text blocks."""
    header: list[str] = []
    found: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        match = re.match(r"^([A-Za-z0-9_]+):\s*$", line)
        if match:
            current = match.group(1)
            found[current] = [line]
        elif current is None:
            header.append(line)
        else:
            found[current].append(line)
    return header, {k: "\n".join(v).rstrip() + "\n" for k, v in found.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--meta", type=Path, default=META)
    args = parser.parse_args()

    registry = yaml.safe_load(args.registry.read_text(encoding="utf-8")) or {}
    snap = Snapshot(args.snapshot)
    header, existing = blocks(args.meta.read_text(encoding="utf-8"))
    problems: list[str] = []
    added = []
    out_blocks = []
    for template, spec in registry.items():
        if template in existing:
            out_blocks.append(existing[template])
            continue
        description = " ".join((snap.details[template].get("description") or "").split())
        if not description:
            description = f"{template} template."
            problems.append(f"{template}: ND has no description; placeholder written")
        body = example(template, spec, snap.tree(template), problems)
        indented = "\n".join(("    " + line) if line else "" for line in body.rstrip("\n").split("\n"))
        out_blocks.append(f"{template}:\n  description: {json.dumps(description)}\n  example: |\n{indented}\n")
        added.append(template)
    orphans = [t for t in existing if t not in registry]
    out_blocks += [existing[t] for t in orphans]

    args.meta.write_text("\n".join(header).rstrip() + "\n\n" + "\n".join(out_blocks), encoding="utf-8")
    print(f"Added {len(added)} template entries to {args.meta}")
    for problem in problems:
        print(f"review: {problem}")
    if orphans:
        print(f"note: entries without a registry template kept: {orphans}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
