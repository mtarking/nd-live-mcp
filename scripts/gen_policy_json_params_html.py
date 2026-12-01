#!/usr/bin/env python3
"""Render the NaC VXLAN policy template reference pages.

Reads `resources/policy_json_params.yml` from an ansible-dc-vxlan checkout and a
template snapshot written by `snapshot_templates.py`, and writes three HTML
pages and an exclusion catalog with inline styles and scripts:

  * policy-json-params-collapsible.html - structured template_vars, sections closed
  * policy-json-params.html             - the same, every section expanded
  * policy-device-templates.html        - every parameter of every policy/device
                                          template in the snapshot, with the
                                          structured template_vars embedded; it
                                          links to no other file
  * excluded-templates.html             - excluded templates grouped by every
                                          matching rule; standalone

The JSON params pages link to each other and to the template reference.
Templates NaC VXLAN does not cover (nac_vxlan_scope.py) are left out, and the
catalog of those templates (catalog_excluded_templates.py) is rewritten next to
the snapshot on every run so it always matches the pages.

Encoding facts (snake_case names and NDFC nvPair mappings) come from the registry;
validation comes from the generated Yamale schema; ND types, descriptions, defaults and
constraints come from the snapshot. Per-template descriptions and examples come
from `policy_json_params_docs/templates.yml`; the page frame and prose from
`policy_json_params_docs/*.html`. Every example must pass the collection's
validation rule 550 and ND's own constraints (parameters exist, required and
condition-required values present, valid values, ranges, lengths, patterns).

Usage:
    cd nd-live-mcp
    .venv/bin/python scripts/gen_policy_json_params_html.py \
        --repo ../ansible-dc-vxlan --snapshot ../nd-native-templates-to-nac/4.3.1 \
        --out-dir ../nd-native-templates-to-nac/docs
"""

from __future__ import annotations

import argparse
import html
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
import yamale

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from catalog_excluded_templates import catalog_rows, render_catalog  # noqa: E402
from gen_policy_json_params_registry import build_schema  # noqa: E402
from nac_vxlan_scope import match, out_of_scope, rules, sections as exclusion_sections  # noqa: E402
from template_meta import Snapshot, effective, required_now, shown, violations  # noqa: E402

ASSETS = _SCRIPTS / "policy_json_params_docs"
REGISTRY_REL = "resources/policy_json_params.yml"
SCHEMA_REL = "resources/policy_json_params_schema.yml"
RULE_REL = "roles/validate/files/rules/common/550_policy_json_params.py"
COLLAPSIBLE = "policy-json-params-collapsible.html"
FULL = "policy-json-params.html"
REFERENCE = "policy-device-templates.html"
EXCLUDED = "excluded-templates.html"
# Enumerations longer than this collapse behind a "choices" disclosure.
INLINE_ENUM_MAX = 10
PATTERN_INLINE_MAX = 40

JSON_HEAD = (
    '<div class="tablewrap"><table class="attr"><thead><tr><th>Name</th><th>Type</th>'
    "<th>Constraint</th><th>Default</th><th>Mandatory</th><th>NDFC nvPair Field</th></tr></thead><tbody>"
)
REF_HEAD = (
    '<div class="tablewrap"><table class="attr"><thead><tr><th>Parameter</th><th>Type</th>'
    "<th>Constraint</th><th>Default</th><th>Mandatory</th></tr></thead><tbody>"
)
TABLE_TAIL = "</tbody></table></div>"
DASH = '<span class="dash">&mdash;</span>'


def esc(value: Any) -> str:
    return html.escape(str(value))


def soft(value: Any) -> str:
    """Escape, adding line-break opportunities at identifier and operator boundaries."""
    text, out = str(value), []
    for i, ch in enumerate(text):
        prev = text[i - 1] if i else ""
        if i and ((ch.isupper() and (prev.islower() or prev.isdigit())) or prev in "[_=|&(,/."):
            out.append("<wbr>")
        out.append(html.escape(ch))
    return "".join(out)


def ident(value: Any) -> str:
    """An identifier that only wraps when it is long."""
    return soft(value) if len(str(value)) > 24 else esc(value)


def norm(spec: Any) -> dict[str, Any]:
    """A registry field spec is either a plain NDFC name or a mapping."""
    return {"ndfc": spec} if isinstance(spec, str) else spec


def enum_text(value: Any) -> str:
    # Same normalisation rule 550 applies before comparing values.
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# -- shared cells --------------------------------------------------------------


def chips(values: list[Any]) -> str:
    inner = " ".join(f'<code class="enum">{esc(enum_text(v))}</code>' for v in values)
    inner = f'<div class="chips">{inner}</div>'
    if len(values) > INLINE_ENUM_MAX:
        return (f'<details class="enumbox"><summary>choices &middot; {len(values)} allowed values'
                f"</summary>{inner}</details>")
    return inner


