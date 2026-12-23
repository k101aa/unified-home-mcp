# Unified Home MCP — Feature Set

A single MCP server bridging **Grocy**, **Firefly III**, and **wardrowbe**.
This document lists the current and planned tool surface, grouped by domain and
rollout phase. Items marked **Planned** are not implemented.

---

## Design principles

1. **Read vs. write separated.** Read tools are safe and idempotent; write tools
   change state and should be easy to identify.
2. **Destructive actions are explicit.** Deletes/clears require an explicit tool
   call and should never be triggered implicitly by a "helpful" composite.
3. **Reference data is discoverable.** Before creating a product/meal plan, the
   assistant must be able to list valid locations, quantity units, recipes, etc.
4. **Composite tools are opt-in.** Cross-service tools exist for convenience, but
   each underlying action is also available as a separate tool call.
5. **Partial failure is reported, not hidden.** Composite tools return per-step
   results so a Firefly success + Grocy failure is visible.
6. **Pagination where supported.** List tools accept `page`/`page_size` and
   report totals when the backing API supports it.

---

## 1. Grocy tools

### 1.1 Reference data (read-only)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_locations` | `GET /api/objects/locations` | Storage locations (fridge, pantry, …) |
| `grocy_list_shopping_locations` | `GET /api/objects/shopping_locations` | Stores (Blinkit, dairy, …) |
| `grocy_list_quantity_units` | `GET /api/objects/quantity_units` | Units (pcs, kg, L, …) |
| `grocy_list_product_groups` | `GET /api/objects/product_groups` | Categories (dairy, produce, …) |
| `grocy_list_unit_conversions` | `GET /api/objects/quantity_unit_conversions` | Global and product-specific conversions |
| `grocy_set_unit_conversion` | `POST/PUT /api/objects/quantity_unit_conversions` | Create/update a conversion |
| `grocy_list_recipes` | `GET /api/objects/recipes` | Recipes available for meal plans |

### 1.2 Products (master data)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_products` | `GET /api/objects/products` | List catalog (exists) |
| `grocy_get_product` | `GET /api/objects/products/{id}` | Product details |
| `grocy_create_product` | `POST /api/objects/products` | Add a new product |
| `grocy_update_product` | `PUT /api/objects/products/{id}` | Edit product fields |
| `grocy_delete_product` | `DELETE /api/objects/products/{id}` | Planned: remove a product (explicit) |

**Create/update fields:** `name`, `location`, `shopping_location`,
`purchase_unit`, `stock_unit`, `purchase_to_stock_factor`, `product_group`,
`min_stock_amount`, `default_best_before_days`, `description`. Location,
shopping location, group and units accept a name or ID. `grocy_create_product`
also supports `dry_run` and `copy_from_product_id`; omitted location/unit fall
back to `GROCY_DEFAULT_LOCATION_ID` / `GROCY_DEFAULT_QU_ID` when configured,
otherwise the tool returns the available choices instead of guessing. The
shopping location is optional and falls back to
`GROCY_DEFAULT_SHOPPING_LOCATION_ID`. Differing purchase and stock units get a
product-specific conversion; pass `purchase_to_stock_factor` to set it in one
step.

### 1.3 Stock (implemented subset)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_get_stock` | `GET /api/stock/products/{id}` | Current stock for a product |
| `grocy_add_stock` | `POST /api/stock/products/{id}/add` | Purchase / add inventory |
| `grocy_consume_stock` | `POST /api/stock/products/{id}/consume` | Consume / use up |
| `grocy_inventory_stock` | `POST /api/stock/products/{id}/inventory` | Set/correct counted stock |
| `grocy_list_stock` | `GET /api/stock` | Planned: stock overview for all products |
| `grocy_open_product` | `POST /api/stock/products/{id}/open` | Planned: mark a unit as opened |

**Add-stock fields:** `amount`, `best_before_date` (optional),
`transaction_type` (`purchase`), optional price for spend tracking.
**Consume fields:** `amount`, `spoiled`, optional `location_id`.
**Inventory fields:** `new_amount`, optional `best_before_date`, `purchased_date`,
`location_id`, `price`.

