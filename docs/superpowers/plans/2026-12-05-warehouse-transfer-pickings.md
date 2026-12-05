# Warehouse Transfer Pickings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the packages selected on `/warehouses` into one confirmed, fully reserved Odoo stock picking per warehouse, without validating them.

**Architecture:** A Streamlit-independent transfer service owns request construction, preflight, idempotent execution and read-back verification. A thin Odoo gateway performs stock reads/writes. A small Streamlit renderer handles the review/confirmation gate and session-state cleanup; `warehouses.py` only wires it in.

**Tech Stack:** Python 3.12, Streamlit, `odoo_client` JSON-RPC, `unittest`, no new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-05-warehouse-transfer-pickings-design.md`

## Global Constraints

- One LGS/RDT package is one quant: never expand the selection to other quants.
- Single operator: no cross-session/cross-browser locking.
- Source is each selected quant's exact `location_id`; destination is the picking type's default destination.
- LGS = picking type `14`; RDT = picking type `38`. They share one authoritative mapping.
- Create at most one picking per warehouse and confirmation attempt, confirm and reserve it, and **never call `button_validate`**.
- Success means fully reserved (`assigned` on the verified Odoo 18 target) and exact package read-back. `confirmed` or partially reserved is not success.
- No new dependency, no Odoo addon, no network in unit tests.
- New UI copy is French. Tests run from `app/` with `python -m unittest discover tests`.

## Review Focus

- A quant reserved or changed after the review must block execution rather than transfer a different quantity.
- A retry after an ambiguous failure must adopt its own origin-matched picking, not treat it as a conflict or duplicate it.
- Several selected packages of the same product/source must produce one move with separate package-exact lines.
- An assigned picking with a missing/extra/wrong package line must not be reported as success.
- If LGS succeeds and RDT fails, only successful packages may be cleared from the selection.

Each case is pinned by a named test in the task that owns the behavior.

---

### Task 1: Shared warehouse mapping and write-ready package data

**Files:**
- Create: `app/services/warehouse_config.py`
- Modify: `app/utils/forecast_utils.py:161-168`
- Modify: `app/data_connectors/inventory_service.py:67-111`
- Test: `app/tests/test_warehouse_transfer_config.py`

**Interfaces:**
- Produces: `WAREHOUSE_PICKING_TYPES = {'LGS': 14, 'RDT': 38}` and `picking_type_ids() -> tuple[int, ...]`.
- Produces: package dicts from `extract_available_packages` now also contain `location_id: int`, `lot_id: int | None`, `product_uom_id: int | None`; all existing keys remain.
- Consumes: `get_ext_wh_transfers` uses `picking_type_ids()` instead of its local `[14, 38]`.

- [ ] **Step 1: Write the failing tests**

```python
class WarehouseConfigTest(unittest.TestCase):
    def test_shared_picking_type_mapping(self):
        self.assertEqual(WAREHOUSE_PICKING_TYPES, {'LGS': 14, 'RDT': 38})
        self.assertEqual(picking_type_ids(), (14, 38))

    def test_ext_wh_transfer_domain_uses_shared_mapping(self):
        api = RecordingApi()
        fu.get_ext_wh_transfers(api, dt.datetime(2026, 1, 1))
        domain = api.calls[0][1]
        self.assertIn(['picking_type_id', 'in', (14, 38)], domain)

class PackageWriteFieldsTest(unittest.TestCase):
    def test_package_keeps_ids_needed_for_stock_writes(self):
        # Reuse the existing mock quant shape: location 20, lot 301, UoM 1.
        package = extract_available_packages([QUANT])[0]
        self.assertEqual(package['location_id'], 20)
        self.assertEqual(package['lot_id'], 301)
        self.assertEqual(package['product_uom_id'], 1)
```

- [ ] **Step 2: Run tests and verify they fail**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_config -v`
Expected: FAIL because `warehouse_config` and the new keys do not exist.

