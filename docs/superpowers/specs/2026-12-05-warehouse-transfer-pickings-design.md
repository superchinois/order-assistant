# Warehouse transfer pickings — design

Date: 2026-12-05
Status: awaiting approval
Size: project (new service, page workflow, tests, documentation)

## Intent and why

The `/warehouses` page already lets the operator decide which external-warehouse
packages to bring back to SIS. Today that decision has to be recreated manually in
Odoo. The feature closes that gap: from the selected packages, create **one stock
picking per external warehouse**, with the exact selected packages, then confirm
and reserve those pickings without validating them.

The operator remains in control: the page shows the resolved routes and asks for an
explicit confirmation before any Odoo write, and final stock validation stays in
Odoo.

## Current state

- `app/tools/warehouses.py` selects whole packaged quants from LGS/RDT and stores
  them in `st.session_state["selected_packages"]`, keyed by `quant_id`.
- The page already displays a per-warehouse recap and excludes packages appearing
  on active transfers. It is otherwise report-only.
- `app/utils/forecast_utils.py::get_ext_wh_transfers` identifies transfer picking
  types `14` (LGS) and `38` (RDT), but those ids are not yet shared configuration.
- `app/data_connectors/inventory_service.py::extract_available_packages` currently
  keeps display names and quantities, not the location/lot/UoM ids needed to write
  stock moves.
- `code_snippets/odoo-inventory.py` is only an experiment. It creates a picking and
  a `stock.move.line` directly, without a proper move, confirmation, reservation,
  rollback/error handling, or duplicate protection. It is not the implementation
  to extend.
- The approved external-write pattern must be testable headlessly, without a
  Streamlit import and without network access.

## Goals

1. Group selected packages by warehouse and create **one picking for LGS and one
   for RDT**, only when that warehouse has selected packages.
2. Use each selected quant's exact `location_id` as the source for its move/line.
3. Resolve the destination from the picking type's default destination in Odoo;
   do not hard-code a destination location id in Python.
4. Preserve package identity, lot, product, quantity and UoM in the created
   transfer.