def nd_limits(node: dict[str, Any]) -> str:
    """Range, length and pattern from ND metadata."""
    out = []
    if node.get("min") or node.get("max"):
        out.append(f'<span class="rng">range {esc(node.get("min") or "…")}&ndash;{esc(node.get("max") or "…")}</span>')
    if node.get("min_length") or node.get("max_length"):
        lo, hi = node.get("min_length"), node.get("max_length")
        text = f"{esc(lo)}&ndash;{esc(hi)} chars" if lo and hi else (f"&le; {esc(hi)} chars" if hi else f"&ge; {esc(lo)} chars")
        out.append(f'<span class="rng">length {text}</span>')
    regex = node.get("regex")
    if regex:
        if len(regex) <= PATTERN_INLINE_MAX:
            out.append(f'<span class="rng">pattern <code class="rx">{esc(regex)}</code></span>')
        else:
            out.append(f'<details class="enumbox"><summary>pattern</summary><code class="rx">{esc(regex)}</code></details>')
    return "".join(out)


def describe(node: dict[str, Any] | None) -> str:
    text = describe_text(node, with_show=False)
    out = f'<span class="fdesc">{text}</span>' if text else ""
    if node and node.get("show"):
        out += f'<span class="fdesc">Shown when <code>{soft(node["show"])}</code></span>'
    return out


def describe_text(node: dict[str, Any] | None, with_show: bool = True) -> str:
    if not node:
        return ""
    display, description = node.get("display", ""), node.get("description", "")
    parts = []
    if display:
        parts.append(f"<b>{esc(display)}</b>")
    if description and description != display:
        parts.append(esc(description))
    text = " &mdash; ".join(parts)
    if with_show and node.get("show"):
        text += (". " if text else "") + f"Shown when <code>{soft(node['show'])}</code>"
    return text


def key_note(node: dict[str, Any] | None) -> str:
    """One inline sentence about a template_vars key from ND (display name, need)."""
    text = describe_text(node)
    flag = (node or {}).get("mandatory", "")
    if flag.lower() == "true":
        text += (". " if text else "") + "Required by NDFC."
    elif flag and flag.lower() != "false":
        text += (". " if text else "") + f"Required by NDFC when <code>{esc(flag)}</code>."
    return f"ND: {text}" if text else ""


def mandatory_cell(node: dict[str, Any] | None, required: bool) -> str:
    flag = (node or {}).get("mandatory", "")
    if required or flag.lower() == "true":
        return '<span class="man yes">Yes</span>'
    if flag and flag.lower() != "false":
        return f'<span class="man cond">Conditional</span><span class="cexpr">when <code>{soft(flag)}</code></span>'
    return '<span class="man no">No</span>'


def default_cell(node: dict[str, Any] | None) -> str:
    value = (node or {}).get("default", "")
    return f"<code>{esc(value)}</code>" if value != "" else DASH


def nd_type(node: dict[str, Any] | None) -> str:
    return ident((node or {}).get("type") or "string")


# -- policy JSON params page -----------------------------------------------------


def type_cell(spec: dict[str, Any], node: dict[str, Any] | None) -> str:
    kind = spec.get("type")
    if kind == "structure_array":
        return f"List[{soft(spec['ndfc'])}]"
    if kind in ("list", "csv"):
        return "List"
    return nd_type(node)


def constraint_cell(spec: dict[str, Any], node: dict[str, Any] | None) -> str:
    kind = spec.get("type")
    if kind == "structure_array":
        return '<span class="tag tag-nested">nested structureArray</span>'
    parts = []
    if kind == "csv":
        parts.append('<span class="tag tag-csv">comma-separated</span>')
    elif kind == "list":
        parts.append('<span class="tag tag-list">JSON array</span>')
    if kind in ("list", "csv") and node:
        parts.append(f'<span class="rng">items: {esc(node.get("type", "").rstrip("[]") or "string")}</span>')
    if node and node.get("valid"):
        parts.append(chips(node["valid"]))
    if node:
        parts.append(nd_limits(node))
    return "".join(parts) or DASH


def table(fields: dict[str, Any], required: list[str], nodes: list[dict[str, Any]]) -> str:
    by_ndfc = {n["name"]: n for n in nodes}
    rows = []
    for name, raw in fields.items():
        spec = norm(raw)
        node = by_ndfc.get(spec["ndfc"])
        rows.append(
            f'<tr><td class="c-name"><code>{ident(name)}</code>{describe(node)}</td>'
            f'<td class="c-type">{type_cell(spec, node)}</td>'
            f'<td class="c-con">{constraint_cell(spec, node)}</td>'
            f'<td class="c-def">{default_cell(node)}</td>'
            f'<td class="c-man">{mandatory_cell(node, name in required)}</td>'
            f'<td class="c-ndfc"><code>{ident(spec["ndfc"])}</code></td></tr>'
        )
    return JSON_HEAD + "".join(rows) + TABLE_TAIL


