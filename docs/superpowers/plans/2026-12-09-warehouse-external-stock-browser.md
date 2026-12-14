# External-Warehouse Stock Browser Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the operator find and transfer any product with packaged stock in LGS/RDT — including items with no sales in the last 7 days — without going through the sales-driven report.

**Architecture:** One new server-side-filtered `stock.quant` read aggregates external stock into one row per variant; a new Streamlit-independent helper module owns the pure filtering/state helpers and the two page panels (browse table, package editor); `tools/warehouses.py` only wires a mode switch, the browse panel and the existing package editor. The selection → preflight → transfer path is untouched.

**Tech Stack:** Python 3.12 (app container), Streamlit 1.60, pandas, `unittest`, no new dependency.

**Spec:** `docs/superpowers/specs/2026-12-09-warehouse-external-stock-browser-design.md`

## Global Constraints

- Quant read domain (server-side, exact): `[['quantity','>',0], ['package_id','!=',False], '|', ['location_id.complete_name','=like','LGS%'], ['location_id.complete_name','=like','RDT%']]` (no slash after the prefix: RDT locations are named `RDT_F/...`, so `RDT/%` returns nothing for RDT). Never read company-wide quants.
- Warehouse classification keeps the existing rule: a location whose display name starts with `LGS` / `RDT` belongs to that warehouse (`RDT_F/...` → `RDT`). Reuse `extract_available_packages`.
- Supplier / code / category come from `InventoryService.get_masterdata()` merged on template id. No extra Odoo RPC. Unresolvable (archived/orphaned) variants are listed with blanks, never dropped, never raised.
- The browse panel must work with no `report_data_` in session state; the coverage report, Excel export and sales chart are unchanged.
- Exactly one package editor renders per run; the open item is pinned by `variant_id` and only a selection change re-targets it.
- Cache keys `ext_wh_browse` and `ext_wh_catalog` are invalidated together with `ext_wh_transfers` and `available_pkgs_*` (report generation, `Rafraîchir`, and after any transfer write attempt).
- New UI copy is French. No `button_validate`, no change to `WarehouseTransferService` or `verify_snapshot`.
- Tests run headless, no network, from the `app/` directory.

**Test command (host lacks pandas; the app image has the deps):**

```bash
docker run --rm --entrypoint python \
  -v "$PWD/app:/app:z" -w /app order-assistant-mystreamlit \
  -m unittest tests.<module> -v
```

## Review Focus

- Packaged stock of an archived/orphaned product (absent from the Odoo cache) → row listed with blank code/supplier, no exception (Task 1).
- Search/filter change while an item is open → the open item is not re-targeted (Task 2).
- All of an item's packages already in transit → row still listed, package list empty with the 🚚 banner (Task 3).
- RDT locations are named `RDT_F/...` → still classified `RDT` (Task 1).
- No external stock at all (or empty filter) → empty table, page still renders (Task 1 + Task 4).

---

### Task 1: External-warehouse stock read, catalog, summary and filter

**Files:**
- Modify: `app/data_connectors/inventory_service.py` (append after `extract_available_packages`, ~line 111; add method to `InventoryService`, ~line 200)
- Create: `app/tests/test_warehouse_browse.py`

**Interfaces:**
- Produces (module level, `app/data_connectors/inventory_service.py`):
  - `build_ext_wh_catalog(masterdata: pd.DataFrame) -> dict[int, dict]` — keyed by `itemid`; values `{'itemcode': str, 'supplier': str, 'categorie': str}` with `NaN` → `''`.
  - `summarize_external_warehouse_products(packages: Sequence[Mapping], catalog: Mapping[int, Mapping], template_of: Callable[[int], int | None] | None = None) -> list[dict]` — one row per variant with keys `variant_id, product_name, itemcode, supplier, categorie, package_count, lot_count, qty_lgs, qty_rdt, total_quantity`; order: supplier (**blank last**), `itemcode`, `product_name`.
  - `filter_external_warehouse_products(rows: Sequence[Mapping], search: str = '', warehouses: Sequence[str] = ('LGS', 'RDT')) -> list[dict]` — trim + lowercase `search`, match on `itemcode` or `product_name`; keep rows with positive qty in at least one selected warehouse; empty `warehouses` → `[]`.
  - `InventoryService.get_external_warehouse_packages(self) -> list[dict]` — the quant read with the global domain, returned through `extract_available_packages(squants)`.
- Consumes: `extract_available_packages`, `InventoryService.odoo_api` (existing).

- [ ] **Step 1: Write the failing data-layer tests**

