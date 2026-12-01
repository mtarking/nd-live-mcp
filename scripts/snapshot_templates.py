#!/usr/bin/env python3
"""Snapshot config templates from a live ND (read-only) for offline generation.

Fetches every template matching a templateType/templateSubType (default
policy/device) and writes:

  * <out>/templates/<name>.template      - raw template content (DSL + body)
  * <out>/<type>_<subtype>_templates.json - every template's API detail without
    `content` (description, contentType, supportedPlatforms, parameters, ...)

Downstream generators (registry, HTML reference) read only this snapshot, so
their output reflects exactly what that ND release served.

Usage:
    cd nd-live-mcp
    set -a; . ./.env; set +a
    .venv/bin/python scripts/snapshot_templates.py --out ../nd-native-templates-to-nac/4.3.1
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from nd.client import NdClient  # noqa: E402
from nd.config import NdConfig  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--type", default="policy", dest="template_type")
    parser.add_argument("--subtype", default="device", dest="template_subtype")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    config = NdConfig.from_env()
    records = []
    with NdClient(config) as client:
        version = client.get("", "/version.json").get("build_version")
        listing = client.manage_get("/configTemplates", params={"max": 5000})
        summaries = [
            t for t in listing.get("templates") or []
            if str(t.get("templateType")).lower() == args.template_type.lower()
            and str(t.get("templateSubType")).lower() == args.template_subtype.lower()
        ]
        tdir = args.out / "templates"
        tdir.mkdir(parents=True, exist_ok=True)
        for idx, summary in enumerate(sorted(summaries, key=lambda t: t["name"]), start=1):
            name = summary["name"]
            print(f"[{idx}/{len(summaries)}] {name}", file=sys.stderr)
            detail = client.manage_get(f"/configTemplates/{name}")
            (tdir / f"{name}.template").write_text(detail.get("content") or "", encoding="utf-8")
            records.append({k: v for k, v in detail.items() if k != "content"})

    out = args.out / f"{args.template_type}_{args.template_subtype}_templates.json"
    payload = {
        "source": {"host": config.host, "nd_version": version, "captured": date.today().isoformat(),
                   "templateType": args.template_type, "templateSubType": args.template_subtype},
        "templates": records,
    }
    out.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {len(records)} templates -> {out} and {tdir}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
