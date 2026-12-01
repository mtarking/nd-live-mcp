#!/usr/bin/env python3
"""Select one templateType/templateSubType slice of a JSON-encoded-params scan.

Reads the JSON report written by `find_json_encoded_params.py` and writes the
subset JSON consumed by `gen_policy_device_model.py --input`, plus a Markdown
summary in the same format as the 4.2.1 artifacts. Offline: no ND access.

Usage:
    cd nd-live-mcp
    .venv/bin/python scripts/select_policy_device.py REPORT.json \
        --output-json json_encoded_params_policy_device.json \
        --output-md json_encoded_params_policy_device.md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def select(
    records: list[dict[str, Any]], template_type: str, template_subtype: str
) -> list[dict[str, Any]]:
    """Return report records matching the type/subtype (case-insensitive)."""
    return [
        r
        for r in records
        if str(r.get("templateType") or "").lower() == template_type.lower()
        and str(r.get("templateSubType") or "").lower() == template_subtype.lower()
    ]


def render_markdown(records: list[dict[str, Any]]) -> str:
    lines = [
        "# Policy/Device templates with JSON-encoded (composite) parameters",
        "",
        f"Total templates flagged: **{len(records)}**",
        "",
        "| Template | JSON-encoded parameters |",
        "| --- | --- |",
    ]
    for r in records:
        params = "<br>".join(
            f"`{p['name']}` ({p['parameterType']})" for p in r["composite_parameters"]
        )
        lines.append(f"| `{r['name']}` | {params} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="find_json_encoded_params.py JSON report.")
    parser.add_argument("--type", default="policy", dest="template_type")
    parser.add_argument("--subtype", default="device", dest="template_subtype")
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument("--output-md", type=Path)
    args = parser.parse_args()

    records = select(
        json.loads(args.report.read_text(encoding="utf-8")),
        args.template_type,
        args.template_subtype,
    )
    args.output_json.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"Wrote {len(records)} template(s) -> {args.output_json}")
    if args.output_md:
        args.output_md.write_text(render_markdown(records), encoding="utf-8")
        print(f"Wrote Markdown summary -> {args.output_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