- [ ] **Step 3: Implement the mapping and additive fields**

Create `warehouse_config.py` with the exact mapping above; `picking_type_ids()` returns `tuple(sorted(WAREHOUSE_PICKING_TYPES.values()))`. Import it in `forecast_utils.py`. In `extract_available_packages`, add `location_id` from `loc[0]`, `lot_id` from `lot[0]` when present else `None`, and `product_uom_id` from `uom[0]` when present else `None`.

- [ ] **Step 4: Run targeted and full tests**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_config tests.test_warehouses -v`
Then: `cd app && python -m unittest discover tests`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add app/services/warehouse_config.py app/utils/forecast_utils.py app/data_connectors/inventory_service.py app/tests/test_warehouse_transfer_config.py
git commit -m "feat(warehouses): share picking types and keep package write ids"
```

---

### Task 2: Transfer request model and preflight service

**Files:**
- Create: `app/services/warehouse_transfer_service.py`
- Test: `app/tests/test_warehouse_transfer_service.py`

**Interfaces:**
- Produces:

```python
ORIGIN_PREFIX = "order-assistant:warehouse"

@dataclass(frozen=True)
class TransferLine:
    quant_id: int
    product_id: int
    product_name: str
    package_id: int
    lot_id: int | None
    source_location_id: int
    quantity: float
    uom_id: int
    warehouse: str

@dataclass(frozen=True)
class WarehouseTransferRequest:
    warehouse: str
    picking_type_id: int
    lines: tuple[TransferLine, ...]
    request_token: str

    @property
    def origin(self) -> str: ...

@dataclass(frozen=True)
class WarehouseReview:
    warehouse: str
    picking_type_id: int
    destination_location_id: int | None
    destination_location_name: str | None
    source_location_ids: tuple[int, ...]
    source_summary: str
    package_count: int
    item_count: int
    total_quantity: float
    issues: tuple[str, ...] = ()
    recovery_picking_id: int | None = None

    @property
    def blocked(self) -> bool: ...

@dataclass(frozen=True)
class TransferResult:
    warehouse: str
    success: bool
    picking_id: int | None = None
    picking_name: str | None = None
    state: str | None = None
    error: str | None = None

class WarehouseTransferGateway(Protocol): ...  # read methods in this task

def build_transfer_requests(selected_packages: Mapping[int, Mapping], request_token: str) -> list[WarehouseTransferRequest]: ...

def common_source_location(location_ids: Sequence[int], locations: Mapping[int, Mapping]) -> int | None: ...

class WarehouseTransferService:
    def __init__(self, gateway: WarehouseTransferGateway): ...
    def preflight(self, requests: Sequence[WarehouseTransferRequest]) -> list[WarehouseReview]: ...
```

`WarehouseTransferRequest.origin` is `f"{ORIGIN_PREFIX}:{request_token}:{warehouse}"`. The gateway read methods return the shapes documented below.

- [ ] **Step 1: Write request-construction tests**

```python
def test_build_requests_groups_one_per_warehouse_and_is_deterministic(self):
    selected = {1002: pkg(1002, 'RDT'), 1001: pkg(1001, 'LGS'), 1003: pkg(1003, 'LGS')}
    requests = build_transfer_requests(selected, 'tok-1')
    self.assertEqual([r.warehouse for r in requests], ['LGS', 'RDT'])
    self.assertEqual([r.picking_type_id for r in requests], [14, 38])
    self.assertEqual([line.quant_id for line in requests[0].lines], [1001, 1003])
    self.assertEqual(requests[0].origin, 'order-assistant:warehouse:tok-1:LGS')
```