Create `app/tests/test_warehouse_browse.py` with the package/row fixtures and these tests:

```python
import unittest

import pandas as pd

from data_connectors.inventory_service import (
    InventoryService,
    build_ext_wh_catalog,
    filter_external_warehouse_products,
    summarize_external_warehouse_products,
)


def package(quant_id, product_id, warehouse, package_id, lot_id, quantity,
            product_name='[323045] FRITE 517', location_id=28):
    return {
        'quant_id': quant_id, 'product_id': product_id, 'warehouse': warehouse,
        'package_id': package_id, 'package_name': f'PACK-{package_id}',
        'lot_id': lot_id, 'lot_name': f'LOT-{lot_id}' if lot_id else '',
        'quantity': quantity, 'uom': 'kg', 'product_uom_id': 1,
        'product_name': product_name, 'location_id': location_id,
        'location_name': f'{warehouse}/Stock',
    }


CATALOG = {900: {'itemcode': '323045', 'supplier': 'FRANSA', 'categorie': 'SURGELES'}}

PACKAGES = [
    package(1, 500, 'LGS', 501, 301, 216.0),
    package(2, 500, 'LGS', 502, 301, 216.0),
    package(3, 500, 'RDT', 503, 302, 10.0),
    package(4, 600, 'RDT', 504, None, 5.0, product_name='[324070] FILET DE POULET'),
    package(5, 500, 'BAD', 505, 303, 99.0),
]


def template_of(variant_id):
    return 900 if variant_id == 500 else None


class ExtWhCatalogTest(unittest.TestCase):
    def test_catalog_is_keyed_by_template_id_with_blank_fallbacks(self):
        masterdata = pd.DataFrame([
            {'itemid': 900, 'itemcode': '323045', 'supplier': 'FRANSA', 'categorie': 'SURGELES'},
            {'itemid': 901, 'itemcode': '324070', 'supplier': float('nan'), 'categorie': 'SURGELES'},
        ])
        catalog = build_ext_wh_catalog(masterdata)
        self.assertEqual(catalog[900], {'itemcode': '323045', 'supplier': 'FRANSA',
                                        'categorie': 'SURGELES'})
        self.assertEqual(catalog[901], {'itemcode': '324070', 'supplier': '',
                                        'categorie': 'SURGELES'})


class SummarizeExtWhTest(unittest.TestCase):
    def test_one_row_per_variant_with_warehouse_split_and_counts(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        self.assertEqual([r['variant_id'] for r in rows], [500, 600])
        lgs = rows[0]
        self.assertEqual(lgs['product_name'], '[323045] FRITE 517')
        self.assertEqual(lgs['itemcode'], '323045')
        self.assertEqual(lgs['supplier'], 'FRANSA')
        self.assertEqual(lgs['categorie'], 'SURGELES')
        self.assertEqual(lgs['package_count'], 3)
        self.assertEqual(lgs['lot_count'], 2)
        self.assertEqual(lgs['qty_lgs'], 432.0)
        self.assertEqual(lgs['qty_rdt'], 10.0)
        self.assertEqual(lgs['total_quantity'], 442.0)

    def test_variant_whose_template_is_unknown_is_kept_with_blanks(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        unknown = rows[1]
        self.assertEqual(unknown['product_name'], '[324070] FILET DE POULET')
        self.assertEqual(unknown['itemcode'], '')
        self.assertEqual(unknown['supplier'], '')
        self.assertEqual(unknown['categorie'], '')
        self.assertEqual(unknown['lot_count'], 0)
        self.assertEqual(unknown['qty_lgs'], 0.0)
        self.assertEqual(unknown['qty_rdt'], 5.0)

    def test_other_warehouses_are_ignored(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        self.assertEqual(sum(r['package_count'] for r in rows), 4)
        self.assertEqual(rows[0]['total_quantity'], 442.0)

    def test_empty_package_list(self):
        self.assertEqual(summarize_external_warehouse_products([], CATALOG, template_of=template_of), [])

    def test_template_of_defaults_to_no_join(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG)
        self.assertEqual(rows[0]['itemcode'], '')


class FilterExtWhTest(unittest.TestCase):
    def setUp(self):
        self.rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)

    def test_search_matches_code_or_name_case_insensitively(self):
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, 'frite')], [500])
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, ' 324070 ')], [600])

    def test_warehouse_filter_keeps_rows_with_stock_in_that_warehouse(self):
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, '', ('LGS',))], [500])
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, '', ('RDT',))], [500, 600])

    def test_no_warehouse_selected_keeps_nothing(self):
        self.assertEqual(filter_external_warehouse_products(self.rows, '', ()), [])

    def test_empty_search_keeps_everything(self):
        self.assertEqual(len(filter_external_warehouse_products(self.rows, '')), 2)


class RecordingApi:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def extract_from_odoo(self, model, domain, fields):
        self.calls.append((model, domain, fields))
        return self.rows


class FakeCache:
    def __init__(self, rows):
        self._api = RecordingApi(rows)


class GetExternalWarehousePackagesTest(unittest.TestCase):
    def test_domain_is_server_side_filtered_on_warehouse_locations(self):
        rows = [{'id': 1, 'product_id': [500, '[323045] FRITE 517'],
                 'package_id': [501, 'PACK-501'], 'lot_id': [301, 'LOT-301'],
                 'location_id': [28, 'LGS/Stock'], 'quantity': 216.0,
                 'product_uom_id': [1, 'kg']}]
        service = InventoryService(FakeCache(rows))
        packages = service.get_external_warehouse_packages()
        model, domain, fields = service.odoo_api.calls[0]
        self.assertEqual(model, 'stock.quant')
        self.assertEqual(domain, [
            ['quantity', '>', 0],
            ['package_id', '!=', False],
            '|',
            ['location_id.complete_name', '=like', 'LGS%'],
            ['location_id.complete_name', '=like', 'RDT%'],
        ])
        for field in ('location_id', 'package_id', 'lot_id', 'product_uom_id'):
            self.assertIn(field, fields)
        self.assertEqual(packages[0]['warehouse'], 'LGS')
        self.assertEqual(packages[0]['quant_id'], 1)

    def test_rdt_f_location_is_classified_as_rdt(self):
        rows = [{'id': 2, 'product_id': [500, 'P'], 'package_id': [502, 'PACK-502'],
                 'lot_id': False, 'location_id': [44, 'RDT_F/Stock'], 'quantity': 5.0,
                 'product_uom_id': [1, 'kg']}]
        service = InventoryService(FakeCache(rows))
        self.assertEqual(service.get_external_warehouse_packages()[0]['warehouse'], 'RDT')


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker run --rm --entrypoint python -v "$PWD/app:/app:z" -w /app order-assistant-mystreamlit -m unittest tests.test_warehouse_browse -v`
Expected: FAIL — `ImportError: cannot import name 'build_ext_wh_catalog'`.

