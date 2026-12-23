# Unified Home MCP

[![CI](https://github.com/yushowcase/unified-home-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/yushowcase/unified-home-mcp/actions/workflows/ci.yml)

A monorepo of [Model Context Protocol](https://modelcontextprotocol.io) servers
for self-hosted home services — **Grocy**, **Firefly III**, and **wardrowbe**.

The **unified aggregator** re-exports the per-service tools, adds cross-service
composites such as `log_purchase`, and composes the invoice and bank-statement
reconciliation workflows. Every supervised write has a preview and explicit
confirmation path.

## Packages

| Package | Console script | Purpose |
|---|---|---|
| `packages/core` | — | Shared HTTP, config, TLS, and error handling |
| `packages/mcp-grocy` | `mcp-grocy` | Grocy-only MCP server |
| `packages/mcp-firefly` | `mcp-firefly` | Firefly III-only MCP server |
| `packages/mcp-invoices` | — | Invoice parsing, product mapping, and posting |
| `packages/mcp-statements` | — | Bank statement staging and reconciliation |
| `packages/mcp-wardrowbe` | `mcp-wardrowbe` | wardrowbe read-only MCP server |
| `packages/unified-home-mcp` | `unified-home-mcp` | All tools + composite tools |

Install the per-service packages you need, or the aggregator for everything.
Requires **Python 3.10 or newer**.

## Quick start

### With pip (tested)

```bash
git clone https://github.com/yushowcase/unified-home-mcp.git
cd unified-home-mcp
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux

# Install every local workspace package in one resolution pass.
# The workspace packages are not published yet, so they must be listed here.
pip install -e packages/core -e packages/mcp-grocy -e packages/mcp-firefly -e packages/mcp-invoices -e packages/mcp-statements -e packages/mcp-wardrowbe -e packages/unified-home-mcp

cp .env.example .env          # fill in your credentials
unified-home-mcp
```

### With uv (optional)

```bash
git clone https://github.com/yushowcase/unified-home-mcp.git
cd unified-home-mcp
uv sync --all-packages
cp .env.example .env          # fill in your credentials
uv run unified-home-mcp
```

## Configuration

Settings are read from environment variables or a `.env` file in the working
directory.

```ini
# Grocy
GROCY_BASE_URL=http://grocy.local:9283
GROCY_API_KEY=your-grocy-api-key
GROCY_VERIFY_SSL=true
GROCY_CA_BUNDLE=
# Optional: defaults for new products when a location/unit is omitted.
GROCY_DEFAULT_LOCATION_ID=
GROCY_DEFAULT_QU_ID=
# Optional: default store (shopping location) for new products.
GROCY_DEFAULT_SHOPPING_LOCATION_ID=

# Firefly III
FIREFLY_BASE_URL=http://firefly.local:8080/api
FIREFLY_ACCESS_TOKEN=your-firefly-personal-access-token
FIREFLY_VERIFY_SSL=true
FIREFLY_CA_BUNDLE=

# wardrowbe
WARDROWBE_BASE_URL=http://wardrowbe.local:8000
WARDROWBE_TOKEN=
WARDROWBE_EMAIL=
WARDROWBE_DISPLAY_NAME=
WARDROWBE_CURRENCY=INR
WARDROWBE_VERIFY_SSL=true
WARDROWBE_CA_BUNDLE=
```

- **Grocy key:** Settings → Manage API keys. Grant the permissions you need
  (products, shopping list, stock, recipes, meal plan, and tasks).
- **Product defaults:** `grocy_create_product` accepts location, shopping
  location (store), unit and group names or IDs and supports `dry_run` and
  `copy_from_product_id`. If you omit location/unit, it uses
  `GROCY_DEFAULT_LOCATION_ID` / `GROCY_DEFAULT_QU_ID` when set; otherwise it
  returns the available choices instead of creating a half-specified product.
  The shopping location is optional and falls back to
  `GROCY_DEFAULT_SHOPPING_LOCATION_ID`. If purchase and stock units differ,
  pass `purchase_to_stock_factor` (for example 12 for 1 Pack = 12 Piece) or set
  the conversion later with `grocy_set_unit_conversion`.
- **Firefly token:** Profile → Personal Access Tokens. Grant read/write on
  accounts, transactions, and categories.
- **wardrowbe auth:** every route needs a Bearer JWT. Set `WARDROWBE_TOKEN` to
  reuse one, or set `WARDROWBE_EMAIL` on an instance running with `DEBUG=true`
  so the client mints one via `/api/v1/auth/sync` and refreshes it after a 401.
  There is no API-key or client-credentials flow; an OIDC instance needs a user
  token in `WARDROWBE_TOKEN`.
- **Self-signed TLS:** set `*_VERIFY_SSL=false` or point `*_CA_BUNDLE` at a PEM
  file.
- **Example defaults:** the seeded statement, invoice, and merchant files use
  placeholder account names and rules. Configure your own in the runtime data
  directory (`statement_rules`, `invoice_aliases`, `invoice_packs`) so personal
  account details and identifiers are not committed to the repository.

### Base URL formats

Both clients normalize common variants, so these all work:

| Service | Accepted values for `*_BASE_URL` | Resolved to |
|---|---|---|
| Grocy | `http://host:9283`, `http://host:9283/`, `http://host:9283/api`, `https://host/grocy`, `https://host/grocy/api` | root/subpath, then `/api/...` |
| Firefly III | `http://host:8080`, `http://host:8080/api`, `http://host:8080/api/v1`, `https://host/firefly/api` | `.../api`, then `/v1/...` |

`connection_check` prints the resolved URL and the service version for both
backends, which makes a wrong host, missing `/api`, or wrong subpath obvious.

### Deployment variations

| Setup | What to set |
|---|---|
| Services on the same machine | `localhost` and the published port |
| Services on another LAN host | LAN IP or hostname, e.g. `http://grocy.local:9283` |
| Reverse proxy / subpath | Include the public prefix, e.g. `https://home.example.com/grocy` and `https://home.example.com/firefly/api`. The proxy must forward `GROCY-API-KEY` / `Authorization` and preserve `/api` paths |
| HTTPS with a private CA | `*_CA_BUNDLE=/path/to/ca.pem`; for self-signed certs use `*_VERIFY_SSL=false` |
| HTTPS by IP with a hostname cert | Use the hostname in the URL or add the IP as a SAN; disabling verification is the fallback |
| Docker services, MCP server on the host | Use the published host port (`localhost:...`) |
| Docker services, MCP server in a container | Use the compose service name (`http://grocy:80`, `http://firefly:8080/api`) or `host.docker.internal` on Docker Desktop. `localhost` inside the container is the container itself |
| VPN / Tailscale | Use the VPN address or hostname and make sure the service port is reachable |
| Multiple Grocy or Firefly instances | Add one MCP server entry per instance with its own environment. Tool names are namespaced by the client |
| A remote MCP client | stdio only today; use a local bridge or wait for the optional Streamable HTTP transport |

### Versions and permissions

- Tested with **Grocy 4.6.0** and **Firefly III 6.7.8**.
- Grocy 3.x is best-effort: entity names and response shapes fall back, but
  3.x-only product and shopping-list fields may differ.
- Firefly's v1 API is stable across 5.x and 6.x; field-level differences
  surface as API errors.
- Grocy API key: enable products, shopping list, stock, recipes, meal plan, and
  task permissions (the exact checkbox names vary slightly by Grocy version).
- Firefly token: read/write on accounts, transactions, and categories.
- Interactive SSO/2FA proxies are not supported; use an API key or token and
  allow the API paths through.
- Firefly transaction `date` defaults to the MCP server's local date. Pass
  `date` explicitly or run the server in the household timezone.

## Natural-language meal logging

The server does not parse language itself; the MCP client does that and calls
the tools below. A typical flow for **“I had one serving of paneer bhurji for
breakfast”** is:

```text
grocy_find_recipe(name="paneer bhurji")
grocy_log_meal(
  recipe="Paneer Bhurji",
  section="breakfast",
  servings=1,
  day="2026-10-24"          # optional, defaults to today
)
```

`grocy_log_meal` coordinates several writes in one call:

1. Creates the meal-plan entry with `done=0`.
2. Uses Grocy's hidden `mealplan-shadow` recipe so the meal's servings scale
   correctly.
3. Adds only the **shortfall** to the shopping list.
4. Consumes whatever ingredients are in stock (partial stock is fine).
5. Marks the meal-plan entry `done=1`.

The result reports what was consumed and what was added to the shopping list.
Repeating the same log call returns the existing entry and makes no changes;
pass `force=true` only to create a second entry.

These writes are coordinated, not transactional across Grocy endpoints. If
stock consumption fails after the plan or shopping-list write, the call reports
the failure and leaves the plan pending (`done=0`) for inspection; it does not
silently roll everything back.

Common cases:

| User says | Tool call |
|---|---|
| “Two banana shakes” | `grocy_log_meal(recipe="Banana Shake", servings=2, section="breakfast")` |
| “Three rotis” (a product) | `grocy_log_meal(product="Roti", product_amount=3, section="lunch")` |
| “One banana” (stock unit) | `grocy_log_meal(product="Banana", product_amount=1, section="breakfast")` |
| “I had mushroom masala” (no ingredients configured) | The tool asks for ingredients; then `grocy_add_recipe_ingredient` and retry |
| “Log it anyway, I'll add the recipe later” | `grocy_log_meal(..., allow_placeholder=true)` |
| “What would that do?” | Add `dry_run=true`; nothing is written |

Safety defaults:

- A missing recipe, a recipe with no ingredient positions, or an unresolved
  ingredient product makes **no changes** and returns what is needed.
- Product creation uses `grocy_create_product`, which resolves names/IDs,
  inherits defaults, and returns choices rather than guessing when a location or
  unit is ambiguous.
- Meal-plan deletion is available as `grocy_delete_meal_plan`; product and
  transaction deletes remain intentionally unexposed.

Product-only meals are supported too:

```text
grocy_log_meal(product="Banana", product_amount=1, section="breakfast")
```

Use `grocy_find_product` first when the name is ambiguous. Product consumption
uses the product's stock unit; pass `product_unit` only when it matches that unit.

Recipe authoring uses the same name/ID resolution:

```text
grocy_create_recipe(
  name="Poha",
  base_servings=2,
  ingredients=[
    {"product": "Poha", "amount": 200, "unit": "Gram"},
    {"product": "Pyaaz", "amount": 1, "unit": "Piece"}
  ]
)
```

If a listed product does not exist, the recipe is not created; create the
product first, then retry. `grocy_find_product` and `grocy_find_recipe` help the
client resolve names before writing. `grocy_create_quantity_unit` adds units
such as `Cup` when a recipe needs one.

### Meal prep and overnight soaking

Some recipes need work a day before cooking — dal makhani and chole both need
their dal/chole soaked overnight. Store those steps on the recipe itself:

```text
grocy_update_recipe(
  recipe_id=12,
  prep_steps=[
    {
      "label": "Soak dal and chole in water overnight",
      "days_before": 1,
      "note": "Use plenty of water; drain before cooking."
    }
  ]
)
```

`days_before=1` means the reminder is due the day before the planned meal;
`days_before=0` means same-day prep. Prep steps are metadata only: soaking does
not consume stock or move inventory.

Before suggesting recipes for a specific day, call
`grocy_list_feasible_recipes(meal_date="2026-10-26", as_of_date="2026-10-26")`.
It separates recipes whose prep lead time fits from those that are already too
late, and shows the prep each blocked recipe needs. `grocy_list_recipes` and
`grocy_find_recipe` also include a compact prep summary. Recipes with no prep
metadata are marked `prep=none recorded`, so add prep steps to any recipe that
needs advance work.

Planning a meal creates one Grocy task per prep step automatically:

```text
grocy_create_meal_plan(day="2026-10-26", recipe_id=12, section="dinner")
# or, for a whole week:
plan_week_meals(week_start="2026-10-24", meals=[...], schedule_prep=true)
```

Inspect and complete the reminders with:

```text
grocy_list_tasks()
grocy_complete_task(task_id=8)
```

Changing a plan's day, recipe, or section reschedules its prep tasks; deleting a
plan removes them. After editing a recipe's prep steps, refresh an existing plan
with `grocy_schedule_meal_prep(meal_plan_id=..., force=true)`. `grocy_log_meal`
is for a meal that has already been eaten: it records the meal and warns that it
did not create or complete prep tasks.

`grocy_create_meal_plan` and `plan_week_meals` refuse to plan a recipe whose
prep lead time has already passed. If the prep was already done, pass
`allow_past_prep=true`; the meal is created without creating past-due prep
tasks.

## Running a server

```bash
mcp-grocy            # Grocy only
mcp-firefly          # Firefly III only
unified-home-mcp     # everything + composites
```

All servers speak MCP over **stdio**.

## MCP client configuration

### OpenCode (`~/.config/opencode/opencode.jsonc`)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "unified-home": {
        "type": "local",
        "command": ["unified-home-mcp"],
        "environment": {
          "GROCY_BASE_URL": "http://grocy.local:9283",
          "GROCY_API_KEY": "your-grocy-api-key",
          "FIREFLY_BASE_URL": "http://firefly.local:8080/api",
          "FIREFLY_ACCESS_TOKEN": "your-firefly-token"
        }
      }
    }
  }
}
```

> If your client cannot resolve `unified-home-mcp`, point the command at the
> interpreter instead: `["python", "-m", "unified_home_mcp.server"]` (or use the
> absolute path to the Python executable).

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "unified-home": {
      "command": "unified-home-mcp",
      "env": {
        "GROCY_BASE_URL": "http://grocy.local:9283",
        "GROCY_API_KEY": "your-grocy-api-key",
        "FIREFLY_BASE_URL": "http://firefly.local:8080/api",
        "FIREFLY_ACCESS_TOKEN": "your-firefly-token"
      }
    }
  }
}
```

