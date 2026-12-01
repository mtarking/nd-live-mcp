# nd-live-mcp

Read-only **live Nexus Dashboard (ND)** client library plus an MCP server. Log into a running ND
and query fabric status/health, switches, interfaces, VRFs, networks, and the embedded template
library — for AgenticOps, live validation, and tests.

Design & rationale: [`../docs/ND_LIVE_MCP.md`](../docs/ND_LIVE_MCP.md).

## Architecture

The core is a plain Python library (`nd/`); the MCP server (`server.py`) is a thin wrapper over it.
The same library is imported directly by `tests/` and can be reused by CI / Ansible — MCP and CI
share the *code*, not the *execution path*.

```
nd/
  config.py    env/secrets, per-service base URLs, TLS + output settings
  auth.py      POST /api/v1/infra/login, JWT cache, refresh on 401
  client.py    httpx GET core (read-only), auth + single re-auth retry
  render.py    compact tables + hard output-size guard
  tools/       fabrics, switches, interfaces, vrfs, networks, templates
server.py      FastMCP server exposing the tools (stdio)
tests/         deterministic tests importing nd/ directly (no live ND, no LLM)
```

## Scope

- **Read-only (GET only)** by design. No config-push/remediation in v1.
- Compact output by default; pass `detail=true` for full JSON on a specific item.
- Every result is truncated to `ND_MAX_OUTPUT_CHARS` to protect the model's context.

## Setup

```bash
cd nd-live-mcp
uv venv --python 3.12
uv sync --frozen --extra dev          # exact versions from uv.lock
uv pip install yamale                 # only for the template scripts in scripts/
cp .env.example .env   # then fill in ND_HOST / ND_USERNAME / ND_PASSWORD
```

Credentials are read from `ND_*` environment variables — never from tool arguments or chat.
`server.py` also loads the gitignored `nd-live-mcp/.env` at startup to fill any `ND_*` value
that is not already set, so MCP client configs need no credentials. Prefer an OS keychain that
populates the environment over a plaintext `.env` outside a lab. The scripts read the
environment only: `set -a; . ./.env; set +a` before running them.

If the server dies with `dyld: Library not loaded: @rpath/libpython3.12.dylib`, the interpreter
the venv was built from has been removed (e.g. a uv-managed Python was cleaned up). Rebuild the
venv with the commands above. If `uv` itself is missing, install it with `brew install uv`, or
run it from a throwaway venv: `python3 -m venv /tmp/uvboot && /tmp/uvboot/bin/pip install uv`.

## Run the tests (no live ND needed)

```bash
uv run pytest -q
```

## Run the server

```bash
uv run server.py        # stdio transport (default)
```

## Register with VS Code / Copilot or Claude Code

The workspace `.vscode/mcp.json` launches the venv interpreter directly, with absolute paths, so
it works whatever directory the client starts in:

```jsonc
{
  "servers": {
    "nd-live": {
      "type": "stdio",
      "command": "${workspaceFolder}/nd-live-mcp/.venv/bin/python",
      "args": ["${workspaceFolder}/nd-live-mcp/server.py"],
      "cwd": "${workspaceFolder}/nd-live-mcp"
    }
  }
}
```

The Copilot harness receives this definition through VS Code's editor forwarding, which does
**not** carry `envFile` or `${input:...}` prompts. That is why the server reads `.env` itself
rather than relying on the client. Anything set in a client `env` block still wins over `.env`.
After fixing the venv or changing `.env`, restart the server (**MCP: List Servers → nd-live →
Restart**) or start a new chat so the tools are rediscovered. Enable/disable per session from the
Tools picker, or Start/Stop the server to control its context cost.

Claude Code reads the workspace `.mcp.json` instead. Its `nd-live` entry runs `uv run server.py`,
which needs `uv` on `PATH`. Any `ND_*` placeholders in its `env` block override `.env`, so remove
them to use the local credentials.

## Tools

| Tool | Purpose |
| --- | --- |
| `nd_list_fabrics` / `nd_get_fabric` | Fabric inventory (Manage) |
| `nd_fabric_health` | Health/anomaly summary (Analyze) |
| `nd_list_switches` | Switch inventory (Manage) |
| `nd_switch_interfaces` | Interfaces for a switch (Manage) |
| `nd_list_vrfs` / `nd_get_vrf` | VRFs (Manage) |
| `nd_list_networks` / `nd_get_network` | Networks (Manage) |
| `nd_list_templates` / `nd_get_template` | Embedded template library (Manage) |

`nd_list_templates` turns a plain `name_filter` (e.g. `acl`) into the Lucene filter
`name:*acl*`; ND 4.3 rejects bare terms with HTTP 400 "Missing filter operator". A value that
already contains `:` (e.g. `name:ip_acl`) is passed through unchanged.

Template-analysis scripts that reuse this client (JSON-encoded parameter scan, Yamale proposal,
registry drift, HTML reference) are described in [`scripts/README.md`](scripts/README.md).

## Confirm at integration

- Per-service base paths default to the ND 4.2.1 `servers` blocks (`/api/v1/manage`,
  `/api/v1/analyze`, `/api/v1/infra`, `/api/v1/oneManage`); override via `ND_*_BASE` if your
  deployment differs.
- Some per-item field names are parsed defensively; verify against your ND build and adjust the
  `first([...])` key lists in `nd/tools/` if a column shows `-`.