- [ ] **Step 3: Implement the catalog, summary and filter**

In `app/data_connectors/inventory_service.py`:

- `build_ext_wh_catalog`: iterate `masterdata.to_dict('records')`; `itemcode`/`supplier`/`categorie` via `value if isinstance(value, str) else ''` (handles `NaN`/`None`). Add `from typing import Callable, Mapping, Sequence` to the module imports.
- `summarize_external_warehouse_products`: skip packages whose `warehouse` is not in `('LGS', 'RDT')`; group by `product_id`; `package_count` = number of packages; `lot_count` = distinct non-`None` `lot_id`; sum `quantity` into `qty_lgs`/`qty_rdt`; `total_quantity` = both. For the join: iterate `masterdata.to_dict('records')` in `build_ext_wh_catalog`; in `summarize`, when `template_of` is given, resolve it inside `try/except Exception` → `None` on any error (an archived/orphaned product must never raise), then `catalog.get(template_id) or {}`. Ordering key `(supplier or '\uffff', itemcode, product_name)` so blanks sort last.
- `filter_external_warehouse_products`: normalize `search` with `.strip().lower()`; keep a row when `search` is empty or in `itemcode.lower()`/`product_name.lower()`; keep it when any `w in warehouses` has `qty_lgs`/`qty_rdt` > 0 (`{'LGS': qty_lgs, 'RDT': qty_rdt}`); `warehouses` empty → `[]`.

- [ ] **Step 4: Run the data tests to verify they pass**

Run: `... -m unittest tests.test_warehouse_browse -v`
Expected: all `ExtWhCatalogTest`, `SummarizeExtWhTest`, `FilterExtWhTest` PASS; the two `GetExternalWarehousePackagesTest` still FAIL with `AttributeError: 'InventoryService' object has no attribute 'get_external_warehouse_packages'`.

- [ ] **Step 5: Implement `InventoryService.get_external_warehouse_packages`**

Read with `self.odoo_api.extract_from_odoo("stock.quant", domain, sq_fields)` using the same `sq_fields` list as `get_orderable_packages`, the global-constraint domain, then `return extract_available_packages(squants)`.

- [ ] **Step 6: Run the data tests and the full suite**

