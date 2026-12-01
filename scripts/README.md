# nd-native-templates-to-nac

Tooling and artifacts for turning **Nexus Dashboard (ND) native config templates**
into an explicit **Network as Code (NaC-ND)** data model.

Many ND config templates accept **JSON-encoded** parameters — values that are
really a struct or an array of structs, but are passed to the API as a single
encoded string (e.g. the `ACES` parameter of the `ip_acl` template). Those opaque
blobs are hard to author and review by hand. This repo:

1. **detects** which templates have such composite parameters,
2. **models** them as an explicit, structured Yamale schema aligned to
   `nac-nd/schemas/schema.yaml`, and
3. documents the methodology and design decisions.

The data is sourced **read-only** from a live ND (`GET /api/v1/manage/configTemplates`),
ND v4.2.1.

---

## What's here

| File | What it is |
| --- | --- |
| `json_encoded_params_report.md` / `.json` | Full scan: **all** templates that expose a composite (JSON-encoded) parameter. |
| `json_encoded_params_policy_device.md` / `.json` | The subset in scope: **39** templates with `templateType=POLICY`, `templateSubType=DEVICE`. |
| `policy_device_nested.json` | Intermediate dump of the nested field structure for the 39 templates. |
| `policy_device_templates.proposal.yaml` | **The deliverable** — the NaC-ND (Yamale) data-model proposal: 39 template maps + struct include definitions. |
| `policy_device_templates.proposal.md` | Design & implementation notes for the proposal (why each modeling choice was made). |

### Toolchain (scripts)

| Script | Role |
| --- | --- |
| `snapshot_templates.py` | Live, read-only: saves every template of a type/subtype (default policy/device) — API detail JSON plus raw `.template` content — so the generators below run offline. |
| `find_json_encoded_params.py` | Enumerates the template library and flags composite parameters. Produces the report `.md`/`.json`. |
| `select_policy_device.py` | Offline: selects the `POLICY`/`DEVICE` subset of a scan report (input for the generator). |
| `gen_policy_device_model.py` | Earlier, unfiltered discovery proposal from live ND (API metadata + DSL fallback). Not the NaC VXLAN runtime schema producer; use `gen_policy_json_params_registry.py` for the 4.3.1 schema. |
| `nd_template_dsl.py` | Minimal parser for the ND template `content` DSL. Recovers nested struct fields the API metadata does not expand, with their annotations and properties. |
| `template_meta.py` | Library: merges API metadata and DSL into documented parameter trees; evaluates ND `IsMandatory`/`IsShow` conditions; checks values against ND constraints. |
| `nac_vxlan_scope.py` | Library: which policy/device templates NaC VXLAN covers. Templates supported only on `ios-xe`/`ios-xr`, listing `n7k`/`vdc`, matching a name rule (prefixes `ios_xe`, `ios_xr_`, `ipfm_`, `nexus_cloud`, `nfm_`, `sonic_`, `temp_`; suffix `_internal`; containing `_ipfm_`; `import_type`, `interface_top`), or without a user-settable parameter unless they list `all` or `n9k`, are left out of the registry, the HTML reference and drift-report candidates. |
| `gen_offline_template_model.py` | Offline counterpart: models local `.template` files (no ND). |
| `gen_policy_json_params_registry.py` | Offline: generates the encoding-only registry, `policy_json_params_schema.yml`, and an identical snapshot schema copy, preserving canonical field names. Native Yamale handles types, choices, requiredness, ranges, lengths and patterns; `desc`/`nd_type` metadata supports the rule 550 adapter. |
| `diff_policy_json_params.py` | Offline: Markdown change report against an older registry, reading new validation metadata from the sibling Yamale schema so moved metadata is not reported as removed support. |
| `catalog_excluded_templates.py` | Offline: Markdown catalog and shared exclusion-row data, one section per individual rule with overlapping matches. The HTML generator consumes the same data and rewrites both catalogs on every run. |
| `compare_policy_json_params.py` | Diffs encoding mappings and the complete generated schema against live ND types, choices, mandatory flags, ranges, lengths and patterns, including nested fields. `--snapshot` is offline; drift/uncovered candidates return nonzero. |
| `scaffold_policy_json_params_docs.py` | Offline: adds a starter description and a constraint-valid example to `policy_json_params_docs/templates.yml` for each new registry template. |
| `gen_policy_json_params_html.py` | Renders JSON params (collapsible + full view), the standalone policy/device reference, and the standalone `excluded-templates.html` catalog using shared styles. Validates all examples and rewrites the Markdown exclusions (`--catalog`) from the same rules. |