## Compatibility

Tested against **Grocy 4.6.0** and **Firefly III 6.7.8**.

- Grocy 4.x uses plural entity names (`products`, `locations`, …); the client
  falls back to the singular names used by Grocy 3.x when needed.
- Grocy 4.x shopping-list writes use `/api/stock/shoppinglist/*`.
- Firefly writes use the grouped `{ "transactions": [ … ] }` payload accepted by
  current Firefly III releases. The grouped payload uses `source_id`; `date`
  defaults to today and `currency_code` defaults to the source account's currency.
- Grocy's recipe→shopping-list endpoint uses the recipe's configured
  `desired_servings`. `grocy_log_meal` instead uses the per-meal shadow recipe,
  so it respects the meal's `recipe_servings` and adds only the actual shortfall.
- Meal-prep tasks use Grocy's `/api/userfields/recipes/{id}` and `/api/tasks`
  APIs (Grocy 4.x). The `recipes.prep` userfield is created automatically on
  first use; the API key needs task and recipe permissions.
- Self-hosted TLS: set `*_VERIFY_SSL=false` or point `*_CA_BUNDLE` at a PEM file.
- wardrowbe: tested against the 1.x API. Tools use `/api/v1`; clothing writes
  are exposed through `log_clothing_purchase`. The API has no key or client-credentials flow, so
  `WARDROWBE_TOKEN` or dev-mode `WARDROWBE_EMAIL` is required.