Run: `... -m unittest tests.test_warehouse_browse -v` → PASS.
Run: `... -m unittest discover tests` → all PASS (baseline is 101 tests on `main`-derived branches; no existing test changes).

- [ ] **Step 7: Commit**

```bash
git add app/data_connectors/inventory_service.py app/tests/test_warehouse_browse.py
git commit -m "feat(warehouses): read and summarize external warehouse stock"
```

---

### Task 2: Browse panel, open-item helpers and per-item package loading

**Files:**
- Create: `app/tools/warehouse_browse.py`
- Test: `app/tests/test_warehouse_browse.py` (append)

**Interfaces:**
- Produces (all in `app/tools/warehouse_browse.py`):
  - `filter_signature(search: str, warehouses: Sequence[str]) -> str` — `sha1(f"{search.strip().lower()}|{','.join(sorted(warehouses))}")[:8]`.
  - `open_item_from_selection(selected_rows: Sequence[int], rows: Sequence[Mapping]) -> Mapping | None` — first row if the index is in range, else `None`.
  - `load_item_packages(variant_id: int, inventory_service, transfers_provider: Callable[[], Sequence[Mapping]], state: MutableMapping) -> tuple[list[dict], dict]` — caches transfers under `state["ext_wh_transfers"]`, caches packages under `state[f"available_pkgs_{variant_id}"]`, excludes in-transit package ids, returns `(packages, get_variant_transfer_summary(transfers, variant_id))`.
  - `render_browse_panel(rows: Sequence[Mapping], state: MutableMapping, on_refresh: Callable[[], None]) -> Mapping | None` — Renders the search box, the warehouse filter, a `✖ Fermer l'article` action, a `🔄 Rafraîchir` action and the table. **Pins the open item in `state["wh_browse_item"]`** (variant id) when the table selection changes, resolves it back against the full `rows` list, and returns that row (or `None`). A filter/search change never alters or closes the pinned item. Refresh click → `on_refresh()` then `None`. Close click → `state.pop("wh_browse_item")` then `None`.
- Consumes: Task 1's `filter_external_warehouse_products`, plus `get_transferred_package_ids` / `get_variant_transfer_summary` from `data_connectors.inventory_service`.

- [ ] **Step 1: Write the failing helper tests (no Streamlit)**

Append to `app/tests/test_warehouse_browse.py`:

```python
from tools.warehouse_browse import (
    filter_signature,
    load_item_packages,
    open_item_from_selection,
)


class SignatureTest(unittest.TestCase):
    def test_signature_is_stable_trimmed_and_order_insensitive(self):
        self.assertEqual(filter_signature('Frite ', ['RDT', 'LGS']),
                         filter_signature('frite', ['LGS', 'RDT']))
        self.assertNotEqual(filter_signature('frite', ['LGS', 'RDT']),
                            filter_signature('filt', ['LGS', 'RDT']))


class OpenItemTest(unittest.TestCase):
    ROWS = [{'variant_id': 500}, {'variant_id': 600}]

    def test_returns_the_selected_row(self):
        self.assertEqual(open_item_from_selection([1], self.ROWS), self.ROWS[1])

    def test_no_or_out_of_range_selection_returns_none(self):
        self.assertIsNone(open_item_from_selection([], self.ROWS))
        self.assertIsNone(open_item_from_selection([5], self.ROWS))


class LoadItemPackagesTest(unittest.TestCase):
    class Service:
        def __init__(self, calls):
            self.calls = calls

        def get_orderable_packages(self, variant_id=None, excluded_package_ids=None):
            self.calls.append((variant_id, excluded_package_ids))
            return [{'quant_id': 7, 'package_id': 501}]

    def test_caches_packages_and_transfers_and_excludes_in_transit(self):
        state = {'selected_packages': {}}
        calls = []
        transfers = [{'package_id': [501, 'PACK'], 'product_id': [500, 'P'], 'quantity': 10.0}]
        packages, summary = load_item_packages(
            500, self.Service(calls), lambda: transfers, state)
        self.assertEqual(calls, [(500, {501})])
        self.assertEqual(packages, [{'quant_id': 7, 'package_id': 501}])
        self.assertEqual(summary, {'package_count': 1, 'total_quantity': 10.0})
        self.assertIn('available_pkgs_500', state)
        self.assertEqual(state['ext_wh_transfers'], transfers)

        packages2, _ = load_item_packages(
            500, self.Service(calls), lambda: self.fail('transfers must be cached'), state)
        self.assertEqual(packages2, packages)
        self.assertEqual(len(calls), 1)
```