- [ ] **Step 2: Run request tests and verify failure**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_service -v`
Expected: FAIL on missing module/classes.

- [ ] **Step 3: Implement request construction**

`build_transfer_requests` groups by `warehouse`, validates required ids/positive quantities, sorts warehouses as `LGS`, `RDT` and lines by `(product_name, package_id, quant_id)`, and uses `WAREHOUSE_PICKING_TYPES`. Raise `ValueError` with a precise message for an unsupported warehouse or missing write field. `common_source_location` walks `location_id` parent links from `stock.location` and returns the deepest common ancestor; `None` when there is none.

- [ ] **Step 4: Add preflight tests with a fake gateway**

Fake gateway methods:

```python
def get_picking_type(self, picking_type_id): ...      # {'id': 14, 'default_location_dest_id': [93, 's/s/2_/Froid']}
def get_quants(self, quant_ids): ...                  # id/product/package/lot/location/quantity/reserved_quantity/available_quantity/UoM
def get_locations(self, location_ids): ...            # id/complete_name/location_id/usage
def find_active_package_transfers(self, package_ids, picking_type_ids): ...  # package_id/picking_id/origin
```

Pinned tests:

```python
def test_preflight_uses_quant_locations_and_picking_type_destination(self):
    review = service.preflight([request])[0]
    self.assertEqual(review.source_location_ids, (103,))
    self.assertEqual(review.destination_location_id, 93)
    self.assertEqual(review.destination_location_name, 's/s/2_/Froid')
    self.assertFalse(review.blocked)

def test_preflight_blocks_missing_destination_and_stale_quant(self):
    # Missing default_location_dest_id, changed quantity/reservation, missing quant,
    # wrong warehouse, and a package on another active transfer each produce an issue.
    self.assertTrue(review.blocked)
    self.assertIn('destination', ' '.join(review.issues).lower())

def test_preflight_exempts_own_origin_for_recovery(self):
    active = [{'package_id': 822, 'picking_id': [900, 'LGS/OUT/1'], 'origin': request.origin}]
    review = service.preflight([request])[0]
    self.assertEqual(review.recovery_picking_id, 900)
    self.assertFalse(review.blocked)

def test_common_source_location_uses_deepest_common_ancestor(self):
    locations = {
        103: {'location_id': [28, 'LGS/Stock']},
        104: {'location_id': [28, 'LGS/Stock']},
        28: {'location_id': False},
    }
    self.assertEqual(common_source_location([103, 104], locations), 28)
```

Also pin: a quant whose `available_quantity < selected quantity` is blocked; an active transfer with a different origin is a conflict; no valid common source blocks the warehouse.

- [ ] **Step 5: Implement preflight**

For each request, read picking type, quants, locations and active package transfers. Verify every selected quant still matches product/package/lot/source/UoM and has enough available quantity. Compare active package ids excluding `request.origin`; record the single own-origin active picking as `recovery_picking_id`. Resolve destination and source without writes. `blocked` is `bool(issues)`.

- [ ] **Step 6: Run targeted and full tests, then commit**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_service -v`
Then: `cd app && python -m unittest discover tests`
Expected: all PASS.

```bash
git add app/services/warehouse_transfer_service.py app/tests/test_warehouse_transfer_service.py
git commit -m "feat(warehouses): add transfer request model and preflight"
```

---

### Task 3: Odoo stock gateway adapter

**Files:**
- Create: `app/services/warehouse_transfer_odoo.py`
- Test: `app/tests/test_warehouse_transfer_odoo.py`

**Interfaces:**
- Produces: `OdooWarehouseGateway(odoo_cache)` implementing every method on `WarehouseTransferGateway`.
- Write methods:

```python
def find_pickings_by_origin(self, origin: str) -> list[dict]: ...
def create_picking(self, values: dict) -> int: ...
def create_moves(self, values: list[dict]) -> list[int]: ...
def create_move_lines(self, values: list[dict]) -> list[int]: ...
def confirm_picking(self, picking_id: int) -> None: ...
def assign_picking(self, picking_id: int) -> None: ...
def get_picking_snapshot(self, picking_id: int) -> dict: ...
```