def nested_blocks(fields: dict[str, Any], nodes: list[dict[str, Any]], parent: str) -> list[str]:
    """Tables for nested structureArrays, after their parent's table (recursive)."""
    by_ndfc = {n["name"]: n for n in nodes}
    out: list[str] = []
    for name, raw in fields.items():
        spec = norm(raw)
        if spec.get("type") != "structure_array":
            continue
        ndfc = spec["ndfc"]
        children = (by_ndfc.get(ndfc) or {}).get("fields") or []
        wrapper = spec.get("wrapper_key", ndfc)
        if wrapper == ndfc:
            note = f"Each entry is encoded under <code>{esc(ndfc)}</code> inside its parent entry."
        else:
            note = (
                f'Each entry is encoded as <code>{{"{esc(wrapper)}": [ ... ]}}</code> under '
                f"<code>{esc(ndfc)}</code> inside its parent entry."
            )
        out.append(f'<h4>{esc(name)} <span class="subtag">nested in {esc(parent)}</span></h4>')
        out.append(f'<p class="keynote">{note}</p>')
        out.append(table(spec.get("fields") or {}, spec.get("required") or [], children))
        out += nested_blocks(spec.get("fields") or {}, children, name)
    return out


def key_blocks(template: str, param: dict[str, Any], node: dict[str, Any] | None) -> list[str]:
    key = param["key"]
    anchor = f"{template}--{key}"
    blocks = [f'<h3 id="{esc(anchor)}">{esc(key)}<a class="hlink" href="#{esc(anchor)}" '
              f'aria-label="Link to {esc(key)}">#</a></h3>']
    required = " <strong>Required.</strong>" if str((node or {}).get("mandatory", "")).lower() == "true" else ""
    if param.get("type") in ("csv", "list"):
        how = ("joined into the comma-separated string NDFC expects" if param["type"] == "csv"
               else "encoded as a JSON array")
        blocks.append(
            f'<p class="keynote">List of values under <code>template_vars.{esc(key)}</code>, {how} '
            f"and sent in the <code>{esc(key)}</code> nvPair.{required}</p>")
        blocks.append(table({key: {"ndfc": key, "type": param["type"]}}, [key] if required else [],
                            [node] if node else []))
        return blocks
    wrapper = param.get("wrapper_key", key)
    blocks.append(
        f'<p class="keynote">List of entries under <code>template_vars.{esc(key)}</code>. Encoded to '
        f'<code>{{"{esc(wrapper)}": [ ... ]}}</code> and sent as a JSON string in the '
        f"<code>{esc(key)}</code> nvPair.{required}</p>")
    about = key_note(node)
    if about:
        blocks.append(f'<p class="keynote">{about}</p>')
    children = (node or {}).get("fields") or []
    blocks.append(table(param["fields"], param.get("required") or [], children))
    blocks += nested_blocks(param["fields"], children, key)
    return blocks


def structured_blocks(template: str, entry: dict[str, Any], meta: dict[str, Any],
                      tree: list[dict[str, Any]]) -> list[str]:
    """Key tables and example of a registry template, as shown on every page."""
    nodes = {n["name"]: n for n in tree}
    blocks: list[str] = []
    for param in entry["json_params"]:
        blocks += key_blocks(template, param, nodes.get(param["key"]))
    return blocks + [
        '<h3 class="exh">Example</h3>',
        '<figure class="code"><figcaption>host_vars/&lt;fabric&gt;/vxlan.yaml</figcaption>'
        f"<pre><code>{esc(meta['example'].rstrip(chr(10)))}</code></pre></figure>",
    ]


def json_section(template: str, entry: dict[str, Any], meta: dict[str, Any],
                 tree: list[dict[str, Any]], collapsible: bool) -> str:
    params = entry["json_params"]
    n_fields = sum(len(p.get("fields") or {}) for p in params)
    count = plural(len(params), "key") + (f" &middot; {plural(n_fields, 'field')}" if n_fields else "")
    desc = esc(meta["description"])
    keys = ", ".join(f"<code>{esc(p['key'])}</code>" for p in params)
    body = [
        f'<p class="lede">{desc}</p>',
        f'<div class="meta"><div><span class="metalabel">template_name</span><code>{esc(template)}'
        f'</code></div><div><span class="metalabel">Encoded keys</span>{keys}</div>'
        f'<div><span class="metalabel">All parameters</span><a href="{REFERENCE}#{esc(template)}">'
        f"template reference</a></div></div>",
    ]
    body += structured_blocks(template, entry, meta, tree)
    inner = "\n".join(body)
    name = esc(template)
    if collapsible:
        return (f'<details class="tmpl" id="{name}"><summary><span class="sname">{name}</span>'
                f'<span class="scount">{count}</span><span class="sdesc">{desc}</span></summary>'
                f'<div class="dbody">{inner}</div></details>')
    return (f'<section class="tmpl" id="{name}"><h2><code>{name}</code> <span class="subtag">{count}</span>'
            f'<a class="hlink" href="#{name}" aria-label="Link to {name}">#</a></h2>\n{inner}</section>')


# -- policy device template reference -------------------------------------------------