- [ ] **Step 2: Run to verify they fail**

Run: `... -m unittest tests.test_warehouse_browse -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'tools.warehouse_browse'`.

- [ ] **Step 3: Implement the three helpers**

`load_item_packages` logic: `if "ext_wh_transfers" not in state: state["ext_wh_transfers"] = list(transfers_provider())`; `active = state["ext_wh_transfers"]`; `key = f"available_pkgs_{variant_id}"`; `if key not in state: state[key] = inventory_service.get_orderable_packages(variant_id=variant_id, excluded_package_ids=get_transferred_package_ids(active))`; return the cached list and `get_variant_transfer_summary(active, variant_id)`.

- [ ] **Step 4: Run to verify they pass**
Run: `... -m unittest tests.test_warehouse_browse -v` → PASS.

- [ ] **Step 5: Write the failing panel test (fake Streamlit)**

Append to `app/tests/test_warehouse_browse.py`. Copy the fake-module pattern from `app/tests/test_warehouse_transfer_ui.py` (`setUpClass` builds `types.ModuleType('streamlit')`, patches `sys.modules`, imports the module). The fake needs: `text_input` (configurable value), `multiselect` (configurable value), `columns(n)` → list of `contextlib.nullcontext()`, `button` (returns from a dict), `caption`, `dataframe` (records `(data, kwargs)` and returns an object whose `.selection == {'rows': configured_indices}`), `rerun`.

```python
class BrowsePanelTest(unittest.TestCase):
    # setUpClass: fake streamlit as described; self.ui = tools.warehouse_browse

    ROWS = [
        {'variant_id': 500, 'product_name': '[323045] FRITE 517', 'itemcode': '323045',
         'supplier': 'FRANSA', 'categorie': 'SURGELES', 'package_count': 3,
         'lot_count': 2, 'qty_lgs': 432.0, 'qty_rdt': 10.0, 'total_quantity': 442.0},
        {'variant_id': 600, 'product_name': '[324070] FILET DE POULET', 'itemcode': '324070',
         'supplier': '', 'categorie': '', 'package_count': 1, 'lot_count': 0,
         'qty_lgs': 0.0, 'qty_rdt': 5.0, 'total_quantity': 5.0},
    ]

    def test_renders_the_filtered_table_and_returns_the_opened_row(self):
        self.fake.text_input_value = 'frite'
        self.fake.multiselect_value = ['LGS']
        self.fake.selection = [0]
        opened = self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertEqual(opened['variant_id'], 500)
        self.assertEqual(self.state['wh_browse_item'], 500)
        data, kwargs = self.fake.dataframe_calls[-1]
        self.assertEqual(len(data), 1)
        self.assertTrue(kwargs['key'].startswith('browse_wh_'))
        self.assertEqual(kwargs['selection_mode'], 'single-row')
        self.assertEqual(kwargs['on_select'], 'rerun')

    def test_table_key_changes_with_the_filter_so_a_stale_row_index_cannot_retarget(self):
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        first_key = self.fake.dataframe_calls[-1][1]['key']
        self.fake.text_input_value = 'frite'
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        second_key = self.fake.dataframe_calls[-1][1]['key']
        self.assertNotEqual(first_key, second_key)

    def test_open_item_survives_a_filter_that_no_longer_matches_it(self):
        self.fake.selection = [1]  # variant 600
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.fake.selection = []
        self.fake.text_input_value = 'frite'  # only variant 500 matches now
        opened = self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertEqual(opened['variant_id'], 600)

    def test_close_action_clears_the_open_item(self):
        self.state['wh_browse_item'] = 500
        self.fake.button_returns["✖ Fermer l'article"] = True
        self.assertIsNone(self.ui.render_browse_panel(
            self.ROWS, self.state, on_refresh=lambda: None))
        self.assertNotIn('wh_browse_item', self.state)

    def test_no_selection_opens_nothing(self):
        self.fake.selection = []
        self.assertIsNone(self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None))

    def test_empty_filter_shows_an_info_and_an_empty_table(self):
        self.fake.text_input_value = 'zzz'
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertTrue(any('Aucun article' in str(c) for c in self.fake.info_calls))
        data, _kwargs = self.fake.dataframe_calls[-1]
        self.assertEqual(len(data), 0)

    def test_refresh_click_calls_the_callback_and_skips_the_table(self):
        called = []
        self.fake.button_returns['🔄 Rafraîchir'] = True
        self.assertIsNone(self.ui.render_browse_panel(
            self.ROWS, self.state, on_refresh=lambda: called.append(True)))
        self.assertEqual(called, [True])
        self.assertEqual(self.fake.dataframe_calls, [])
```