### 1.4 Shopping list (implemented subset)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_shopping_list` | `GET /api/objects/shopping_list` | Current list |
| `grocy_add_to_shopping_list` | `POST /api/stock/shoppinglist/add-product` | Add product (exists) |
| `grocy_add_shopping_note` | `POST /api/objects/shopping_list` | Planned: free-text item |
| `grocy_remove_shopping_item` | `POST /api/stock/shoppinglist/remove-product` | Planned: remove one item |
| `grocy_clear_shopping_list` | `POST /api/stock/shoppinglist/clear` | Planned: clear all (explicit) |

### 1.5 Meal plans (implemented)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_meal_plans` | `GET /api/objects/meal_plan` | Plans by date range |
| `grocy_create_meal_plan` | `POST /api/objects/meal_plan` | Add recipe to a day/section |
| `grocy_update_meal_plan` | `PUT /api/objects/meal_plan/{id}` | Change recipe/day/servings |
| `grocy_delete_meal_plan` | `DELETE /api/objects/meal_plan/{id}` | Remove a plan (explicit) |
| `grocy_list_meal_plan_sections` | `GET /api/objects/meal_plan_sections` | Breakfast/lunch/dinner |
| `grocy_log_meal` | meal plan + shadow recipe + stock + shopping list | Record an eaten meal |

**Create fields:** `day` (YYYY-MM-DD), `type` (`recipe` or `product`),
`recipe_id` or `product_id`, `recipe_servings` / `product_amount`,
`section_id` or `section` (name), `note`, `done`. `allow_past_prep=true`
overrides the prep lead-time guard when the prep was already done.

### 1.6 Recipes (implemented)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_recipes` | `GET /api/objects/recipes` | Recipe names/IDs with prep summaries (normal recipes only) |
| `grocy_find_recipe` | `GET /api/objects/recipes` | Exact/partial lookup with prep summary |
| `grocy_list_feasible_recipes` | `GET /api/objects/recipes` + prep userfields | Filter recipes by prep lead time for a target date |
| `grocy_get_recipe` | `GET /api/objects/recipes/{id}` + `recipes_pos_resolved` | Recipe + ingredient amounts, stock, shortfall, prep steps |
| `grocy_create_recipe` | `POST /api/objects/recipes` + `recipes_pos` | New recipe with optional ingredients and prep steps |
| `grocy_update_recipe` | `PUT /api/objects/recipes/{id}` | Update name/servings/description/prep steps |
| `grocy_add_recipe_ingredient` | `POST /api/objects/recipes_pos` | Add an existing product |
| `grocy_update_recipe_ingredient` | `PUT /api/objects/recipes_pos/{id}` | Change amount/unit/product |
| `grocy_remove_recipe_ingredient` | `DELETE /api/objects/recipes_pos/{id}` | Remove an ingredient |
| `grocy_add_recipe_to_shopping_list` | `POST /api/recipes/{id}/add-not-fulfilled-products-to-shoppinglist` | Add missing ingredients |
| `grocy_consume_recipe` | `POST /api/recipes/{id}/consume` | Consume ingredients from stock |
| `grocy_create_quantity_unit` | `POST /api/objects/quantity_units` | Add a unit such as Cup |

Recipe creation resolves product and unit names/IDs first. If an ingredient
product does not exist or is ambiguous, **the recipe is not created**; the tool
reports what is missing so the client can ask the user or call
`grocy_create_product` first. `grocy_find_product` shows stock, unit, location,
and group for existing products. `prep_steps` on create/update records
make-ahead work; `prep_steps=[]` clears it.

> **Recipe servings and the shadow recipe:** Grocy's
> `add-not-fulfilled-products-to-shoppinglist` endpoint uses the recipe's
> configured `desired_servings`. `grocy_log_meal` avoids that mismatch by using
> the meal-plan shadow recipe (named `YYYY-MM-DD#<meal_plan_id>`), whose position
> amounts already reflect the meal's `recipe_servings`.