def reference_row(template: str, node: dict[str, Any], encoded: dict[str, Any]) -> str:
    param = encoded.get(node["name"])
    target = f'#{esc(template)}--{esc(node["name"])}'
    if param is not None and param.get("type") in ("csv", "list"):
        type_html = f'<a href="{target}">List</a>'
        constraint = '<span class="tag tag-csv">comma-separated</span>' + (chips(node["valid"]) if node.get("valid") else "")
    elif param is not None:
        type_html = f'<a href="{target}">List[{soft(node["name"])}]</a>'
        constraint = '<span class="tag tag-struct">struct list</span>'
    else:
        type_html = nd_type(node)
        constraint = (chips(node["valid"]) if node.get("valid") else "") + nd_limits(node) or DASH
    return (f'<tr><td class="c-name"><code>{ident(node["name"])}</code>{describe(node)}</td>'
            f'<td class="c-type">{type_html}</td><td class="c-con">{constraint}</td>'
            f'<td class="c-def">{default_cell(node)}</td><td class="c-man">{mandatory_cell(node, False)}</td></tr>')


def reference_section(template: str, detail: dict[str, Any], tree: list[dict[str, Any]],
                      entry: dict[str, Any] | None, meta: dict[str, Any] | None) -> str:
    encoded = {p["key"]: p for p in (entry or {}).get("json_params", [])}
    user = [n for n in tree if not n["internal"]]
    internal = [n["name"] for n in tree if n["internal"]]
    nd_desc = " ".join((detail.get("description") or "").split())
    desc = esc(nd_desc or "No description in ND.")
    name = esc(template)
    count = plural(len(user), "parameter") + (" &middot; structured" if encoded else "")
    items = [f'<div><span class="metalabel">template_name</span><code>{name}</code></div>',
             f'<div><span class="metalabel">Content type</span>{esc(detail.get("contentType") or "-")}</div>']
    if detail.get("supportedPlatforms"):
        items.append(f'<div><span class="metalabel">Platforms</span>{esc(", ".join(detail["supportedPlatforms"]))}</div>')
    if encoded:
        keys = ", ".join(f'<a href="#{name}--{esc(k)}"><code>{esc(k)}</code></a>' for k in encoded)
        items.append(f'<div><span class="metalabel">Structured</span>{keys}</div>')
    body = [f'<p class="lede">{desc}</p>', f'<div class="meta">{"".join(items)}</div>']
    if user:
        body.append(REF_HEAD + "".join(reference_row(template, n, encoded) for n in user) + TABLE_TAIL)
    elif internal:
        body.append('<p class="keynote">This template has no user-settable parameters.</p>')
    else:
        body.append('<p class="keynote">This template has no parameters; omit <code>template_vars</code>.</p>')
    if internal:
        body.append(f'<p class="keynote">Internal (set by the controller): '
                    f'{", ".join(f"<code>{esc(n)}</code>" for n in internal)}</p>')
    if entry and meta:
        anchor = f"{name}--structured"
        body.append(f'<h3 class="exh sth" id="{anchor}">Structured template_vars<a class="hlink" href="#{anchor}" '
                    f'aria-label="Link to the structured template_vars of {name}">#</a></h3>')
        intro = ('Author these parameters as YAML lists; NaC validates and encodes them as described in '
                 '<a href="#structured">Structured parameters</a>.')
        curated = " ".join(meta["description"].split())
        if curated != nd_desc:
            intro += f" {esc(curated)}"
        body.append(f'<p class="keynote">{intro}</p>')
        body += structured_blocks(template, entry, meta, tree)
    return (f'<details class="tmpl" id="{name}"><summary><span class="sname">{name}</span>'
            f'<span class="scount">{count}</span><span class="sdesc">{desc}</span></summary>'
            f'<div class="dbody">{"".join(body)}</div></details>')


# -- page assembly -----------------------------------------------------------------


def page(shell: str, values: dict[str, str]) -> str:
    values = {"@@NAV_KIND@@": "Templates", "@@SEARCH_LABEL@@": "Filter templates", **values}
    out = shell
    for marker, value in values.items():
        out = out.replace(marker, value)
    leftover = sorted({m for m in values if m in out} | set(__import__("re").findall(r"@@[A-Z_]+@@", out)))
    if leftover:
        raise SystemExit(f"Unresolved placeholders: {leftover}")
    return out


def nav(names: list[str]) -> str:
    return "".join(f'<li><a href="#{esc(t)}"><code>{esc(t)}</code></a></li>' for t in names)


PAGENAV_JSON = ('<li><a href="#overview">Overview</a></li><li><a href="#how-it-works">How it works</a></li>'
                '<li><a href="#field-types">Reading the tables</a></li><li><a href="#templates">Templates</a></li>')
PAGENAV_REF = ('<li><a href="#overview">Overview</a></li><li><a href="#reading">Reading the tables</a></li>'
               '<li><a href="#structured">Structured parameters</a></li><li><a href="#templates">Templates</a></li>')