5. Confirm and reserve each picking (`action_confirm` / `action_assign` or the
   target version's equivalent), but **never validate it**.
6. Add a preflight and explicit confirmation gate before any write.
7. Make retries and double submissions recover an existing picking rather than
   create a duplicate.
8. Report success/failure per warehouse, including direct links to created
   pickings, and refresh the page's transfer/package caches afterwards.

## Non-goals

- Validating/completing a picking or moving stock automatically.
- Creating purchase orders, supplier orders, or changing replenishment quantities.
- Supporting BAD in this iteration; the warehouse mapping remains extensible.
- Adding a destination picker, source picker, scheduling UI, or package editing.
- Building a custom Odoo addon or changing Odoo server code.
- Cross-session or cross-operator locking. This is explicitly a single-operator
  workflow; concurrent use from two browser sessions is outside the supported
  operating model.
- Reworking the warehouse report, its charts, or the supplier projection.

## Anti-goals (would count as failure)

- A double click, rerun or retry creates duplicate pickings or reserves stock
  twice.
- A created picking reserves different packages/quantities from the confirmed
  selection without telling the operator.
- A picking is silently validated, cancelled, or left in an unexplained partial
  state.
- One warehouse's failure is hidden because another warehouse succeeded.
- The source is taken from the picking-type default instead of the selected
  quant.
- The destination is hard-coded or silently falls back to a different location.

## Constraints

- Use the existing `odoo_client` API; no new dependency and no Odoo addon.
- Business logic lives outside Streamlit so it can be exercised with a fake API.
- Tests run from `app/` with `python -m unittest discover tests`, without network.
- LGS and RDT map to picking types 14 and 38 respectively. This mapping becomes
  the single authoritative one for transfer detection and creation.
- Location, lot, package, product and UoM ids are retained from Odoo; display
  names are not used as write identifiers.
- The LGS/RDT operating convention is **one quant per package**. The selected
  quant is therefore the complete package; the feature does not expand a
  package into other quants.
- New UI text follows the page's existing French style.
- The implementation must accommodate the target Odoo version's stock model:
  exact ORM fields/methods are verified before coding the adapter.

## Approaches considered

### A — App-side transfer service (chosen)

A `WarehouseTransferService` (or equivalent module) preflights a request,
creates the pickings and their stock moves/lines through `odoo_client`, confirms
and reserves them, then reads them back. Streamlit only renders reviews/results
and invokes the service.

- Fits the project's current architecture and requires no Odoo deployment.
- Fully testable with a fake API, including failure and retry cases.
- Requires explicit handling of multi-record writes and partial failures.

### B — Custom Odoo server method

An addon exposes one RPC that creates and confirms all pickings transactionally.

- Best atomicity and simplest client.
- Rejected for this iteration: the project has no custom Odoo deployment path,
  and the operational cost is disproportionate to the feature.

### C — Draft pickings only

Create only draft pickings and let the operator complete them in Odoo.

- Simplest and safest mechanically.
- Rejected: it does not deliver the approved outcome of confirmed, reserved
  transfers with the exact selected packages.

## Design

### 1. Transfer request model

The UI converts its selected package dictionaries into typed transfer requests.
A request contains, per warehouse:

- warehouse code (`LGS` or `RDT`) and its picking-type id;
- selected lines, each carrying `quant_id`, product id, package id, lot id (when
  present), source `location_id`, quantity and UoM id;
- a request/idempotency token shared by all warehouses in one confirmation
  attempt.

`quant_id` remains the selection key and, under the confirmed one-quant-per-
package convention, identifies the complete package to transfer.
`extract_available_packages` is extended additively with the ids required for
writing; its existing display keys remain unchanged.

### 2. Preflight (no writes)

The service receives a fresh Odoo read adapter and performs all checks before
the first write:

1. Read the picking type (`14` or `38`) and its default destination location.
   The destination is resolved from Odoo, including its display name for the
   review screen. A missing/unusable destination blocks that warehouse.
2. Re-read the selected quants from `stock.quant`. Verify that each still exists,
   is positive, matches the selected product/package/lot/UoM, and is in a source
   location belonging to the requested warehouse. Quantities and reservations
   are checked so a stale selection cannot silently transfer a different amount.
3. Re-check active LGS/RDT transfers for the same packages. Packages already on
   another non-done, non-cancelled transfer are reported as conflicts and are not
   written again. (Cancellation is excluded from “active”; the existing helper
   is corrected if necessary and covered by tests.) A picking carrying the
   current request's origin is the recovery target for this same attempt, not a
   conflict, so a retry can reach execution instead of being blocked by its own
   previous partial attempt.
4. Resolve a source header location that is a common ancestor of the selected
   line locations when several child locations occur in one warehouse. Each
   move/line still uses its exact quant location. If no valid common source can
   be resolved, block that warehouse.
5. Return a review object: warehouse, picking type, source summary, destination
   id/name, package count, item count, total quantity, and any conflicts/errors.

Preflight for one warehouse does not prevent the other warehouse from being
created, but the UI clearly identifies which warehouses are blocked.

### 3. Execution after explicit confirmation

Execution is per warehouse and follows this order:

1. Use an origin marker such as
   `order-assistant:warehouse:<request-token>:LGS` (respectively RDT). Before
   creating, search for that origin; if a previous attempt already created the
   picking, recover and return it instead of creating another.
2. Create a draft `stock.picking` with the resolved picking type, source and
   destination.
3. Create the corresponding `stock.move` records and package-detailed
   `stock.move.line` records. Each line references the selected package and lot
   and uses the quant's exact source location, the resolved destination, quantity
   and UoM. The exact ORM command shape is verified against the target Odoo
   before implementation.
4. Confirm and reserve using the standard picking methods. Do **not** call
   `button_validate` or any equivalent validation method.
5. Read the picking and its move lines back. Success requires the target
   version's fully-reserved state (normally `assigned`) and exact read-back of
   every selected package quantity. `confirmed`, partially reserved, done or
   cancelled states are not reported as successful reservations.
6. Return a `TransferResult` per warehouse: success/failure, picking id/name,
   state, link, and a precise error stage/message when applicable.

The request token is retained across an ambiguous failure so retrying the same
selection can recover by origin. Execution adopts its own existing draft or
active picking and safely resumes the missing confirm/reserve steps. A matching
picking that is already done or cancelled requires operator review rather than
being silently reused. The token is discarded after an unambiguous successful
result and when the selection changes materially.

### 4. Failure and concurrency behaviour

- There is no distributed transaction across LGS and RDT. A successful LGS
  picking is not rolled back because RDT failed; the result is explicitly
  partial.
- A failed warehouse reports whether a draft/confirmed picking was created. The
  UI never hides a created picking, even when a later step failed.
- No automatic validation or cancellation of a confirmed/reserved picking. Any
  compensating cleanup is limited to an incomplete draft and must be safe and
  visible.
- The selection is only cleared for packages whose warehouse reached full
  reservation. Confirmed, partially reserved, failed or ambiguous outcomes
  remain visible and keep the relevant packages for review/retry.
- Protection against another operator reserving the same package concurrently
  is out of scope; the execute-time active-transfer recheck is a safety net, not
  a distributed lock.
- The page invalidates `ext_wh_transfers` and `available_pkgs_*` after a write
  attempt so the next display does not trust pre-write availability.

### 5. Streamlit user flow

The existing recap remains the selection workspace. Below it:

1. **“Préparer les transferts”** runs preflight only. It never writes to Odoo.
2. A review section shows one row/card per warehouse:

   ```text
   LGS · type 14 · 12 colis / 4 articles
   Sources : emplacements exacts des colis sélectionnés
   Destination : <default destination from type 14>

   RDT · type 38 · 8 colis / 3 articles
   Sources : emplacements exacts des colis sélectionnés
   Destination : <default destination from type 38>
   ```

   Errors/conflicts are shown inline, and a blocked warehouse cannot be
   executed.
3. **“Confirmer et créer les transferts”** is the explicit write gate. It is
   disabled while a previous execution is running and only submits the reviewed
   request.
4. Results are stored in session state and rendered after rerun: one success or
   error per warehouse, with the picking name/id and an Odoo link. The operator
   can inspect a created picking immediately.
5. On success, the corresponding selected packages are removed from the recap;
   the transfer and availability caches are invalidated. The result message
   survives long enough to be read and is then dismissed/cleared.

The existing “Vider la sélection de colis” remains unchanged. No location
selectors are added.

### 6. Module and test boundaries

- Add a Streamlit-independent service under `app/services/` (name left to the
  builder) for request construction, preflight, execution and result types.
- Keep a thin Odoo adapter so tests can fake reads/writes. The UI calls the same
  service as headless tests.
- Reuse one warehouse/picking-type mapping in `forecast_utils` and the new
  service rather than keeping two copies.
- Extend `extract_available_packages` additively and keep existing warehouse
  tests passing.
- New tests use no network and cover at least:
  - grouping into one request per warehouse;
  - exact quant source locations and picking-type destination;
  - preservation of package/lot/quantity/UoM;
  - stale, reserved, missing, wrong-warehouse and already-transferred packages;
  - confirmation/reservation calls with **no** validate call;
  - `confirmed` or partially reserved read-back not counting as success;
  - double submission/origin recovery, including a retry passing preflight
    despite its own earlier active picking;
  - per-warehouse partial failure;
  - read-back mismatch;
  - UI helpers not writing before confirmation and clearing only successful
    packages.

## Documentation and rollout

- Update `docs/pages.md` (Warehouses) and `docs/architecture.md` to describe the
  write path, human gate, reservation-without-validation, and cache invalidation.
- First run the full unit suite. Then perform a user-approved smoke test against
  Odoo with a very small selection, preferably on a test database or a single
  low-risk package. The smoke test confirms but does not validate a picking; the
  operator inspects it in Odoo and decides what to do next.
- If the UI cannot be browser-tested in this environment, say so explicitly.

## Left to the builder

- Exact names of internal classes/functions and the precise location of the thin
  adapter.
- The target-Odoo ORM command shape for creating moves and package-detailed
  lines, and whether confirmation auto-reserves before an explicit assign.
- Verification of the target version's fully-reserved state/quantities.
- The common-ancestor algorithm for source header locations and its display
  formatting.
- The exact Odoo form URL pattern, verified against the target instance.
- The precise visual arrangement inside the existing recap/review section,
  provided the two-step gate and per-warehouse results are preserved.