## Tools

### Grocy

| Tool | Description |
|---|---|
| `grocy_list_products` | List the product catalog |
| `grocy_get_product` | Get one product |
| `grocy_create_product` | Create a product (name/ID refs, preview, defaults) |
| `grocy_update_product` | Update a product (name/ID refs) |
| `grocy_list_locations` | List storage locations |
| `grocy_list_shopping_locations` | List stores (shopping locations) |
| `grocy_list_quantity_units` | List quantity units |
| `grocy_list_product_groups` | List product groups |
| `grocy_list_unit_conversions` | List unit conversions |
| `grocy_set_unit_conversion` | Create/update a unit conversion |
| `grocy_list_shopping_list` | List the shopping list |
| `grocy_add_to_shopping_list` | Add an existing product to the list |
| `grocy_get_stock` | Get stock for a product |
| `grocy_add_stock` | Add stock (purchase) |
| `grocy_consume_stock` | Consume/use up stock |
| `grocy_inventory_stock` | Set counted stock (correction) |
| `grocy_list_recipes` | List normal recipes with prep summaries |
| `grocy_find_recipe` | Find a recipe by exact/partial name with prep summary |
| `grocy_list_feasible_recipes` | Filter recipes by prep lead time for a target date |
| `grocy_find_product` | Find a product with stock, unit, location, and group |
| `grocy_get_recipe` | Get a recipe, servings, ingredients, and prep steps |
| `grocy_create_recipe` | Create a recipe with optional ingredients and prep steps |
| `grocy_update_recipe` | Update recipe name, servings, description, or prep steps |
| `grocy_add_recipe_ingredient` | Add an existing product to a recipe |
| `grocy_update_recipe_ingredient` | Update one ingredient position |
| `grocy_remove_recipe_ingredient` | Remove one ingredient position |
| `grocy_create_quantity_unit` | Create a unit such as Cup or Tablespoon |
| `grocy_add_recipe_to_shopping_list` | Add missing recipe ingredients to the list |
| `grocy_consume_recipe` | Consume a recipe's ingredients from stock |
| `grocy_list_meal_plan_sections` | List breakfast/lunch/dinner sections |
| `grocy_list_meal_plans` | List meal plans by date range |
| `grocy_create_meal_plan` | Create one meal plan entry (supports `done`; blocks past prep) |
| `grocy_update_meal_plan` | Update a meal plan entry |
| `grocy_delete_meal_plan` | Delete a meal plan entry and its prep tasks (explicit) |
| `grocy_list_tasks` | List open tasks, including linked meal-prep reminders |
| `grocy_complete_task` | Mark a task done (for example a prep reminder) |
| `grocy_schedule_meal_prep` | Create or refresh a planned meal's prep tasks |
| `grocy_log_meal` | Log an eaten meal, consume stock, fill shopping-list shortfall, mark done |

