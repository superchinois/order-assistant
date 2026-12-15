# External-warehouse stock browser — design

Date: 2026-12-09
Status: awaiting approval
Size: project (new data connector + page panel + tests + docs)

## Intent and why

The `/warehouses` page can only offer items that appear in its sales-driven
table. That table is seeded by `SalesService.get_sales_and_trends()`, which only
keeps items **sold in the last 7 days**; items with no sales in that window have
no `7d`/`day_cover` and never reach the page. As a result, the operator cannot
select or transfer:

- brand-new items that have stock in LGS/RDT but have never sold,
- items that sold before but not last week (seasonal, slow movers).

Measured on the production database on 2026-12-09: 397 packaged quants in
LGS/RDT across 48 products. 38 are visible today; 10 are invisible, of which 6
never sold at all (`323036`, `323138`, `323140`, `323330`, `324033`, `324081`).
All 48 already pass the report's supplier whitelist and FRAIS/SURGELES filter,
so the 7-day sales window is the only blocker.

Everything downstream of the item table is already sales-agnostic:
`InventoryService.get_orderable_packages(variant_id=...)` works for any variant,
`st.session_state["selected_packages"]` is keyed by `quant_id`, and preflight /
execution never look at sales. The only missing piece is **a way to find and
select a product that is not in the sales table**.

## Goals

1. Let the operator find any product that has packaged stock in LGS or RDT —
   sold or not, sold long ago, or never sold — and open its package list.
2. Reuse the existing selection → preflight → transfer path unchanged
   (`selected_packages`, `WarehouseTransferService`, results rendering,
   package recap, cache invalidation after writes).
3. Keep the browse usable at 200+ products: one server-side-filtered Odoo read,
   one search field, one supplier/name table, no per-item RPC until an item is
   selected.
4. Work without generating the Excel report (the browse panel is not gated by
   `report_data_`).
5. Leave the existing coverage report, its supplier summary, its Excel export
   and the sales chart untouched.

## Non-goals

- No change to `get_sales_and_trends`, trend metrics, `day_cover`, the supplier
  summary, the projection strategies or the Excel contents.
- No coverage/`day_cover`/sales chart for unsold items in this iteration.
- No purchase-order creation, no ordering *into* the external warehouses, no
  supplier ordering changes.
- No support for `BAD` or other warehouses (the mapping stays `LGS`/`RDT`).
- No server-side pagination or Odoo-side search: the full external-stock list is
  small (397 rows / 48 products today, ~1 600 rows at 200 products) and is
  filtered client-side.
- No change to the transfer write path (`action_confirm`, line reconciliation,
  verification).

## Anti-goals

- The browse panel must not make the page noticeably slower: no company-wide
  quant scan, no per-item RPC to render the table.
- Two item pickers must never render two package editors (duplicate widget
  keys, confusing edits). Exactly one active item per run.
- No silent transfer of a different package/quantity: the package list remains
  the single source of truth and keeps excluding packages already in transit.
- No regression of the existing report flow, its tests, or the transfer tests.

## Constraints

- Streamlit 1.60, `st.dataframe(..., on_select="rerun")` for row selection,
  `st.session_state` for caches — same idioms as the current page.
- The browse read must be filtered server-side on
  `location_id.complete_name` (`=like "LGS%"` / `=like "RDT%"` — no slash after
  the prefix, since RDT locations are named `RDT_F/...`), plus
  `package_id != False` and `quantity > 0`. Measured: 397 rows, ~280 ms; the
  unfiltered company-wide variant is 2 331 rows / 264 products / ~1.1 s and must
  not be used.
- Supplier/category/code come from the already-cached Odoo masterdata
  (`InventoryService.get_masterdata()`), merged on template id — no extra RPC.
- Package list for one product can be large (median 2, p90 24, max 109 packages
  today): the existing editor is kept, and a lot filter/collapse is desirable
  but optional.

## Approaches considered

**A. Dedicated stock-browser panel (chosen).** One panel listing every product
with packaged LGS/RDT stock, built from a single server-side-filtered quant
read, with a text search and a warehouse filter; row selection feeds the
existing package editor. Independent of the sales table.
Trades: one more page control (a mode switch) and a small page-load cost
(~300 ms, cached); in exchange discovery works for any item and stays cheap at
200+ products.

**B. Inject zero-sales rows into the existing trend table.** Extend
`get_sales_and_trends` to include items with external stock, giving them zero
sales (`day_cover` = `inf`/`NaN`). Rejected: it pollutes the supplier summary,
the `day_cover < 12` filter and the Excel report; `0/0` coverage needs special
cases everywhere; it makes a sales report into a mixed report; the Mongo
aggregation would have to run for every stocked item just to produce zeros.

**C. Search-only lookup by code.** A text box that resolves a product code to a
variant and loads its packages. Rejected as the primary mechanism: it requires
knowing the code in advance and gives no overview of what is sitting in the
external warehouses. Kept implicitly as part of A's search field.