def render_json(shell: str, main: str, registry: dict[str, Any], meta: dict[str, Any], snap: Snapshot,
                source: dict[str, str], collapsible: bool) -> str:
    n_keys = sum(len(e["json_params"]) for e in registry.values())
    n_fields = sum(len(p.get("fields") or {}) for e in registry.values() for p in e["json_params"])
    sections = [json_section(t, e, meta[t], snap.tree(t), collapsible) for t, e in registry.items()]
    if collapsible:
        actions = ('<button class="hbtn" id="expandall">Expand all</button>\n'
                   f'  <a class="hbtn" href="{FULL}">Full view</a>\n  <a class="hbtn" href="{REFERENCE}">All templates</a>')
        note = "\n    <em>Collapsible reference &mdash; sections start closed.</em>"
    else:
        actions = (f'<a class="hbtn" href="{COLLAPSIBLE}">Collapsible view</a>\n'
                   f'  <a class="hbtn" href="{REFERENCE}">All templates</a>')
        note = "\n    <em>Full reference &mdash; every section expanded.</em>"
    body = page(main, {
        "@@N_TEMPLATES@@": str(len(registry)), "@@N_KEYS@@": str(n_keys), "@@N_FIELDS@@": str(n_fields),
        "@@VIEW_NOTE@@": note, "@@SOURCE_URL@@": esc(source["url"]), "@@REPO@@": esc(source["repo"]),
        "@@SOURCE_LABEL@@": esc(source["label"]), "@@FOOTER_SOURCE@@": source["footer"],
        "@@ND_VERSION@@": esc(snap.source["nd_version"]), "@@CAPTURED@@": esc(snap.source["captured"]),
        "@@REFERENCE@@": REFERENCE, "@@SECTIONS@@": ("" if collapsible else "\n").join(sections),
    })
    return page(shell, {
        "@@TITLE@@": "Policy JSON Params",
        "@@META_DESC@@": ("Reference for the structured template_vars accepted by NDFC native templates "
                          "in the Network as Code VXLAN policy data model."),
        "@@BRAND@@": "JSON Params", "@@HEADER_ACTIONS@@": actions, "@@PAGENAV@@": PAGENAV_JSON,
        "@@N_TEMPLATES@@": str(len(registry)), "@@TMPLNAV@@": nav(list(registry)), "@@MAIN@@": body,
    })


def in_scope(snap: Snapshot) -> list[str]:
    return sorted((t for t, d in snap.details.items()
                   if not out_of_scope(t, d.get("supportedPlatforms"), snap.tree(t))), key=str.lower)


def scope_items(snap: Snapshot) -> str:
    """One list item per scope rule with the number of templates it leaves out (first match)."""
    counts = [0] * len(rules())
    for name, detail in snap.details.items():
        hit = match(name, detail.get("supportedPlatforms"), snap.tree(name))
        if hit:
            counts[hit[0]] += 1
    phrases = rules(lambda s: f"<code>{esc(s)}</code>")
    return "".join(f"<li>{plural(n, 'template')} {phrase}</li>" for n, phrase in zip(counts, phrases))


def render_reference(shell: str, main: str, registry: dict[str, Any], meta: dict[str, Any], snap: Snapshot,
                     source: dict[str, str]) -> str:
    names = in_scope(snap)
    n_params = sum(1 for t in names for n in snap.tree(t) if not n["internal"])
    sections = [reference_section(t, snap.details[t], snap.tree(t), registry.get(t), meta.get(t)) for t in names]
    body = page(main, {
        "@@N_TEMPLATES@@": str(len(names)), "@@N_PARAMS@@": f"{n_params:,}",
        "@@N_STRUCTURED@@": str(len(registry)), "@@N_EXCLUDED@@": str(len(snap.details) - len(names)),
        "@@N_TOTAL@@": str(len(snap.details)), "@@SCOPE_ITEMS@@": scope_items(snap),
        "@@ND_VERSION@@": esc(snap.source["nd_version"]), "@@CAPTURED@@": esc(snap.source["captured"]),
        "@@ND_HOST@@": esc(snap.source["host"]), "@@REPO@@": esc(source["repo"]),
        "@@SOURCE_LABEL@@": esc(source["label"]), "@@FOOTER_SOURCE@@": source["footer"],
        "@@SECTIONS@@": "".join(sections),
    })
    return page(shell, {
        "@@TITLE@@": "Policy Device Templates",
        "@@META_DESC@@": ("Parameters, including structured template_vars, of the policy/device templates "
                          "served by Nexus Dashboard, for the Network as Code VXLAN policy data model."),
        "@@BRAND@@": "Templates", "@@HEADER_ACTIONS@@": '<button class="hbtn" id="expandall">Expand all</button>',
        "@@PAGENAV@@": PAGENAV_REF, "@@N_TEMPLATES@@": str(len(names)), "@@TMPLNAV@@": nav(names), "@@MAIN@@": body,
    })