Per-release outputs and the exact commands live in `nd-native-templates-to-nac/<release>/README.md`
(e.g. `4.3.1/`). The HTML reference is described in that repository's root README.
Install script/test dependencies with `.venv/bin/python -m pip install '.[dev]'` from
`nd-live-mcp/`; this includes PyYAML and Yamale.

---

## How a parameter is classified

A parameter is treated as **JSON-encoded** (and therefore modeled) when its
`parameterType` is a structure or a JSON array:

| `parameterType` | Meaning | Modeled as |
| --- | --- | --- |
| `structureArray` | JSON array of objects | `list(include('<map>_<param>'))` |
| `struct` | JSON object | `include('<map>_<param>')` |
| `string[]`, `ipAddress[]` | JSON array of scalars | `list(str())` |

String-*syntax* composites (`ipAddressList`, `integerRange`, `interfaceRange`) are
a single formatted string on the wire, so they are modeled as scalar `str()`.

Full type-mapping, naming (`snake_case`), `required` semantics, and enum handling
are documented in `policy_device_templates.proposal.md`.

### Nested structs: API depth limit + DSL fallback

The ND API metadata (`parameters[].structureParameters`) only expands **one** level
of `structureArray` nesting. Deeper structs (e.g.
`route_map_enhanced.entries[].ruleEntries[]`, the `sgm` group/policy sub-lists)
come back with no fields. `nd_template_dsl.py` recovers those from the template's
raw `content` DSL. The parser is validated against a case the API *does* expose
(`ip_acl.ACES`) — its field set matches the API exactly.

---

## Regenerate

The generators read a live ND, read-only, via `ND_*` environment variables.

```bash
# 1) Scan the whole template library for composite params:
ND_HOST=https://<nd-host> ND_DOMAIN=<domain> ND_USERNAME=<user> ND_PASSWORD=<pass> \
ND_VERIFY_TLS=false \
  python find_json_encoded_params.py --output-md json_encoded_params_report.md \
                                     --output-json json_encoded_params_report.json

# 2) Generate the NaC-ND proposal for the 39 policy/device templates:
ND_HOST=https://<nd-host> ND_DOMAIN=<domain> ND_USERNAME=<user> ND_PASSWORD=<pass> \
ND_VERIFY_TLS=false \
  python gen_policy_device_model.py

# 3) Validate the generated schema with Yamale:
python -m pip install yamale
python -c "import yamale; yamale.make_schema('policy_device_templates.proposal.yaml'); print('YAMALE_SCHEMA_OK')"
```

> The scripts reuse the read-only `nd` client from the `nd-live-mcp` project. Set
> `PYTHONPATH` to that project (or run them from within it) so `import nd` resolves.

Current output: **39** template maps + **50** struct include definitions; schema
loads clean (`YAMALE_SCHEMA_OK`).

---

## Scope & status

- **Proposal only.** The generated schema is a review artifact — it is **not**
  wired into `nac-nd/schemas/schema.yaml`.
- **In scope:** `POLICY` / `DEVICE` templates with composite parameters.
- **Out of scope:** other template types (profile / fabric / report), regex/format
  tightening on ip/interface/mac fields (kept as conservative `str()`), and
  value-conditional validation (belongs in `nac-validate`, not Yamale).

---

## Security

ND access is **read-only** (`GET` only). Credentials are supplied via environment
variables — do not commit them. `ND_VERIFY_TLS=false` is for lab use; enable TLS
verification against production controllers.