- [ ] **Step 6: Run to verify the panel test fails**
Run: `... -m unittest tests.test_warehouse_browse -v` → FAIL (`AttributeError: module ... has no attribute 'render_browse_panel'`).

- [ ] **Step 7: Implement `render_browse_panel`**

Order: refresh (`🔄 Rafraîchir`) and close (`✖ Fermer l'article`) buttons on the right → search (`st.text_input("Rechercher (code ou nom)", key="browse_search")`) → warehouse selector (`st.multiselect("Entrepôt", ['LGS', 'RDT'], default=['LGS', 'RDT'], key="browse_wh_filter")`) → `filtered = filter_external_warehouse_products(rows, search, warehouses)` → `st.caption(f"{len(filtered)} article(s) · {sum(r['package_count'] for r in filtered)} colis")` → `st.dataframe(display_df, key=f"browse_wh_{filter_signature(search, warehouses)}", on_select="rerun", selection_mode="single-row", hide_index=True)`.

Pin logic: `selected = open_item_from_selection(event.selection["rows"], filtered)`; `if selected: state["wh_browse_item"] = selected["variant_id"]`; then resolve `state.get("wh_browse_item")` against **`rows`** (the unfiltered list) and return that row. Button precedence: refresh → `on_refresh(); return None`; close → `state.pop("wh_browse_item", None); return None` (both checked before the table). `display_df` selects `product_name, itemcode, supplier, categorie, package_count, lot_count, qty_lgs, qty_rdt, total_quantity` renamed to Article, Code, Fournisseur, Catégorie, Colis, Lots, Qté LGS, Qté RDT, Qté totale; when `filtered` is empty use `pd.DataFrame(columns=[...])` so the header still renders, and show `st.info("Aucun article avec du stock en entrepôt externe pour ce filtre.")`.

- [ ] **Step 8: Run the tests and the full suite**

Run: `... -m unittest tests.test_warehouse_browse -v` → PASS.
Run: `... -m unittest discover tests` → PASS.

- [ ] **Step 9: Commit**

```bash
git add app/tools/warehouse_browse.py app/tests/test_warehouse_browse.py
git commit -m "feat(warehouses): add external stock browse panel"
```

---

### Task 3: Shared package editor (`render_item_packages`)

**Files:**
- Modify: `app/tools/warehouse_browse.py` (add function)
- Test: `app/tests/test_warehouse_browse.py` (append)

**Interfaces:**
- Produces: `render_item_packages(variant_id: int, item_name: str, available_packages: Sequence[Mapping], transfer_summary: Mapping, state: MutableMapping) -> None` — renders the subheader `📦 Colis disponibles en entrepôts externes (LGS / RDT) - {item_name}`, the three 🚚 in-transit banner branches, the `Sélectionné` data editor (columns `warehouse/package_name/lot_name/quantity/uom/location_name` renamed to French, `key=f"editor_pkgs_{variant_id}"`, `disabled` = all but `Sélectionné`), and syncs `state["selected_packages"]` keyed by `quant_id`. Empty list → `st.info('Aucun colis identifié disponible pour cet article dans LGS ou RDT.')` and return.
- Consumes: `st`, `pandas`, Task 2's module (same file). Behaviour is a verbatim move of `app/tools/warehouses.py:216-284`, with `st.session_state` replaced by `state`.

- [ ] **Step 1: Write the failing tests**

Append (extend the fake module from Task 2 with `subheader`, `info`, `data_editor`; `data_editor` applies a configurable transform to the frame it receives and records the call):

```python
class ItemPackagesTest(unittest.TestCase):
    PKG = {'quant_id': 1, 'warehouse': 'LGS', 'package_id': 501, 'package_name': 'PACK-501',
           'lot_id': 301, 'lot_name': 'LOT-301', 'quantity': 216.0, 'uom': 'kg',
           'product_id': 500, 'product_name': '[323045] FRITE 517',
           'location_id': 28, 'location_name': 'LGS/Stock', 'product_uom_id': 1}

    def test_selecting_a_package_adds_it_to_selected_packages(self):
        self.fake.editor_transform = lambda df: df.assign(Sélectionné=df['Colis'] == 'PACK-501')
        self.ui.render_item_packages(500, '[323045] FRITE 517', [self.PKG],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertIn(1, self.state['selected_packages'])
        self.assertEqual(self.state['selected_packages'][1]['package_id'], 501)
        self.assertEqual(self.fake.editor_kwargs['key'], 'editor_pkgs_500')

    def test_deselecting_removes_the_package(self):
        self.state['selected_packages'][1] = self.PKG
        self.fake.editor_transform = lambda df: df.assign(Sélectionné=False)
        self.ui.render_item_packages(500, 'X', [self.PKG],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertNotIn(1, self.state['selected_packages'])

    def test_empty_package_list_shows_info(self):
        self.ui.render_item_packages(500, 'X', [],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertTrue(any('Aucun colis' in str(c) for c in self.fake.info_calls))
        self.assertEqual(self.fake.editor_calls, [])

    def test_in_transit_banner_is_rendered(self):
        self.ui.render_item_packages(500, 'X', [],
                                     {'package_count': 2, 'total_quantity': 15.0}, self.state)
        self.assertTrue(any('En cours de transfert' in str(c) for c in self.fake.info_calls))
```