### Firefly III

| Tool | Description |
|---|---|
| `firefly_list_accounts` | List accounts |
| `firefly_get_account` | Get one account |
| `firefly_create_withdrawal` | Create an expense (currency defaults to account, date to today) |
| `firefly_create_deposit` | Create income |
| `firefly_create_transfer` | Move money between asset accounts |
| `firefly_list_transactions` | List recent transactions |
| `firefly_find_by_external_id` | Look up a transaction by its external reference |
| `firefly_list_categories` | List categories |
| `firefly_create_category` | Create a category |

### wardrowbe

| Tool | Description |
|---|---|
| `wardrowbe_connection_check` | Verify URL, auth mode, token, and item visibility |
| `wardrowbe_list_items` | List items with price, wear count, and status |
| `wardrowbe_get_item` | Get one item's price, purchase date, wears, and wash state |
| `wardrowbe_wear_stats` | Get an item's wear history |
| `wardrowbe_list_item_types` | List the wardrobe types the instance accepts |
| `wardrowbe_analytics` | Wardrobe totals, most/least/never worn, and insights |

### Invoices

| Tool | Description |
|---|---|
| `invoice_preview` | Parse an invoice and show product, stock, and payment matches without writing |
| `invoice_post` | Post confirmed invoice lines to Grocy stock and settle the payment in Firefly |
| `invoice_aliases` | List or add invoice-term to Grocy-product aliases |
| `invoice_packs` | Set how many stock units one purchased pack contains |