def render_excluded(shell: str, snap: Snapshot) -> str:
    rows = catalog_rows(snap)
    rules = exclusion_sections(lambda value: f"<code>{esc(value)}</code>")
    anchors = {reason: f"rule-{index}" for index, (_, reason, _, _) in enumerate(rules)}
    summary_rows, sections, navigation = [], [], []
    for _, reason, phrase, label in rules:
        anchor = anchors[reason]
        members = [name for name, row in rows.items() if reason in row["reasons"]]
        only = sum(rows[name]["reasons"] == {reason} for name in members)
        navigation.append(f'<li><a href="#{anchor}">{label}</a></li>')
        summary_rows.append(
            f'<tr><td><a href="#{anchor}">Templates {phrase}</a></td>'
            f"<td>{len(members)}</td><td>{only}</td></tr>"
        )
        entries = []
        for name in members:
            row = rows[name]
            others = [
                f'<a href="#{anchors[other]}">{short}</a>'
                for _, other, _, short in rules if other in row["reasons"] and other != reason
            ]
            entries.append(
                f'<tr data-template="{esc(name)}"><td class="c-name"><code>{ident(name)}</code></td>'
                f'<td>{esc(row["platforms"])}</td><td>{row["params"]}</td>'
                f'<td>{"yes" if row["json"] else "no"}</td><td>{"no" if others else "yes"}</td>'
                f'<td>{"; ".join(others) or DASH}</td><td>{esc(row["desc"])}</td></tr>'
            )
        table = (
            '<div class="tablewrap"><table class="attr catalog"><thead><tr>'
            "<th>Template</th><th>Platforms</th><th>User-settable parameters</th><th>JSON params</th>"
            "<th>Only this rule</th><th>Also excluded by</th><th>ND description</th>"
            "</tr></thead><tbody>" + "".join(entries) + TABLE_TAIL
        ) if entries else "<p>None.</p>"
        sections.append(
            f'<details class="tmpl" id="{anchor}"><summary><span class="sname">{label}</span>'
            f'<span class="scount">{plural(len(members), "template")}</span></summary>'
            f'<div class="dbody"><p class="keynote">Templates {phrase}; {only} excluded by this rule alone.</p>'
            f"{table}</div></details>"
        )
    source = snap.source
    main = (
        '<p class="crumbs">Data Models<span>&rsaquo;</span>VXLAN<span>&rsaquo;</span>Policy'
        '<span>&rsaquo;</span>Exclusions</p><h1>Excluded Policy Device Templates</h1>'
        f'<p class="tagline">{len(rows)} of {len(snap.details)} captured policy/device templates are excluded '
        f"from the NaC VXLAN registry, schema and template reference. The reference documents the other "
        f"{len(snap.details) - len(rows)} templates.</p>"
        f'<div class="srcline"><strong>Source:</strong> Nexus Dashboard {esc(source["nd_version"])} '
        f'(<code>{esc(source["host"])}</code>), captured {esc(source["captured"])}. '
        "Rules: <code>nd-live-mcp/scripts/nac_vxlan_scope.py</code>.</div>"
        '<h2 id="reading">Reading the catalog</h2>'
        "<p>Each rule lists every template it matches. Templates matching several rules appear in several "
        "sections, but the excluded total counts each template only once. Rule counts are not additive. "
        "<strong>Only this rule</strong> identifies templates that would return if that rule were removed. "
        "The main reference instead counts each excluded template under its first matching rule.</p>"
        "<p><strong>JSON params</strong> marks templates with a <code>structureArray</code> or "
        "<code>string[]</code>/<code>ipAddress[]</code> parameter. Descriptions match the Markdown catalog, "
        "including truncation of long ND descriptions.</p>"
        '<h2 id="summary">Rule summary</h2><div class="tablewrap"><table class="attr"><thead><tr>'
        "<th>Rule</th><th>Templates</th><th>Only this rule</th></tr></thead><tbody>"
        + "".join(summary_rows) + TABLE_TAIL
        + '<h2 id="rules">Exclusion rules</h2>' + "".join(sections)
        + "<footer>Generated from the captured ND template library and the shared exclusion rules. "
        "All content, styles and scripts are embedded; no other file is required.</footer>"
    )
    return page(shell, {
        "@@TITLE@@": "Excluded Policy Device Templates",
        "@@META_DESC@@": "NaC VXLAN policy/device template exclusions by rule, from the captured ND library.",
        "@@BRAND@@": "Exclusions",
        "@@HEADER_ACTIONS@@": '<button class="hbtn" id="expandall">Expand all</button>',
        "@@PAGENAV@@": (
            '<li><a href="#reading">Reading the catalog</a></li>'
            '<li><a href="#summary">Rule summary</a></li><li><a href="#rules">Exclusion rules</a></li>'
        ),
        "@@N_TEMPLATES@@": str(len(rules)), "@@NAV_KIND@@": "Rules", "@@SEARCH_LABEL@@": "Filter rules",
        "@@TMPLNAV@@": "".join(navigation), "@@MAIN@@": main,
    })