- [ ] **Step 2: Run to verify they fail**
Run: `... -m unittest tests.test_warehouse_browse -v` → FAIL (`has no attribute 'render_item_packages'`).

- [ ] **Step 3: Implement `render_item_packages`** as the verbatim move described in Interfaces.

- [ ] **Step 4: Run to verify they pass**
Run: `... -m unittest tests.test_warehouse_browse -v` → PASS.

- [ ] **Step 5: Commit**

```bash
git add app/tools/warehouse_browse.py app/tests/test_warehouse_browse.py
git commit -m "feat(warehouses): extract the shared package editor"
```

---

### Task 4: Page wiring, cache invalidation, page smoke test and docs

**Files:**
- Modify: `app/tools/warehouses.py` (imports ~line 10-20; insert after line 78; guard line 80; replace lines 216-284; `elif` line 285)
- Modify: `app/tools/warehouse_transfer_ui.py:42-46`
- Create: `app/tests/test_warehouses_page.py`
- Modify: `docs/pages.md` (Ext. Warehouses section, ~line 148)

**Interfaces:**
- Consumes: Task 1's `build_ext_wh_catalog`, `summarize_external_warehouse_products`; Task 2's `load_item_packages`/`render_browse_panel`; Task 3's `render_item_packages`.
- Produces: page constants `BROWSE_MODE = "Stock entrepôt externe"`, `REPORT_MODE = "Rapport de couverture"`.

- [ ] **Step 1: Write the failing page smoke test**

Create `app/tests/test_warehouses_page.py` following `app/tests/test_suppliers_sync_page.py`: patch the real `streamlit` attributes (`set_page_config`, `title`, `write`, `radio`, `button`, `download_button`, `columns`, `caption`, `text_input`, `multiselect`, `dataframe`, `info`, `rerun`, `session_state={}`), patch `utils.config_utils.init_odoo_cache` to a `SimpleNamespace(_api=object(), variants=FakeVariants())` **before** importing, and patch on the class `InventoryService.get_masterdata` (a small DataFrame) / `InventoryService.get_external_warehouse_packages` (one package dict).

```python
def test_browse_mode_renders_the_stock_table_without_report_data(self):
    self._load()  # imports tools.warehouses with radio -> BROWSE_MODE
    keys = [kwargs['key'] for _data, kwargs in self.st.dataframe_calls if 'key' in kwargs]
    self.assertTrue(any(k.startswith('browse_wh_') for k in keys))
    infos = [str(c[0]) for c in self.st.info_calls]
    self.assertFalse(any('Sélectionnez un ou plusieurs fournisseurs' in i for i in infos))

def test_report_mode_without_report_data_keeps_the_existing_info(self):
    self.st.radio_value = 'Rapport de couverture'
    self._load()
    infos = [str(c[0]) for c in self.st.info_calls]
    self.assertTrue(any('Sélectionnez un ou plusieurs fournisseurs' in i for i in infos))
    self.assertFalse(any(k.startswith('browse_wh_') for _d, kwargs in self.st.dataframe_calls
                         for k in [kwargs.get('key', '')]))
```

`_load()` must `sys.modules.pop('tools.warehouses', None)` first (re-import per test); `setUp` starts the patchers before every `_load()` and `addCleanup`s them.

- [ ] **Step 2: Run the page test to verify it fails**
Run: `... -m unittest tests.test_warehouses_page -v`
Expected: FAIL — no `browse_wh_` dataframe key (the page has no mode selector yet).

- [ ] **Step 3: Wire the page**