- [ ] **Step 1: Write adapter tests with a recording fake API**

The fake implements `extract_from_odoo(model, domain, fields)` and `o_execute(model, method, params, context={})`.

```python
def test_create_moves_uses_one_create_per_record(self):
    gateway.create_moves([{'product_id': 1}, {'product_id': 2}])
    self.assertEqual(api.calls, [
        ('stock.move', 'create', [{'product_id': 1}]),
        ('stock.move', 'create', [{'product_id': 2}]),
    ])

def test_confirm_and_assign_use_standard_picking_methods(self):
    gateway.confirm_picking(900)
    gateway.assign_picking(900)
    self.assertEqual(api.calls, [
        ('stock.picking', 'action_confirm', [[900]]),
        ('stock.picking', 'action_assign', [[900]]),
    ])
    self.assertNotIn('button_validate', [c[1] for c in api.calls])

def test_quant_read_requests_reservation_fields(self):
    gateway.get_quants([8148])
    model, domain, fields = api.read_calls[0]
    self.assertEqual(model, 'stock.quant')
    self.assertIn('available_quantity', fields)
    self.assertIn('reserved_quantity', fields)

def test_active_package_transfers_excludes_done_and_cancelled(self):
    gateway.find_active_package_transfers([822], (14, 38))
    domain = api.read_calls[0][1]
    self.assertIn(['picking_id.state', 'not in', ['done', 'cancel']], domain)
    self.assertIn(['package_id', 'in', [822]], domain)
```

Also test that `get_picking_snapshot` returns `id`, `name`, `state`, `origin`, `location_id`, `location_dest_id`, `picking_type_id`, `moves` and `move_lines`, with package/result-package/lot/quantity/UoM/location fields on the lines.

- [ ] **Step 2: Run tests and verify failure**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_odoo -v`
Expected: FAIL on missing module.

- [ ] **Step 3: Implement the adapter**

Use `odoo_cache._api`. Reads go through `extract_from_odoo`; writes/method calls through `o_execute`:

- `create_picking`: `o_execute('stock.picking', 'create', [values])`, return `int(id)`.
- `create_moves` / `create_move_lines`: one `create` call per dict, return ids in input order.
- `confirm_picking`: `o_execute('stock.picking', 'action_confirm', [[id]])`.
- `assign_picking`: `o_execute('stock.picking', 'action_assign', [[id]])`.
- `find_active_package_transfers`: read active `stock.move.line` rows for the package ids and picking types, then read their pickings to attach `origin`; return one dict per row with `package_id`, `picking_id`, `origin`.
- `find_pickings_by_origin`: exact `origin` match with `id`, `name`, `state`, `origin`, `picking_type_id`, `location_id`, `location_dest_id`.
- `get_picking_snapshot`: read the picking, its moves and its move lines and return the documented aggregate shape. Move lines must include `move_id`, `product_id`, `package_id`, `result_package_id`, `lot_id`, `location_id`, `location_dest_id`, `quantity`, `product_uom_id`, `state`.

Do not use `button_validate` anywhere in this module.

- [ ] **Step 4: Run targeted and full tests, then commit**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_odoo -v`
Then: `cd app && python -m unittest discover tests`
Expected: all PASS.

```bash
git add app/services/warehouse_transfer_odoo.py app/tests/test_warehouse_transfer_odoo.py
git commit -m "feat(warehouses): add Odoo stock transfer gateway"
```

---

### Task 4: Idempotent execution and read-back verification

**Files:**
- Modify: `app/services/warehouse_transfer_service.py`
- Test: `app/tests/test_warehouse_transfer_service.py`

**Interfaces:**
- Produces: `WarehouseTransferService.execute(requests: Sequence[WarehouseTransferRequest]) -> list[TransferResult]`.
- Consumes: gateway write methods from Task 3 and `preflight()` from Task 2.

- [ ] **Step 1: Write execution tests**