## Design (the chosen how)

### Data layer — `app/data_connectors/inventory_service.py`

Additive, no change to existing functions:

- `InventoryService.get_external_warehouse_packages()` — reads packaged quants
  in LGS/RDT (domain above) and returns the same package dicts as
  `get_orderable_packages` (via `extract_available_packages`), i.e. `quant_id`,
  `warehouse`, `package_id`, `package_name`, `lot_id`, `lot_name`, `quantity`,
  `uom`, `product_id`, `product_name`, `location_id`, `location_name`,
  `product_uom_id`.
- `summarize_external_warehouse_products(packages, catalog)` (pure) — groups by
  `product_id` into one row per variant:
  `variant_id`, `tmpl_id`, `product_name`, `itemcode`, `supplier`, `categorie`,
  `package_count`, `lot_count`, `qty_lgs`, `qty_rdt`, `total_quantity`.
- `compute_s2_stock(squants, template_of)` (pure) + `InventoryService.get_s2_stock(variant_ids)`
  — S2 stock **per template**, using the coverage report's definition: quants at
  an `s/s/2_` location count, negative quantities in internal warehouse `1` are
  zeroed, unresolvable variants are ignored. One targeted `stock.quant` read for
  the listed variants (`product_id in [...]` and `location_id.complete_name =like
  "s/s/2_%"`), no company-wide scan; verified read-only against the report's `s2`
  for all 48 stocked variants (0 mismatches).
  `catalog` is a `{template_id: {itemcode, supplier, categorie}}` map built from
  `get_masterdata()` (measured: 0.04 s for 3 234 active templates, no RPC — the
  Odoo cache is process-wide, so it is built on session start and stored in
  `st.session_state`; no cross-session cache is needed). A variant without a
  catalog entry is still listed with blank supplier/code. Deterministic order:
  supplier, then `itemcode`, then `product_name`.
- **Unresolved variants must not be dropped or crash.** `product.template` is
  cached with Odoo's default `active_test`, so archived products are absent
  (measured: 3 234 active vs 3 281 total). A packaged quant of an archived
  product would make `variants.by_id(variant_id)` return `None`. The template
  lookup is guarded; such a row is kept, named from the quant's
  `product_id[1]`, with blank `itemcode`/`supplier`/`categorie`, and remains
  searchable and transferable (leftover seasonal stock is exactly the case this
  feature serves). Dropping it would hide physical stock.
- `filter_external_warehouse_products(rows, search, warehouses)` (pure) — trims
  and lowercases `search`; keeps rows whose `itemcode` or `product_name`
  contains it; keeps rows whose `warehouse` quantities are positive for at least
  one selected warehouse (`LGS`, `RDT`, or both). Empty search / empty
  `warehouses` → no rows for the latter, all rows for the former.

The variant → template mapping uses `odoo_cache.variants.by_id(variant_id)['id']`
(same helper `InventoryService.get_variant` already uses).

### Page — `app/tools/warehouses.py`

Below the existing "Générer le rapport" / download block, add a mode selector:

```text
📦 Warehouses orders
[ Générer le rapport Excel ]      [ Télécharger le rapport (.xlsx) ] [ 08:12:03 ]

Article à transférer :  (•) Stock entrepôt externe   ( ) Rapport de couverture
```

- Mode **Stock entrepôt externe** (default): renders the browse panel and works
  without `report_data_`:
  - caption: "Tous les articles avec des colis en LGS/RDT, y compris ceux sans
    ventes."
  - `st.text_input` search (code or name) + warehouse selector (`LGS`, `RDT`,
    both — checkbox/segmented control left to the builder).
  - `st.dataframe(rows, on_select="rerun", selection_mode="single-row",
    key="browse_wh", hide_index=True)` with columns: Article (name), Code,
    Fournisseur, Catégorie, Stock S2, Colis, Lots, Qté LGS, Qté RDT.
    `Stock S2` is the template-level S2 stock (blank when the product is
    archived/unresolvable); the table is rendered with `reindex(columns=...)` so
    a session holding rows cached before a column was added renders blank
    instead of raising.
  - selecting a row opens the **package editor** for that variant below the
    table. The open item is pinned in `st.session_state` by `variant_id` and the
    package section header repeats the item code + name, so the operator always
    sees which item the packages belong to.
  - **Pinning rule (important):** only a *selection change* changes the open
    item. Typing in the search box, changing the warehouse filter or sorting the
    view must never re-target it, and the open item stays open even when it no
    longer matches the current filter. The builder must ensure the dataframe
    widget does not resolve a stale row index against a newly filtered frame
    (e.g. key the widget on the filter signature, or track the last resolved
    selection). This protects the anti-goal: `selected_packages` feeds a real
    Odoo picking, so the package list must never change under the operator's
    hands. An explicit "Fermer" action clears the open item.
- Mode **Rapport de couverture**: the current flow, unchanged (supplier summary
  → trends table → cutoff radio → sales chart → package editor), still gated on
  `report_data_`.
