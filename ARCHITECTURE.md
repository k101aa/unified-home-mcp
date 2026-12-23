# Architecture & Repository Strategy

> **Current status:** this repository contains the source monorepo, tested
> editable installs, local reconciliation documentation, and a GitHub Actions CI
> workflow. PyPI releases, Docker images, and release automation are planned and
> are not available yet.

## Decision

**One monorepo** containing:

1. A shared core package (HTTP, config, errors)
2. One standalone MCP server per service (`mcp-grocy`, `mcp-firefly`, `mcp-wardrowbe`)
3. Two workflow packages (`mcp-invoices`, `mcp-statements`) shared by the
   aggregator and tested independently
4. One **unified aggregator** server (`unified-home-mcp`) that depends on the
   service and workflow packages and adds cross-service composite tools

Until the packages are published, install all seven workspace packages from
this checkout in one resolution pass:

```bash
pip install -e packages/core -e packages/mcp-grocy -e packages/mcp-firefly \
  -e packages/mcp-invoices -e packages/mcp-statements -e packages/mcp-wardrowbe \
  -e packages/unified-home-mcp
```

Once published, users will be able to choose an entry point such as
`pip install unified-home-mcp` for everything plus composites.

---

## Why not separate repositories?

Separate repos sound clean, but they break the core value proposition:

| Problem | Consequence |
|---|---|
| **No cross-service tools** | A tool call can't span MCP servers. `log_purchase` (Firefly + Grocy) becomes impossible or requires a fragile orchestrator. |
| **Duplicated infrastructure** | HTTP client, config loading, error handling, retries, tests, CI repeated per repo. |
| **Fragmented UX** | Users configure N servers and N credential sets; docs drift apart. |
| **Coordination cost** | A shared fix (e.g. TLS toggle) must be released N times. |
| **Harder discovery** | A unified "home stack" story is easier to market than three unrelated repos. |

A monorepo gives you the modularity of separate packages **without** losing the
ability to build composite tools.

## Why not one monolithic server?

A single package that ships everything is simpler to start, but:

| Problem | Consequence |
|---|---|
| **All-or-nothing install** | A Firefly-only user still installs Grocy and wardrowbe code. |
| **Coupled releases** | A wardrowbe change forces a version bump for Grocy users. |
| **Bigger attack surface** | Everyone runs code and credentials for services they don't use. |
| **Harder contribution** | Contributors must reason about the whole stack. |

Per-service packages solve this while the aggregator preserves the unified story.

---

## Proposed layout

```
unified-home-mcp/                     # repo root
├── pyproject.toml                    # uv workspace root
├── packages/
│   ├── core/                         # shared library
│   │   ├── src/unified_home_core/
│   │   │   ├── http.py               # httpx client, TLS, retries
│   │   │   ├── config.py             # pydantic-settings base
│   │   │   └── errors.py
│   │   └── pyproject.toml
│   ├── mcp-grocy/
│   │   ├── src/mcp_grocy/
│   │   │   ├── client.py
│   │   │   ├── tools.py              # tool defs shared by standalone + aggregator
│   │   │   └── server.py             # console script: mcp-grocy
│   │   └── pyproject.toml
│   ├── mcp-firefly/
│   │   ├── src/mcp_firefly/
│   │   │   ├── client.py
│   │   │   ├── tools.py
│   │   │   └── server.py             # console script: mcp-firefly
│   │   └── pyproject.toml
│   ├── mcp-invoices/                 # invoice parsing and posting
│   ├── mcp-statements/               # bank statement staging and reconciliation
│   ├── mcp-wardrowbe/
│   │   └── ...
│   └── unified-home-mcp/
│       ├── src/unified_home_mcp/
│       │   ├── __init__.py
│       │   └── server.py             # aggregator + composite tools
│       └── pyproject.toml
├── docker/                           # planned
│   ├── Dockerfile
│   └── docker-compose.yml
├── docs/
│   └── RECONCILIATION.md             # statement/invoice safety rules
├── .github/workflows/
│   ├── ci.yml                        # compile + unit tests
│   └── release.yml                   # planned: per-package tags
└── README.md
```

## Packaging (Python)

- Use **uv workspaces** so packages share a lockfile but version independently.
- Local installation uses editable installs from this checkout. Publishing each
  package to PyPI is future work, not a current distribution channel.
- Console scripts:
  - `mcp-grocy`
  - `mcp-firefly`
  - `mcp-wardrowbe`
  - `unified-home-mcp`
- The aggregator depends on the service packages by version range, e.g.
  `mcp-grocy>=0.2,<0.3`.

### Lightweight fallback

If a full workspace feels heavy at first, ship **one package** with optional
extras and multiple console scripts:

```bash
pip install unified-home-mcp            # everything
pip install unified-home-mcp[grocy]     # Grocy deps only
pip install unified-home-mcp[firefly]   # Firefly deps only
```

You can refactor into separate packages once there's demand. The important rule:
**stay in one repo** so composite tools are always possible.

---

## How the aggregator works

The aggregator does **not** spawn the other MCP servers or proxy MCP traffic.
It imports the service packages as libraries:

```python
from mcp_grocy.client import GrocyClient
from mcp_firefly.client import FireflyClient

grocy = GrocyClient()
firefly = FireflyClient()

@mcp.tool()
async def log_purchase(...):
    tx = await firefly.create_transaction(...)
    await grocy.add_stock(...)
    return {...}
```

This keeps composite tools simple, testable, and free of inter-process/circular
MCP dependencies.

---

## Distribution

| Channel | Status | What ships |
|---|---|---|
| GitHub source | Current | All workspace packages, tests, and documentation |
| Local pip/uv install | Current | Editable installs from this checkout |
| PyPI | Planned | Per-package releases |
| Docker Hub / GHCR | Planned | Aggregator image with stdio and optional HTTP transport |
| MCP registries | Planned | Aggregator and per-service listings |

A Docker image would be the easiest path for self-hosters once it exists; it is
not part of this checkout yet.

---

## Licensing

- **Grocy:** MIT
- **Firefly III:** AGPL-3.0
- **wardrowbe:** MIT

Calling these services over their HTTP APIs does **not** make your project a
derivative work, so you can license the MCP server under **MIT** (recommended
for adoption). Do not copy their source code into your repo. If you reuse an
existing MCP server's code, check its license first.

---

## Roadmap shape

| Phase | Packages | Composite tools |
|---|---|---|
| 1 | `core`, `mcp-grocy`, `mcp-firefly`, `unified-home-mcp` | `log_purchase` |
| 2 | + meal/recipe tools in `mcp-grocy` | `plan_week_meals`, `shop_from_meal_plan`, `cook_recipe` |
| 2.5 | + `mcp-invoices`, `mcp-statements` | Invoice/statement reconciliation |
| 3 | + budgets/analytics | `reconcile_grocery_spend`, `log_grocery_trip` |
| 4 | + `mcp-wardrowbe` | `log_clothing_purchase` |

---

## Summary

- **One repo.** Monorepo.
- **Multiple packages**, one per service, plus a shared core.
- **One aggregator package** for cross-service tools.
- Invoice and statement workflows live in their own packages and are composed by
  the aggregator.
- Publish each package independently once releases exist; today all seven install
  from the checkout.
- Keep composite tools in the aggregator, never in the per-service servers.