Use an in-memory `FakeGateway` that records `create_picking`, `create_moves`, `create_move_lines`, `confirm_picking`, `assign_picking`, and returns a configurable `get_picking_snapshot`.

```python
def test_execute_creates_one_picking_per_warehouse_and_assigns(self):
    results = service.execute([lgs_request, rdt_request])
    self.assertTrue(all(r.success for r in results))
    self.assertEqual(gateway.created_pickings[0]['picking_type_id'], 14)
    self.assertEqual(gateway.created_pickings[1]['picking_type_id'], 38)
    self.assertEqual(gateway.assign_calls, [900, 901])
    self.assertNotIn('button_validate', gateway.methods)

def test_execute_groups_same_product_moves_but_keeps_package_lines(self):
    # Two LGS quants, same product/source/UoM, different packages.
    service.execute([request_with_two_packages])
    self.assertEqual(len(gateway.created_moves), 1)
    self.assertEqual(gateway.created_moves[0]['product_uom_qty'], 468.0)
    self.assertEqual(len(gateway.created_move_lines), 2)
    self.assertEqual({l['package_id'] for l in gateway.created_move_lines}, {822, 859})

def test_move_line_uses_exact_quant_and_preserves_package(self):
    line = gateway.created_move_lines[0]
    self.assertEqual(line['quant_id'], 8148)
    self.assertEqual(line['location_id'], 103)
    self.assertEqual(line['location_dest_id'], 93)
    self.assertEqual(line['package_id'], 822)
    self.assertEqual(line['result_package_id'], 822)
    self.assertEqual(line['quantity'], 216.0)
    self.assertEqual(line['product_uom_id'], 1)

def test_stale_quant_fails_preflight_without_writes(self):
    gateway.quant_available = 0
    result = service.execute([request])[0]
    self.assertFalse(result.success)
    self.assertEqual(gateway.create_picking_calls, [])

def test_execute_recovers_own_assigned_picking_without_duplicate(self):
    gateway.existing_by_origin = [snapshot(state='assigned', matching=True)]
    result = service.execute([request])[0]
    self.assertTrue(result.success)
    self.assertEqual(gateway.create_picking_calls, [])

def test_execute_resumes_after_confirm_without_recreating_picking(self):
    gateway.existing_by_origin = [snapshot(state='confirmed', moves=True, lines=False)]
    result = service.execute([request])[0]
    self.assertTrue(result.success)
    self.assertEqual(gateway.create_picking_calls, [])
    self.assertTrue(gateway.created_move_lines)

def test_wrong_or_missing_line_in_readback_is_not_success(self):
    gateway.snapshot_override = snapshot(state='assigned', matching=False)
    self.assertFalse(service.execute([request])[0].success)

def test_partial_failure_is_reported_per_warehouse(self):
    gateway.fail_create_for = 'LGS'
    results = service.execute([lgs_request, rdt_request])
    self.assertEqual([r.success for r in results], [False, True])
    self.assertIsNotNone(results[1].picking_id)
```

Also pin: a `confirmed`/partially-reserved read-back is a failure; an existing own `done`/`cancel` picking requires review and is not reused.