See [reconciliation and recovery rules](docs/RECONCILIATION.md) for the checks
that block unsafe writes.

### Bank statements

| Tool | Description |
|---|---|
| `statement_import` | Parse a bank statement PDF or CSV and stage it without posting |
| `statement_review` | List staged rows that still need a decision |
| `statement_resolve` | Record the action, merchant, category, or counterparty for one row |
| `statement_status` | Show staged, committed, and live account status |
| `statement_commit` | Validate and post or adopt staged transactions |
| `statement_rollback` | Remove transactions created by this import |
| `statement_rules` | Inspect or extend the merchant and classification rules |

### Unified

| Tool | Description |
|---|---|
| `connection_check` | Verify Grocy + Firefly + wardrowbe connectivity |
| `log_purchase` | Firefly withdrawal + Grocy stock/shopping update |
| `plan_week_meals` | Create a week of meal plans, schedule prep, and block past prep |
| `wardrobe_cost_report` | Cost per wear from wardrobe price + wear count, plus never worn |
| `reconcile_wardrobe_spend` | Match Firefly clothing withdrawals to wardrobe purchases |
| `log_clothing_purchase` | Preview/create a photo-backed clothing purchase, or reuse an imported Firefly payment |
| `clothing_purchase_status` | Inspect durable purchase progress and partial failures |