- Imports: add `from tools.warehouse_browse import (load_item_packages, render_browse_panel, render_item_packages)` and `from data_connectors.inventory_service import (..., build_ext_wh_catalog, summarize_external_warehouse_products)`; drop `get_transferred_package_ids`/`get_variant_transfer_summary` from the import if no longer used directly.
- Define `BROWSE_MODE = "Stock entrepôt externe"` and `REPORT_MODE = "Rapport de couverture"` at module level.
- After the download block, insert the mode radio: `st.radio("Article à transférer :", [BROWSE_MODE, REPORT_MODE], index=0, horizontal=True, key="wh_picker_mode")` → `wh_mode`.
- Browse branch (before line 80), working with no `report_data_`:
  - `odoo_cache_browse = init_odoo_cache()`
  - `if "ext_wh_browse" not in st.session_state:` build `catalog = build_ext_wh_catalog(InventoryService(odoo_cache_browse).get_masterdata())`, `packages = InventoryService(odoo_cache_browse).get_external_warehouse_packages()`, store `ext_wh_catalog` and `ext_wh_browse = summarize_external_warehouse_products(packages, catalog, template_of=lambda vid: (odoo_cache_browse.variants.by_id(vid) or {}).get('id'))`.
  - `_refresh_browse()` pops `ext_wh_browse`, `ext_wh_catalog`, `ext_wh_transfers`, `wh_browse_item`, every `available_pkgs_*`, then `st.rerun()`.
  - `opened = render_browse_panel(st.session_state["ext_wh_browse"], st.session_state, on_refresh=_refresh_browse)`
  - if `opened`: `packages, summary = load_item_packages(int(opened["variant_id"]), InventoryService(odoo_cache_browse), lambda: fu.get_ext_wh_transfers(odoo_cache_browse._api, dt.datetime(dt.date.today().year, 1, 1)), st.session_state)` then `render_item_packages(int(opened["variant_id"]), opened["product_name"], packages, summary, st.session_state)`.
- Report branch: change line 80 to `if wh_mode == REPORT_MODE and "report_data_" in st.session_state:` and line 285 to `elif wh_mode == REPORT_MODE:`; replace lines 216-284 with `packages, summary = load_item_packages(variant_id, InventoryService(odoo_cache), lambda: fu.get_ext_wh_transfers(odoo_cache._api, dt.datetime(dt.date.today().year, 1, 1)), st.session_state)` + `render_item_packages(variant_id, itemname, packages, summary, st.session_state)`. The sales chart above it stays untouched.
- Report button (line 49 block): also pop `ext_wh_browse` and `ext_wh_catalog`.
- `_invalidate_transfer_caches` (`warehouse_transfer_ui.py:42`): also `state.pop("ext_wh_browse", None)` and `state.pop("ext_wh_catalog", None)`.

- [ ] **Step 4: Run the page test and the full suite**
Run: `... -m unittest tests.test_warehouses_page -v` → PASS.
Run: `... -m unittest discover tests` → all PASS.

- [ ] **Step 5: Compile-check**
Run: `docker run --rm --entrypoint python -v "$PWD/app:/app:z" -w /app order-assistant-mystreamlit -m py_compile tools/warehouses.py tools/warehouse_browse.py services/warehouse_transfer_service.py`
Expected: exit 0, no output.

- [ ] **Step 6: Docs**

In `docs/pages.md` Ext. Warehouses: document the mode selector (`Stock entrepôt externe` default vs `Rapport de couverture`), that the browse table lists **all** products with packaged LGS/RDT stock including never-sold items, the search/warehouse filter, the `🔄 Rafraîchir` control, the physical-stock (in-transit excluded only in the package list) semantics, the pinned open item and its `✖ Fermer l'article` action, and that `ext_wh_browse`/`ext_wh_catalog` are invalidated with the other warehouse caches. Keep the existing coverage/Excel description.

- [ ] **Step 7: Commit**

```bash
git add app/tools/warehouses.py app/tools/warehouse_transfer_ui.py app/tests/test_warehouses_page.py docs/pages.md
git commit -m "feat(warehouses): browse and transfer unsold external stock"
```

---

## Manual smoke test (after the suite is green)

1. Rebuild/redeploy the app image so the container runs the new code.
2. Open `/warehouses`, stay in **Stock entrepôt externe**. One of the never-sold items (`323036`, `323138`, `323140`, `323330`, `324033`, `324081`) must be findable by code, its package list must match Odoo, and it must preflight without blockers.
3. Select **one** package as a low-risk test, confirm, and check in Odoo: one picking for its warehouse, exactly one line for that package with `result_package_id` set, state Ready (`assigned`), no duplicate lines. Do not validate.