- [ ] **Step 2: Run tests and verify failure**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_service -v`
Expected: FAIL because `execute` is not implemented.

- [ ] **Step 3: Implement execution and recovery**

`execute` first calls `preflight`. A blocked review becomes a failure result without writes. Otherwise, per request:

1. Search `request.origin`. Zero matches means create; one active match means recover; more than one is an error. A `done`/`cancel` match is not reused.
2. For a new picking, create the header with `picking_type_id`, common `location_id`, destination `location_dest_id`, and `origin`.
3. Group lines by `(product_id, source_location_id, uom_id)` into `stock.move` values with `name=product_name`, summed `product_uom_qty`, `product_uom=uom_id`, exact source/destination, `picking_id`, `procure_method='make_to_stock'`. Create them and zip returned ids to groups in insertion order.
4. Call `confirm_picking`.
5. Create one `stock.move.line` per selected line with `move_id`, `picking_id`, `quant_id`, `product_id`, `quantity`, `product_uom_id`, exact source/destination, `package_id`, `result_package_id=package_id`, and `lot_id` (`False` when absent).
6. Call `assign_picking`.
7. Read back and require state `assigned`; require the same package id set, exact package/lot/UoM/source/destination and quantities. Any extra, missing or mismatched line fails.

Recovery of an own active picking must not recreate an existing header, move or line set. Create only missing moves/lines; if existing lines do not match the request, stop with an error rather than modifying them. If the pick was already assigned and matches, return success. If confirm/assign was interrupted, resume the missing steps. Any created picking id is included in the result even when a later step raises.

- [ ] **Step 4: Run targeted and full tests, then commit**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_service -v`
Then: `cd app && python -m unittest discover tests`
Expected: all PASS.

```bash
git add app/services/warehouse_transfer_service.py app/tests/test_warehouse_transfer_service.py
git commit -m "feat(warehouses): execute and verify transfer pickings"
```

---

### Task 5: Review/confirmation UI state and renderer

**Files:**
- Create: `app/tools/warehouse_transfer_ui.py`
- Test: `app/tests/test_warehouse_transfer_ui.py`

**Interfaces:**
- Produces:

```python
def selection_fingerprint(selected_packages: Mapping[int, Mapping]) -> str: ...

def render_warehouse_transfer_workflow(
    selected_packages: dict[int, dict],
    service: WarehouseTransferService,
    state: MutableMapping,
) -> None: ...
```

- State keys: `warehouse_transfer_token`, `warehouse_transfer_review`, `warehouse_transfer_results`, `warehouse_transfer_executing`.
- Review value: `{'fingerprint', 'token', 'requests', 'reviews'}`. Results are `list[TransferResult]`.
- `selected_packages` is mutated in place; in the page it is the same object as `state['selected_packages']`.

- [ ] **Step 1: Write UI-state tests with a fake Streamlit module and service**

Patch `warehouse_transfer_ui.st` and inject a plain dict as `state`. Buttons return a configurable `{label: bool}` mapping; `st.rerun()` is a no-op.

```python
def test_prepare_only_preflights_and_does_not_execute(self):
    ui.render_warehouse_transfer_workflow(selected, service, state)
    self.assertTrue(service.preflight_called)
    self.assertFalse(service.execute_called)
    self.assertIn('warehouse_transfer_review', state)

def test_selection_change_invalidates_previous_review(self):
    state['warehouse_transfer_review'] = {'fingerprint': 'old', ...}
    ui.render_warehouse_transfer_workflow(selected, service, state)
    self.assertNotIn('warehouse_transfer_review', state)

def test_confirm_uses_reviewed_requests_and_clears_successes(self):
    state[...] = review_for(selected)
    buttons['Confirmer et créer les transferts'] = True
    ui.render_warehouse_transfer_workflow(selected, service, state)
    self.assertEqual(service.executed_requests, review['requests'])
    self.assertNotIn(successful_quant_id, state['selected_packages'])

def test_partial_success_keeps_failed_packages_and_token(self):
    results = [success_lgs, failure_rdt]
    # LGS quant is removed; RDT quant and warehouse_transfer_token remain.

def test_success_invalidates_transfer_and_package_caches(self):
    state['ext_wh_transfers'] = [...]
    state['available_pkgs_1001'] = [...]
    # after success both keys are gone; result list remains for display.

def test_results_still_render_when_selection_is_empty(self):
    state['warehouse_transfer_results'] = [success_result]
    ui.render_warehouse_transfer_workflow({}, service, state)
    self.assertTrue(any('LGS/OUT' in str(call) for call in st.success_calls))
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_ui -v`
Expected: FAIL on missing module.