# -- validation ----------------------------------------------------------------------


def rule_550_problems(rule_path: Path, registry: dict[str, Any], meta: dict[str, Any],
                      schema_path: Path) -> list[str]:
    """Run every example through the actual Yamale-backed collection rule."""
    spec = importlib.util.spec_from_file_location("rule_550_policy_json_params", rule_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # Don't leave a __pycache__ in the collection checkout being documented.
    sys.dont_write_bytecode, saved = True, sys.dont_write_bytecode
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    module._REGISTRY_CACHE = registry
    module._SCHEMA_CACHE = yamale.make_schema(str(schema_path), validators=module._schema_validators())

    problems: list[str] = []
    for template in registry:
        data = yaml.safe_load(meta[template]["example"]) or {}
        policies = (((data.get("vxlan") or {}).get("policy") or {}).get("policies")) or []
        if not policies:
            problems.append(f"{template}: example has no vxlan.policy.policies entries")
            continue
        for pol in policies:
            if pol.get("template_name") != template:
                problems.append(f"{template}: example uses template_name {pol.get('template_name')!r}")
            if not any(p["key"] in (pol.get("template_vars") or {}) for p in registry[template]["json_params"]):
                problems.append(f"{template}: example sets no encoded key")
        problems += [f"{template}: {msg}" for msg in module.Rule.match(data)]
    return problems


def _list_items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def entry_problems(path: str, fields: dict[str, Any], nodes: list[dict[str, Any]], entries: Any) -> list[str]:
    by_ndfc = {n["name"]: n for n in nodes}
    to_ndfc = {name: norm(spec)["ndfc"] for name, spec in fields.items()}
    out: list[str] = []
    for idx, item in enumerate(_list_items(entries)):
        if not isinstance(item, dict):
            continue
        chosen = {to_ndfc[k]: v for k, v in item.items() if k in to_ndfc}
        values = effective(nodes, chosen)
        for name, value in item.items():
            if name not in fields or to_ndfc[name] not in by_ndfc:
                continue
            spec, node = norm(fields[name]), by_ndfc[to_ndfc[name]]
            where = f"{path}[{idx}].{name}"
            if spec.get("type") == "structure_array":
                out += entry_problems(where, spec["fields"], node.get("fields") or [], value)
            elif spec.get("type") in ("csv", "list"):
                base = dict(node, type=node.get("type", "").rstrip("[]"))
                out += [f"{where}: {v}" for item_value in _list_items(value) for v in violations(item_value, base)]
            else:
                out += [f"{where}: {v}" for v in violations(value, node)]
        for ndfc, node in by_ndfc.items():
            conditional = node.get("mandatory", "").lower() not in ("", "true", "false")
            if (ndfc not in chosen and conditional and not node["internal"]
                    and required_now(node, values) and shown(node, values)):
                name = next((k for k, v in to_ndfc.items() if v == ndfc), ndfc)
                out.append(f"{path}[{idx}]: missing {name} (required when {node['mandatory']})")
    return out


def nd_problems(registry: dict[str, Any], meta: dict[str, Any], snap: Snapshot) -> list[str]:
    """Check every example against the ND parameter definitions of its template."""
    problems: list[str] = []
    for template, entry in registry.items():
        tree = snap.tree(template)
        nodes = {n["name"]: n for n in tree}
        keys = {p["key"]: p for p in entry["json_params"]}
        data = yaml.safe_load(meta[template]["example"]) or {}
        for pol in ((data.get("vxlan") or {}).get("policy") or {}).get("policies") or []:
            tvars = pol.get("template_vars") or {}
            values = effective(tree, tvars)
            for var, value in tvars.items():
                node = nodes.get(var)
                where = f"{template}.{var}"
                if node is None:
                    problems.append(f"{where}: not a parameter of the template")
                elif node["internal"]:
                    problems.append(f"{where}: internal parameter set by the controller")
                elif var in keys and keys[var].get("type") in ("csv", "list"):
                    base = dict(node, type=node["type"].rstrip("[]"))
                    problems += [f"{where}: {v}" for item in _list_items(value) for v in violations(item, base)]
                elif var in keys:
                    problems += entry_problems(where, keys[var]["fields"], node.get("fields") or [], value)
                else:
                    problems += [f"{where}: {v}" for v in violations(value, node)]
            for node in tree:
                if (node["name"] not in tvars and not node["internal"]
                        and required_now(node, values) and shown(node, values)):
                    problems.append(f"{template}: missing mandatory parameter {node['name']}"
                                    + ("" if node["mandatory"].lower() == "true" else f" (when {node['mandatory']})"))
    return problems


def registry_source(repo: Path, github_repo: str, commit: str | None, allow_uncommitted: bool) -> dict[str, str]:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    def committed(sha: str) -> dict[str, str]:
        return {"repo": github_repo, "url": f"https://github.com/{github_repo}/blob/{sha}/{REGISTRY_REL}",
                "label": sha[:7], "footer": f"at commit <code>{esc(sha)}</code>"}

    if commit:
        return committed(commit)
    if not git("status", "--porcelain", "--", REGISTRY_REL, SCHEMA_REL):
        return committed(git("log", "-1", "--format=%H", "--", REGISTRY_REL, SCHEMA_REL))
    if not allow_uncommitted:
        raise SystemExit(f"{REGISTRY_REL} has uncommitted changes; commit them, pass --commit, "
                         "or pass --allow-uncommitted for a preview.")
    head, branch = git("rev-parse", "HEAD"), git("rev-parse", "--abbrev-ref", "HEAD")
    return {"repo": github_repo, "url": f"https://github.com/{github_repo}/blob/{branch}/{REGISTRY_REL}",
            "label": f"{branch} @ {head[:7]} + local changes",
            "footer": f"(working copy of <code>{esc(branch)}</code> at <code>{esc(head)}</code> with "
                      "uncommitted changes)"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, required=True, help="ansible-dc-vxlan checkout.")
    parser.add_argument("--snapshot", type=Path, required=True, help="Folder written by snapshot_templates.py.")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--registry", type=Path, help=f"Defaults to <repo>/{REGISTRY_REL}.")
    parser.add_argument("--schema", type=Path, help=f"Defaults to <repo>/{SCHEMA_REL}.")
    parser.add_argument("--commit", help="Commit the registry is documented at (default: last commit touching it).")
    parser.add_argument("--allow-uncommitted", action="store_true",
                        help="Document an uncommitted registry (preview; links to the current branch).")
    parser.add_argument("--github-repo", default="netascode/ansible-dc-vxlan")
    parser.add_argument("--meta", type=Path, default=ASSETS / "templates.yml")
    parser.add_argument("--allow-invalid-examples", action="store_true",
                        help="Report example problems instead of failing.")
    parser.add_argument("--catalog", type=Path,
                        help="Excluded-templates catalog to rewrite (default: <snapshot>/excluded_templates.md).")
    args = parser.parse_args(argv)

    registry = yaml.safe_load((args.registry or args.repo / REGISTRY_REL).read_text(encoding="utf-8")) or {}
    meta = yaml.safe_load(args.meta.read_text(encoding="utf-8")) or {}
    snap = Snapshot(args.snapshot)
    missing = [t for t in registry if t not in meta]
    if missing:
        raise SystemExit(f"No description/example in {args.meta} for: {', '.join(missing)}")
    absent = [t for t in registry if t not in snap.details]
    if absent:
        raise SystemExit(f"Registry templates missing from the snapshot: {', '.join(absent)}")
    stray = [t for t in registry if out_of_scope(t, snap.details[t].get("supportedPlatforms"), snap.tree(t))]
    if stray:
        raise SystemExit(f"Registry lists templates NaC VXLAN does not cover: {', '.join(stray)}; "
                         "regenerate it with gen_policy_json_params_registry.py.")

    schema_path = args.schema or args.repo / SCHEMA_REL
    actual_schema = list(yaml.safe_load_all(schema_path.read_text(encoding="utf-8")))
    if actual_schema != list(build_schema(registry, snap)):
        raise SystemExit("The Yamale schema does not match the registry/snapshot; regenerate both before documenting.")
    problems = rule_550_problems(args.repo / RULE_REL, registry, meta, schema_path) + nd_problems(registry, meta, snap)
    for problem in problems:
        print(f"example: {problem}", file=sys.stderr)
    if problems and not args.allow_invalid_examples:
        raise SystemExit(f"{len(problems)} example problem(s); fix {args.meta.name} first.")

    source = registry_source(args.repo, args.github_repo, args.commit, args.allow_uncommitted)
    shell = (ASSETS / "page.html").read_text(encoding="utf-8")
    json_main = (ASSETS / "json_params_main.html").read_text(encoding="utf-8")
    ref_main = (ASSETS / "reference_main.html").read_text(encoding="utf-8")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        COLLAPSIBLE: render_json(shell, json_main, registry, meta, snap, source, True),
        FULL: render_json(shell, json_main, registry, meta, snap, source, False),
        REFERENCE: render_reference(shell, ref_main, registry, meta, snap, source),
        EXCLUDED: render_excluded(shell, snap),
    }
    for filename, text in outputs.items():
        (args.out_dir / filename).write_text(text, encoding="utf-8")
        print(f"Wrote {args.out_dir / filename} ({len(text) // 1024} KiB)")
    catalog = args.catalog or args.snapshot / "excluded_templates.md"
    catalog_text, excluded = render_catalog(snap)
    catalog.write_text(catalog_text, encoding="utf-8")
    print(f"Wrote {catalog} ({excluded} excluded templates)")
    n_keys = sum(len(e["json_params"]) for e in registry.values())
    print(f"{len(registry)} structured templates, {n_keys} keys; {len(in_scope(snap))} of {len(snap.details)} "
          f"templates in the reference; registry {source['label']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