### 1.7 Meal prep reminders (implemented)

Recipes can carry structured make-ahead steps, such as soaking dal and chole
overnight:

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_schedule_meal_prep` | `/api/objects/tasks` | Create tasks for one planned meal's prep steps |
| `grocy_list_tasks` | `GET /api/objects/tasks` | List open tasks, including linked prep reminders |
| `grocy_complete_task` | `POST /api/tasks/{id}/complete` | Mark a prep reminder done |

**Storage:** `recipes.userfields.prep` holds JSON
(`{"version":1,"steps":[{"label":...,"days_before":1,"note":...}]}`). The
`recipes.prep` text userfield definition is created automatically the first time
a recipe with prep steps is written. `days_before=1` means the task is due the
day before the meal; `0` means same day. Prep steps are metadata only and never
consume stock.

**Lifecycle:**

1. `grocy_create_meal_plan` (default `schedule_prep=true`) and
   `plan_week_meals` (default `schedule_prep=true`) create one Grocy task per
   prep step.
2. Tasks contain a hidden `[uhm:meal_plan:<id>:prep:<index>]` marker in their
   description. Re-running `grocy_schedule_meal_prep` skips existing tasks;
   `force=true` replaces them.
3. Changing a plan's day, type, recipe, or section reschedules linked tasks.
4. Deleting a plan removes linked tasks.
5. `grocy_log_meal` warns when the recipe has prep steps, because logging an
   already-eaten meal does not create or complete prep tasks.
6. `grocy_create_meal_plan` and `plan_week_meals` refuse a recipe whose prep
   lead time has already passed. `allow_past_prep=true` records the meal when
   the prep was done already and skips scheduling past-due tasks.
7. `grocy_list_recipes` and `grocy_find_recipe` show compact prep summaries;
   `grocy_list_feasible_recipes` filters by the meal date.

### 1.8 Meal logging (implemented)

| Tool | Purpose |
|---|---|
| `grocy_log_meal` | Record an eaten recipe or product, consume stock, add the shortfall, mark the plan done |

Behavior:

1. **Recipe path:** create a `done=0` meal-plan entry, wait for Grocy to create its
   `mealplan-shadow` recipe, consume available stock, add only the missing
   quantity to the shopping list, then set `done=1`.
2. **Product path:** consume available product stock, add the shortfall, create the
   meal-plan entry as `done=1`.
3. **Partial stock:** supported. Stock is consumed only up to what is available;
   the remainder goes to the shopping list.
4. **Missing recipe / no ingredient positions:** no changes by default. The client
   asks for ingredients and creates them first. `allow_placeholder=true` records a
   meal without ingredients only when explicitly requested.
5. **Missing ingredient product:** no changes; create the product first.
6. **Duplicate:** returns the existing same-day/section entry unless `force=true`.
7. **Preview:** `dry_run=true` writes nothing and reports required, available, and
   shortfall quantities.

### 1.9 Extras (phase 3, optional)

| Tool | Grocy endpoint | Purpose |
|---|---|---|
| `grocy_list_chores` / `grocy_execute_chore` | `/api/objects/chores`, `/api/chores/{id}/execute` | Household chores |

---

## 2. Firefly III tools

### 2.1 Accounts (read-only)

| Tool | Firefly endpoint | Purpose |
|---|---|---|
| `firefly_list_accounts` | `GET /api/v1/accounts` | All accounts (exists) |
| `firefly_get_account` | `GET /api/v1/accounts/{id}` | Account details + balance |

### 2.2 Transactions

| Tool | Firefly endpoint | Purpose |
|---|---|---|
| `firefly_list_transactions` | `GET /api/v1/transactions` | Filter by date/type |
| `firefly_create_withdrawal` | `POST /api/v1/transactions` | Expense (exists) |
| `firefly_create_deposit` | `POST /api/v1/transactions` | Implemented: income |
| `firefly_create_transfer` | `POST /api/v1/transactions` | Implemented: between accounts |
| `firefly_update_transaction` | `PUT /api/v1/transactions/{id}` | Planned: edit |
| `firefly_delete_transaction` | `DELETE /api/v1/transactions/{id}` | Planned: remove (explicit) |

**Create-withdrawal fields:** `source_account_id`, `amount`, `description`,
optional `currency_code` (defaults to the account's currency), `category_name`,
`date` (defaults to today), `destination_name` (merchant/expense account).

### 2.3 Categories and budgets

| Tool | Firefly endpoint | Purpose |
|---|---|---|
| `firefly_list_categories` | `GET /api/v1/categories` | Implemented: categories |
| `firefly_create_category` | `POST /api/v1/categories` | Implemented: add category |
| `firefly_find_by_external_id` | `GET /api/v1/transactions` | Implemented: look up an imported payment by reference |
| `firefly_list_budgets` | `GET /api/v1/budgets` | Planned: budgets |
| `firefly_get_budget_summary` | `GET /api/v1/budgets/{id}` | Planned: spend vs. limit |

---

## 3. Harmonized (composite) tools

These are the reason to have a *unified* server rather than three separate ones.

| Tool | Steps | Value | Status |
|---|---|---|---|
| `log_purchase` | Firefly withdrawal + optional Grocy stock add / shopping item | One action records spend and inventory movement | **Implemented** |
| `plan_week_meals` | Create meal plans + optionally add recipe ingredients to the shopping list | Weekly planning in one turn | **Implemented** |
| `shop_from_meal_plan` | Read meal plan → aggregate ingredients → add to shopping list | Plan → list without manual entry | Planned |
| `reconcile_grocery_spend` | Grocy purchase history vs Firefly "Groceries" category | Spot mismatches | Planned |
| `cook_recipe` | Fulfill recipe (consume stock) + optional note | Track consumption | Planned |
| `log_grocery_trip` | Firefly withdrawal + add stock for N products | Bulk restock in one call | Planned |
| `wardrobe_cost_report` | Wardrobe purchase price + wear count | Cost per wear and idle never-worn spend | **Implemented** |
| `log_clothing_purchase` | New Firefly withdrawal OR reuse an existing imported payment + photo-backed wardrobe item | One payment, one wardrobe item, durable retry protection | **Implemented** |
| `reconcile_wardrobe_spend` | Firefly "Clothing" spend vs wardrobe purchase prices | Spot untracked clothing spend | **Implemented** |

`log_purchase` behavior:
- `grocy_action`: `stock` (default), `shopping`, `both`, or `none`.
- `grocy_price` defaults to the Firefly `amount` (total spend) so Grocy's price
  history matches the transaction; pass an explicit value to override.
- `currency_code` defaults to the Firefly account's currency.
- Grocy failures are reported in the result without hiding the Firefly success.

`plan_week_meals` accepts weekday names (`monday`..`sunday`) or ISO dates, and
reports per-meal success/failure. `add_to_shopping_list=true` adds each recipe's
missing ingredients once per recipe. `schedule_prep=true` (the default) creates
Grocy tasks for each recipe's prep steps; use `false` to plan without reminders.

> Composite tools report per-step success/failure rather than failing atomically.

### 3.5 Invoice and statement pipelines (implemented)

Two supervised import paths share payment-matching logic:

| Area | Tools | Behaviour |
|---|---|---|
| Invoice ingestion | `invoice_preview`, `invoice_post`, `invoice_aliases`, `invoice_packs` | Parse a Blinkit invoice, map lines to Grocy products, add stock, and reuse an existing payment rather than posting twice |
| Bank statements | `statement_import`, `statement_review`, `statement_resolve`, `statement_status`, `statement_commit`, `statement_rollback`, `statement_rules` | Stage a statement PDF/CSV, require a decision for unresolved rows, validate balances and totals, then post or adopt matching transactions |

Safety rules:

- Previews write nothing. Posting requires an explicit confirmation.
- Failed arithmetic, missing balances, duplicate invoice identities, unmapped
  products, and ambiguous payment matches block the write.
- Invoice attempts are reserved before stock is written, so an uncertain outcome
  cannot be retried blindly.
- The two pipelines run sequentially and share local state. They do not provide
  a distributed lock or automatic rollback.

Full details: [docs/RECONCILIATION.md](docs/RECONCILIATION.md).

---

## 4. Rollout phases

### Phase 1 — MVP (implemented and live-tested)
- Grocy: `list_products`, `get_product`, `create_product`, `update_product`,
  `list_locations`, `list_quantity_units`, `list_product_groups`,
  `add_to_shopping_list`, `list_shopping_list`, `add_stock`, `get_stock`
- Firefly: `list_accounts`, `get_account`, `create_withdrawal`,
  `list_transactions`
- Composite: `log_purchase`, `connection_check`
- Tested against **Grocy 4.6.0** and **Firefly III 6.7.8**.

> Destructive tools (product/transaction deletes, clearing the shopping list)
> are intentionally not exposed yet; see the open questions below.

### Phase 2 — Planning, recipes, prep, and meal logging (implemented)
- Grocy: `list_meal_plans`, `create_meal_plan`, `update_meal_plan`,
  `delete_meal_plan`, `list_meal_plan_sections`, `list_recipes`,
  `find_recipe`, `list_feasible_recipes`, `find_product`, `get_recipe`,
  `create_recipe`, `update_recipe`, `add_recipe_ingredient`,
  `update_recipe_ingredient`, `remove_recipe_ingredient`,
  `create_quantity_unit`, `add_recipe_to_shopping_list`, `consume_recipe`,
  `consume_stock`, `inventory_stock`, `log_meal`, `schedule_meal_prep`,
  `list_tasks`, `complete_task`
- Recipe prep steps are stored in `recipes.userfields.prep`; planned meals get
  linked Grocy tasks (overnight soaking included), and plan changes/deletes
  keep those tasks in sync.
- Composite: `plan_week_meals` (per-meal CRUD is also available as separate tool
  calls)
- Firefly currency now defaults to the account's currency; transaction dates
  default to today; `destination_name` exposes the merchant/expense account.
- Meal logging uses Grocy's shadow recipe so per-meal servings, partial stock,
  shopping-list shortfall, and `done=1` stay consistent.
- Still pending from this phase: `add_shopping_note`, `remove_shopping_item`,
  `firefly_create_deposit`, `firefly_create_transfer`, `firefly_list_categories`,
  `shop_from_meal_plan`, `cook_recipe`.

### Phase 2.5 — Invoice and statement reconciliation (implemented)
- `mcp-invoices`: preview/post Blinkit invoices, product aliases, pack sizes
- `mcp-statements`: staged import, row resolution, balance validation, commit,
  rollback, and classification rules
- Shared payment matching prevents double-counting whether the bank statement or
  the invoice is imported first

### Phase 3 — Analytics & extras
- Grocy: chores
- Firefly: budgets, `update_transaction`
- Composite: `reconcile_grocery_spend`, `log_grocery_trip`

### Phase 4 — wardrowbe (started)
- Read-only `mcp-wardrowbe`: `wardrowbe_connection_check`, `list_items`, `get_item`,
  `wear_stats`, `list_item_types`, `analytics`
- Auth: `WARDROWBE_TOKEN`, or `WARDROWBE_EMAIL` on a `DEBUG=true` instance to
  mint/refresh a JWT through `/api/v1/auth/sync`
- Composite `wardrobe_cost_report`: cost per wear from `purchase_price` +
  `wear_count`, with never-worn items ranked separately
- Composite `reconcile_wardrobe_spend`: matches Firefly "Clothing"
  withdrawals to wardrobe purchases by amount and date
- Composite `log_clothing_purchase`: preview by default; new expense + photo
  upload + purchase metadata, or reuse an existing Firefly withdrawal/split
  after statement commit without posting money again. Local durable progress
  guards retries; `clothing_purchase_status` exposes partial/uncertain outcomes.
- Still planned: standalone wardrobe item CRUD, multi-item receipt allocation,
  and optional Grocy shopping-list integration for clothing.

---

## 5. Compatibility

### 5.1 MCP client compatibility

| Client class | Transport | Notes |
|---|---|---|
| Claude Desktop / Claude Code | stdio | Works as-is |
| Cursor, Cline, Continue, Zed, Windsurf | stdio | Works as-is |
| VS Code (Copilot MCP) | stdio | Works as-is |
| OpenCode | stdio | Works (config uses `environment`) |
| Remote / web clients | Streamable HTTP | **Not yet supported** — add an optional HTTP transport |

- FastMCP generates standard JSON Schema from Python type hints, so tool
  discovery is portable.
- Config key names differ per client (`env` vs `environment`), but the server
  only reads environment variables, so it is client-agnostic.
- **Recommendation:** keep stdio as default, add `MCP_TRANSPORT=stdio|http`
  plus `MCP_HOST`/`MCP_PORT` for Streamable HTTP.

### 5.2 Grocy compatibility

| Concern | Impact | Mitigation |
|---|---|---|
| Grocy 3.x vs 4.x | 4.x uses plural entity names (`products`, `locations`, …); 3.x used singular | Client tries the plural name first and falls back to singular on "not exposed"; tested with Grocy 4.6.0 |
| Shopping-list API | 4.x uses `/api/stock/shoppinglist/*`, not `/api/shoppinglist/*` | Client uses the 4.x routes; 3.x shopping-list writes are best-effort |
| Base URL forms | Users may include `/api`, a subpath, or a trailing slash | `normalize_grocy_base_url` strips a trailing `/api` and keeps the subpath |
| Subpath deployments | Base URL may include `/grocy` | Works if base URL includes the subpath |
| Self-signed TLS | `httpx` rejects unknown certs by default | Add `GROCY_VERIFY_SSL=false` or `GROCY_CA_BUNDLE` |
| API key scopes | Keys are permission-scoped per instance | Detect 403 and report which permission is missing |
| Response shapes | 4.x returns plain arrays; older versions use `_embedded.objects` | Normalize in each client method |
| Create responses | Grocy returns `{"created_object_id": "..."}` (a string), not the object | Client normalizes this shape |
| Locale / units | Quantities depend on instance config | Pass IDs and numeric amounts, never localized strings |
| Recipe prep userfields / tasks | `/api/userfields/{entity}/{id}` and `/api/tasks` are 4.x APIs; a definition may not exist yet | Create `recipes.prep` automatically; use Grocy 4.x for prep reminders |

### 5.3 Firefly III compatibility

| Concern | Impact | Mitigation |
|---|---|---|
| Firefly 5.x vs 6.x | API v1 is stable, but some fields evolve | Document tested versions; surface API errors verbatim; `/v1/about` reports the version |
| Base URL forms | Users may pass a root URL, `/api`, or `/api/v1` | `normalize_firefly_base_url` accepts all three and keeps any subpath |
| Self-signed TLS | Same `httpx` issue as Grocy | Add `FIREFLY_VERIFY_SSL=false` or `FIREFLY_CA_BUNDLE` |
| Transaction payload shape | API accepts single or grouped transactions across versions | Wrap writes in `{ "transactions": [ ... ] }` for broadest compatibility |
| Grouped fields | The grouped payload expects `source_id`, not `source_account_id` | Client sends `source_id`; `date` is required and defaults to today |
| JSON:API responses | Nested `data` / `attributes` / `relationships` | Extract `attributes` in client methods |
| Currency codes | Instances may use non-USD currencies | `currency_code` is omitted by default so Firefly uses the source account's currency; pass it explicitly only for foreign-currency transactions |
| Subpath / reverse proxy | Base URL may include a path | Works if base URL includes the subpath |

### 5.4 Multi-instance and secrets

- **Currently one Grocy + one Firefly per server process.** To use more than one
  instance, define one MCP server entry per instance with its own environment.
  Named profiles (e.g. `GROCY_PROFILE_HOME_*`) are not implemented.
- **Docker networking:** if the MCP server runs in a container, `localhost`
  refers to that container. Use the compose service name or
  `host.docker.internal` (Docker Desktop), or run the server on the host.
- **Reverse proxies:** forward `GROCY-API-KEY` / `Authorization` and keep the
  `/api` path. Interactive SSO/2FA is not supported.
- **Timezone:** Firefly transaction dates default to the MCP server's local
  date. Pass `date` explicitly or run the server in the household timezone.
- Secrets are read from environment variables; no secrets are written to disk
  by the server.
- The `connection_check` tool prints resolved URLs, service versions, and
  connectivity errors with 401/403/timeout hints.

### 5.5 Recommended compatibility additions

1. ~~TLS verify toggles / CA bundle paths for self-hosted setups.~~ Done.
2. ~~Base URL normalization for root, `/api`, and subpath forms.~~ Done.
3. ~~Resolved URL and version output in `connection_check`.~~ Done.
4. Optional Streamable HTTP transport.
5. Dockerfile + published image for one-command deployment.
6. Configurable timezone for Firefly date defaults.
7. Normalize Firefly transaction writes into the grouped `transactions` shape.
8. Permission-aware error messages for Grocy API keys.

---

## 6. Decisions and remaining questions

### Resolved
1. **Stock vs. shopping list on purchase:** `log_purchase` exposes
   `grocy_action` (`stock` default, `shopping`, `both`, `none`).
2. **Price tracking:** Grocy stock purchases carry the Firefly total spend by
   default (`grocy_price` overrides it). Firefly remains the source of truth for
   money; Grocy mirrors the price for stock-value/price-history purposes.
3. **Meal plan granularity:** both are supported — per-meal CRUD tools plus the
   `plan_week_meals` composite.
4. **Destructive tools:** `grocy_delete_meal_plan` is exposed because it is
   needed to fix planning mistakes. Product and transaction deletes remain
   hidden until explicitly approved.
5. **What “logged” means:** a meal-plan entry with `done=1`, plus stock
   consumption for the ingredients or product.
6. **Partial stock:** consume what is available; add only the shortfall to the
   shopping list; never silently skip the missing amount.
7. **Missing recipe or ingredient positions:** ask for ingredients by default.
   Create a placeholder recipe only with explicit `allow_placeholder=true`.
8. **Missing ingredient product:** do not auto-create. Resolve with
   `grocy_find_product`; create only with a complete product spec.
9. **Duplicate logging:** return the existing entry; require `force=true` for a
   genuine second meal.
10. **Per-meal recipe scaling:** solved by using Grocy's meal-plan shadow recipe,
    whose ingredient amounts reflect the meal's `recipe_servings`.
11. **Overnight prep:** recipes carry structured `prep_steps` (stored in
    `recipes.userfields.prep`); meal planning creates linked Grocy tasks due
    `days_before` the meal. Prep never changes stock. `grocy_log_meal` warns
    instead of silently creating retroactive prep tasks.
12. **Same-day feasibility:** recipe discovery includes prep summaries, and
    `grocy_list_feasible_recipes` filters recipes by lead time for a target
    date. Planning blocks past prep unless `allow_past_prep=true`.

### Still open
1. **Idempotency:** should composite tools accept a client-supplied
   `idempotency_key` to avoid duplicate Firefly transactions on retry? Firefly
   does not provide a native idempotency key, so this would require storing or
   querying a marker (e.g. `external_id`) before creating the transaction.
2. **Product/transaction deletes:** expose `grocy_delete_product`,
   `firefly_delete_transaction`, and `grocy_clear_shopping_list`, or keep them
   out of the surface?
3. **Week-level shopping aggregation:** `plan_week_meals` adds each recipe's
   base shortfall once per recipe; it does not yet aggregate overlapping
   ingredients across the week or apply per-meal `recipe_servings`. Decide
   whether that belongs in the composite or in a future `shop_from_meal_plan`
   tool.