### Clothing purchases: two paths

Both paths default to **preview** (`dry_run=true`). Use a stable `purchase_key`
and pass `dry_run=false` explicitly after checking the preview. `image_path`
is on the MCP host (not the browser device or Docker server). PNG, JPEG and
WebP are supported up to 10 MiB. AI tagging is opt-in (`skip_ai=false`).

**New purchase:** record the expense and upload the wardrobe item:

```text
log_clothing_purchase(
  purchase_key="uniqlo-receipt-2026-12-17-shirt",
  image_path="D:/photos/shirt.jpg", name="Navy overshirt", item_type="top",
  brand="Uniqlo", firefly_account_id="3", amount="2990.00",
  purchase_date="2026-12-17", currency_code="INR", merchant="Uniqlo"
)
```

**Already imported statement:** after `statement_commit`, identify the Firefly
transaction using `firefly_find_by_external_id`/`firefly_list_transactions`,
then attach a photo without posting another withdrawal:

```text
log_clothing_purchase(
  purchase_key="statement-clothing-8842",
  firefly_transaction_id="8842",
  image_path="D:/photos/shirt.jpg", name="Navy overshirt", item_type="top"
)
```

The existing-payment path derives price/date/merchant from Firefly and rejects
overrides. Split transaction groups require `firefly_journal_id` to select
one withdrawal. This slice supports **one item per selected split**, not a
multi-item basket total. Refunds/transfers and foreign-currency purchases are
rejected; currency must match `WARDROWBE_CURRENCY`. No Grocy stock is changed,
and statement review/commit remains a separate, explicit workflow.

Progress is stored in `WARDROWBE_PURCHASE_LEDGER` (see `.env.example`). Preserve
and share this ledger across all processes writing to the same services.
Changing a completed key's arguments is rejected, and each selected Firefly
journal can be linked once per backend pair and wardrobe user. The item notes
also retain a `[uhm:firefly:<transaction>:<journal>]` reference.

If metadata PATCH fails after upload, retry **identical arguments with the same
key** to finish without re-creating the payment or item. If a create request
fails or its response is lost, `clothing_purchase_status(purchase_key="...")`
reports `firefly_pending` or `wardrobe_pending`: inspect the remote services
before any operator repair. Do not delete the ledger or switch keys to retry.
There is no automatic rollback or automatic recovery of an uncertain create.
Dev authentication can sync the user profile; preview mode performs no auth
sync, item creation, financial posting, or ledger writes.

## Development

### Bank/Blinkit reconciliation

Bank commits and Blinkit invoice posting now block failed arithmetic, missing
balances/identity, unresolved rows, and ambiguous payment reuse. Payment matching
checks account, currency, withdrawal direction, merchant, amount and date; it
does not rely on amount alone. Both import orders are supported, sequentially.
Invoice attempts are reserved before stock writes to stop unsafe retries after
partial failures. See [reconciliation and recovery rules](docs/RECONCILIATION.md).

```bash
# Install every workspace package in editable mode, in one resolution pass
pip install -e packages/core -e packages/mcp-grocy -e packages/mcp-firefly -e packages/mcp-invoices -e packages/mcp-statements -e packages/mcp-wardrowbe -e packages/unified-home-mcp

# Compile-check
python -m compileall packages

# Unit tests
python -m unittest discover -s tests -v

# Run a server
unified-home-mcp
```

See `FEATURES.md` for the current and planned tool surface and
`ARCHITECTURE.md` for the repository/packaging rationale.

## License

MIT. Grocy and wardrowbe are MIT; Firefly III is AGPL-3.0. This project calls
those services over HTTP and does not incorporate their source code.