- The mode radio guarantees only one picker is rendered per run, so exactly one
  `editor_pkgs_{variant_id}` widget exists. No selection-precedence logic.
- The package-selection block (fetch/cache `available_pkgs_*`, in-transit banner,
  `st.data_editor` of packages, sync into `selected_packages`) is extracted into
  one helper inside the page module, used by both modes. The sales chart stays
  in report mode only.
- The package recap ("🛒 Récapitulatif des colis sélectionnés") and the transfer
  workflow at the bottom are unchanged and render in both modes.

### Caching and invalidation

- `ext_wh_browse` — the summarized rows (list of dicts), plus `ext_wh_catalog`
  for the `{template_id: {...}}` map. Fetched once, reused across reruns.
- Refresh control: a `🔄 Rafraîchir` button next to the search box (same idiom
  as the Forecast page) clears `ext_wh_browse`, `ext_wh_catalog`,
  `ext_wh_transfers` and `available_pkgs_*` and reruns, so a long session that
  never generates the report can still get fresh Odoo stock. Documented
  staleness: within one session the counts are a snapshot; the package list and
  the transfer preflight are the authoritative check before writing.
- Invalidated in the same places as the existing external-warehouse caches:
  - when "Générer le rapport Excel" is clicked, and
  - after any transfer write attempt (`_invalidate_transfer_caches` in
    `tools/warehouse_transfer_ui.py`, which already clears `ext_wh_transfers`
    and `available_pkgs_*`).
- `available_pkgs_{variant_id}` keeps its current per-item read and
  `ext_wh_transfers` exclusion; the browse summary does **not** subtract
  in-transit packages. Counts are labelled "Colis en stock" / "Qté en stock"
  (physical), and the existing 🚚 in-transit banner explains any difference when
  the package list opens. This avoids a `get_ext_wh_transfers` call (~1.3 s
  measured) on every page view.

### Tests

- `app/tests/test_warehouse_browse.py` (pure, no Streamlit):
  - summarize: one row per variant; package/lot counts; qty split by warehouse;
    unknown/other-warehouse packages ignored; item without catalog entry listed
    with blanks; variant whose template is absent from the Odoo cache (archived
    product) listed with blanks and no exception; never-sold item present (no
    sales input exists); deterministic order; empty input → empty output.
  - filter: code and name substring, case-insensitive; empty search keeps all;
    warehouse filter keeps only rows with positive qty in that warehouse.
  - open-item resolution (pure helper): a selection change opens that variant; a
    filter/sort change does not re-target the pinned item; an explicit close
    clears it.
- Extend `app/tests/test_warehouses.py` or the new module for the
  `catalog` builder from `get_masterdata()` (dict comprehension, dedup by
  template).
- Existing suite must stay green (`python -m unittest discover tests`, 101 tests
  today).
- Page wiring is a thin shell over these pure functions; a fake-Streamlit smoke
  test is optional (follow `tests/test_suppliers_sync_page.py` if done).

### Documentation

`docs/pages.md` (Ext. Warehouses): add the mode selector, the "all external
stock incl. unsold items" panel, the physical-stock vs transferable-now
distinction, cache invalidation, and the fact that the coverage report is
unchanged. `docs/architecture.md` if the new data-flow path warrants a line.

## Left to the builder

- Exact widget for the warehouse filter (checkbox vs segmented control) and the
  column labels/widths/formatting.
- Whether the package list gets a lot filter/collapse for the 109-package case
  in this iteration or a follow-up.
- Names of the new functions/columns (behaviour above is fixed).
- Whether the search is accent-insensitive (nice-to-have; names are mostly
  uppercase ASCII).
- Placement/wording of the mode selector and captions (French UI copy).
- Whether to add a fake-Streamlit smoke test for the page shell.
- Verify in a browser that client-side column sorting of `st.dataframe` keeps
  `selection.rows` relative to the data passed to the widget (Streamlit's data
  grid normally reports original row indices). If it reports the sorted view,
  fall back to resolving the open item by a stable per-row key (e.g. a
  `st.data_editor` "Ouvrir" checkbox column, like the existing package table)
  instead of a positional index.

## Decisions taken during review

- **Open item is pinned by `variant_id`**, never by row position; filter, sort
  and search changes cannot re-target it. Closing is explicit. Rationale: the
  package list feeds a real Odoo picking, so a silent item switch is
  unacceptable.
- **Unresolved (archived/orphaned) variants are listed, not dropped**, with the
  name from the quant and blank code/supplier. Rationale: the panel's job is to
  expose all transferable physical stock; today 0 of the 48 stocked variants are
  archived, so this is a safety net. *Business call the partner may override:*
  say so if archived products must stay hidden.
- **A `🔄 Rafraîchir` control is added** rather than trusting session-lifetime
  caches, because browse mode is the default and no longer requires the report
  click that used to refresh things.
- **Masterdata stays session-scoped** (measured 0.04 s, no RPC); no cross-session
  cache is introduced.