- [ ] **Step 3: Implement the renderer**

- `selection_fingerprint` hashes a deterministic JSON representation of sorted quant ids and their write-relevant values.
- “Préparer les transferts” builds requests with the current token, calls `preflight`, and stores the review. It never calls `execute`.
- If the current fingerprint differs from the stored review, discard the review before rendering; generate a fresh token when preparing a materially changed selection.
- Render warehouse, picking type, package/item counts, total quantity, source summary, and destination name. Show issues inline. Disable confirmation when any review is blocked.
- “Confirmer et créer les transferts” executes only the stored `requests`, sets the executing flag around the call, stores results, and removes only lines belonging to successful results from `selected_packages`.
- On success, also remove `ext_wh_transfers` and every `available_pkgs_*` key. Keep the token on failures/ambiguous outcomes so the same selection can recover; discard it after an unambiguous all-success result.
- Results render independently of the current selection so they survive the post-write `st.rerun()`. Provide a dismiss action that clears them.
- Unexpected exceptions become an error message and leave the selection/token intact.

- [ ] **Step 4: Run targeted and full tests, then commit**

Run: `cd app && python -m unittest tests.test_warehouse_transfer_ui -v`
Then: `cd app && python -m unittest discover tests`
Expected: all PASS.

```bash
git add app/tools/warehouse_transfer_ui.py app/tests/test_warehouse_transfer_ui.py
git commit -m "feat(warehouses): add transfer review and confirmation UI"
```

---

### Task 6: Wire the page and update documentation

**Files:**
- Modify: `app/tools/warehouses.py` (imports and bottom-of-page wiring)
- Modify: `docs/pages.md`
- Modify: `docs/architecture.md`

**Interfaces:**
- Consumes: `OdooWarehouseGateway(odoo_cache)`, `WarehouseTransferService(gateway)`, `render_warehouse_transfer_workflow(selected, service, st.session_state)`.

- [ ] **Step 1: Wire the page**

At the bottom of `warehouses.py`, after the existing selection recap and outside the `if st.session_state.get("selected_packages")` block, add a “Transferts Odoo” section that builds the gateway/service from `init_odoo_cache()` and calls `render_warehouse_transfer_workflow(...)`. It must render stored results even after a successful transfer has emptied the selection. Do not put business logic in the page.

- [ ] **Step 2: Compile-check the page**

Run: `cd app && python -m py_compile tools/warehouses.py tools/warehouse_transfer_ui.py`
Expected: no output, exit code 0.

- [ ] **Step 3: Update docs**

In `docs/pages.md`, extend **Ext. Warehouses** with the two-step flow, exact quant source, picking-type destination, one-picking-per-warehouse behavior, full reservation without validation, recovery behavior, and single-operator/single-quant assumptions. In `docs/architecture.md`, add the new service/gateway modules and the Odoo write path to the warehouse data-flow description.

- [ ] **Step 4: Run the full suite**

Run: `cd app && python -m unittest discover tests`
Expected: all tests PASS, including the existing 55.

- [ ] **Step 5: Commit**

```bash
git add app/tools/warehouses.py docs/pages.md docs/architecture.md
git commit -m "feat(warehouses): create reserved transfer pickings from the page"
```

---

## Manual smoke test (requires user approval; never validate the picking)

1. Choose one low-risk LGS or RDT package with zero reservation.
2. Click **Préparer les transferts** and verify the source and destination (`s/s/2_/Froid` on the current target) in the review.
3. Confirm creation and inspect the created picking in Odoo.
4. Verify it is `assigned`/Ready, has the expected package and `result_package_id`, uses the exact quant location on the move line, and is not done.
5. Return to `/warehouses`, verify the package is gone from the selection/cache, and press prepare again: it must not offer to transfer that package again.

If the browser UI cannot be exercised in this environment, state that explicitly and perform only the user-approved Odoo smoke test with the same checks.
