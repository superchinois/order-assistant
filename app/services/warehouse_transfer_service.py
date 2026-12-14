from dataclasses import dataclass, field
from typing import Mapping, Sequence, Protocol, Any
from collections import defaultdict

from services.warehouse_config import WAREHOUSE_PICKING_TYPES, picking_type_ids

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
    def origin(self) -> str:
        return f"{ORIGIN_PREFIX}:{self.request_token}:{self.warehouse}"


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
    def blocked(self) -> bool:
        return bool(self.issues)


@dataclass(frozen=True)
class TransferResult:
    warehouse: str
    success: bool
    picking_id: int | None = None
    picking_name: str | None = None
    state: str | None = None
    error: str | None = None


class WarehouseTransferGateway(Protocol):
    def get_picking_type(self, picking_type_id: int) -> dict | None: ...
    def get_quants(self, quant_ids: Sequence[int]) -> list[dict]: ...
    def get_locations(self, location_ids: Sequence[int]) -> list[dict]: ...
    def find_active_package_transfers(self, package_ids: Sequence[int], picking_type_ids: Sequence[int]) -> list[dict]: ...
    def find_pickings_by_origin(self, origin: str) -> list[dict]: ...
    def create_picking(self, values: dict) -> int: ...
    def create_moves(self, values: list[dict]) -> list[int]: ...
    def create_move_lines(self, values: list[dict]) -> list[int]: ...
    def write_move_lines(self, line_ids: Sequence[int], values: dict) -> None: ...
    def confirm_picking(self, picking_id: int) -> None: ...
    def assign_picking(self, picking_id: int) -> None: ...
    def get_picking_snapshot(self, picking_id: int) -> dict: ...


def build_transfer_requests(selected_packages: Mapping[int, Mapping], request_token: str) -> list[WarehouseTransferRequest]:
    if not selected_packages:
        return []

    grouped = defaultdict(list)
    for qid, pkg in selected_packages.items():
        wh = pkg.get('warehouse')
        if wh not in WAREHOUSE_PICKING_TYPES:
            raise ValueError(f"Entrepôt non supporté ou inconnu : {wh}")
        
        # Verify required write fields. Odoo uses False for empty many2one
        # values, which must not be accepted as a real id.
        required_fields = ['quant_id', 'product_id', 'product_name', 'package_id', 'location_id', 'quantity', 'product_uom_id']
        for fld in required_fields:
            if pkg.get(fld) is None or pkg.get(fld) is False:
                raise ValueError(f"Le paquet {qid} manque du champ obligatoire '{fld}' pour l'écriture.")
        
        qty = float(pkg.get('quantity', 0))
        if qty <= 0:
            raise ValueError(f"Le paquet {qid} a une quantité invalide : {qty}")

        line = TransferLine(
            quant_id=int(pkg['quant_id']),
            product_id=int(pkg['product_id']),
            product_name=str(pkg['product_name']),
            package_id=int(pkg['package_id']),
            lot_id=(
                int(pkg['lot_id'])
                if pkg.get('lot_id') is not None and pkg.get('lot_id') is not False
                else None
            ),
            source_location_id=int(pkg['location_id']),
            quantity=qty,
            uom_id=int(pkg['product_uom_id']),
            warehouse=wh,
        )
        grouped[wh].append(line)

    requests = []
    # Sort warehouses deterministically as LGS, RDT (or whatever order WAREHOUSE_PICKING_TYPES sorts to, but LGS/RDT specifically)
    sorted_warehouses = [w for w in ['LGS', 'RDT'] if w in grouped] + sorted([w for w in grouped if w not in ['LGS', 'RDT']])

    for wh in sorted_warehouses:
        lines = grouped[wh]
        # Sort lines by (product_name, package_id, quant_id)
        sorted_lines = tuple(sorted(lines, key=lambda l: (l.product_name, l.package_id, l.quant_id)))
        picking_type_id = WAREHOUSE_PICKING_TYPES[wh]
        requests.append(
            WarehouseTransferRequest(
                warehouse=wh,
                picking_type_id=picking_type_id,
                lines=sorted_lines,
                request_token=request_token,
            )
        )
    return requests


def common_source_location(location_ids: Sequence[int], locations: Mapping[int, Mapping]) -> int | None:
    if not location_ids:
        return None

    def get_ancestors(loc_id):
        ancestors = []
        curr = loc_id
        seen = set()
        while curr and curr not in seen:
            seen.add(curr)
            ancestors.append(curr)
            loc_data = locations.get(curr)
            if not loc_data:
                break
            parent = loc_data.get('location_id')
            if parent and isinstance(parent, (list, tuple)) and len(parent) > 0:
                curr = parent[0]
            elif isinstance(parent, int):
                curr = parent
            else:
                break
        return ancestors

    if not location_ids:
        return None

    first_ancestors = get_ancestors(location_ids[0])
    common = None
    # Find deepest common ancestor across all location ids
    for anc in first_ancestors:
        if all(anc in get_ancestors(lid) for lid in location_ids):
            common = anc
            break
    return common


def unwrap(val: Any) -> Any:
    if isinstance(val, (list, tuple)) and len(val) > 0:
        return val[0]
    if val is False:
        return None
    return val


def normalize_many2one(val: Any) -> Any:
    """Normalize an Odoo many2one value to an id or None.

    Odoo returns ``False`` for empty many2one fields, and ``False`` is an
    ``int`` in Python. Treat it (and id ``0``) as ``None`` before comparing
    against the ids captured in the review.
    """
    value = unwrap(val)
    if value is False or value == 0:
        return None
    return value


def verify_snapshot(
    snapshot: dict,
    request: WarehouseTransferRequest,
    destination_location_id: int | None = None,
) -> tuple[bool, str | None]:
    state = snapshot.get('state')
    if state != 'assigned':
        return False, f"État du picking invalide ou non réservé : {state} (attendu : assigned)"

    header_picking_type_id = normalize_many2one(snapshot.get('picking_type_id'))
    if header_picking_type_id is not None and header_picking_type_id != request.picking_type_id:
        return False, (
            f"Type de picking discordant (attendu : {request.picking_type_id}, "
            f"trouvé : {header_picking_type_id})"
        )

    if destination_location_id is not None and 'location_dest_id' in snapshot:
        header_destination_id = normalize_many2one(snapshot.get('location_dest_id'))
        if header_destination_id != destination_location_id:
            return False, (
                f"Destination du picking discordante (attendu : {destination_location_id}, "
                f"trouvé : {header_destination_id})"
            )

    req_lines = request.lines
    snap_lines = snapshot.get('move_lines', [])
    
    if len(snap_lines) != len(req_lines):
        return False, f"Nombre de lignes incohérent (attendu : {len(req_lines)}, trouvé : {len(snap_lines)})"

    req_sorted = sorted(req_lines, key=lambda l: (l.package_id, l.quant_id, l.product_id))
    
    normalized_snap = []
    for sl in snap_lines:
        pkg_id = normalize_many2one(sl.get('package_id'))
        result_pkg_id = normalize_many2one(sl.get('result_package_id'))
        prod_id = normalize_many2one(sl.get('product_id'))
        uom_id = normalize_many2one(sl.get('product_uom_id') or sl.get('product_uom'))
        loc_id = normalize_many2one(sl.get('location_id'))
        dest_id = normalize_many2one(sl.get('location_dest_id'))
        lot_id = normalize_many2one(sl.get('lot_id'))
        qty = float(sl.get('quantity', 0.0))
        quant_id = normalize_many2one(sl.get('quant_id')) if 'quant_id' in sl else None
        normalized_snap.append({
            'package_id': pkg_id,
            'has_result_package_id': 'result_package_id' in sl,
            'result_package_id': result_pkg_id,
            'product_id': prod_id,
            'uom_id': uom_id,
            'location_id': loc_id,
            'location_dest_id': dest_id,
            'lot_id': lot_id,
            'quantity': qty,
            'quant_id': quant_id,
        })
    
    snap_sorted = sorted(normalized_snap, key=lambda l: (l['package_id'], l['quant_id'] if l['quant_id'] is not None else 0, l['product_id']))

    for r_line, s_line in zip(req_sorted, snap_sorted):
        if r_line.package_id != s_line['package_id']:
            return False, f"Colis discordant (attendu : {r_line.package_id}, trouvé : {s_line['package_id']})"
        if s_line['has_result_package_id'] and r_line.package_id != s_line['result_package_id']:
            return False, (
                f"Colis résultant discordant (attendu : {r_line.package_id}, "
                f"trouvé : {s_line['result_package_id']})"
            )
        if r_line.product_id != s_line['product_id']:
            return False, f"Produit discordant (attendu : {r_line.product_id}, trouvé : {s_line['product_id']})"
        if r_line.uom_id != s_line['uom_id']:
            return False, f"UoM discordante (attendu : {r_line.uom_id}, trouvé : {s_line['uom_id']})"
        if r_line.source_location_id != s_line['location_id']:
            return False, f"Emplacement source discordant (attendu : {r_line.source_location_id}, trouvé : {s_line['location_id']})"
        if destination_location_id is not None and s_line['location_dest_id'] != destination_location_id:
            return False, (
                f"Destination de ligne discordante (attendu : {destination_location_id}, "
                f"trouvé : {s_line['location_dest_id']})"
            )
        if r_line.quantity != s_line['quantity']:
            return False, f"Quantité discordante (attendu : {r_line.quantity}, trouvé : {s_line['quantity']})"
        if r_line.lot_id != s_line['lot_id']:
            return False, f"Lot discordant (attendu : {r_line.lot_id}, trouvé : {s_line['lot_id']})"

    return True, None


def existing_lines_by_package(snapshot: dict) -> dict[int, dict]:
    """Index a picking snapshot's move lines by source package id."""
    lines = {}
    for move_line in snapshot.get('move_lines', []) or []:
        package_id = normalize_many2one(move_line.get('package_id'))
        if package_id is not None and package_id not in lines:
            lines[package_id] = move_line
    return lines


class WarehouseTransferService:
    def __init__(self, gateway: WarehouseTransferGateway):
        self.gateway = gateway

    def _bind_reviewed_lines(
        self,
        request: WarehouseTransferRequest,
        review: WarehouseReview,
        move_map: Mapping[tuple, int],
        picking_id: int,
        snapshot: dict,
    ) -> None:
        """Make the picking carry exactly the reviewed package lines.

        Odoo picking types configured with ``reservation_method='at_confirm'``
        reserve stock during ``action_confirm`` and create their own
        ``stock.move.line`` records for the reserved packages. Creating the
        reviewed lines on top of them duplicates every line and double-reserves
        the quants, so a matching existing line is adopted (its destination
        package is set) and only unmatched reviewed packages are created.
        """
        existing = existing_lines_by_package(snapshot)
        missing_values = []
        for line in request.lines:
            match = existing.get(line.package_id)
            if match is not None:
                if normalize_many2one(match.get('result_package_id')) != line.package_id:
                    self.gateway.write_move_lines([match['id']], {'result_package_id': line.package_id})
                continue
            key = (line.product_id, line.source_location_id, line.uom_id)
            missing_values.append({
                'move_id': move_map[key],
                'picking_id': picking_id,
                'quant_id': line.quant_id,
                'product_id': line.product_id,
                'quantity': line.quantity,
                'product_uom_id': line.uom_id,
                'location_id': line.source_location_id,
                'location_dest_id': review.destination_location_id,
                'package_id': line.package_id,
                'result_package_id': line.package_id,
                'lot_id': line.lot_id if line.lot_id is not None else False,
            })

        if missing_values:
            self.gateway.create_move_lines(missing_values)

    def preflight(
        self,
        requests: Sequence[WarehouseTransferRequest],
        origin_pickings: Mapping[str, Sequence[Mapping]] | None = None,
    ) -> list[WarehouseReview]:
        reviews = []
        for req in requests:
            issues = []
            picking_type_id = req.picking_type_id
            wh = req.warehouse

            # 1. Read picking type and destination
            pt = self.gateway.get_picking_type(picking_type_id)
            dest_id = None
            dest_name = None
            if not pt:
                issues.append(f"Type de picking {picking_type_id} introuvable dans Odoo.")
            else:
                dest = pt.get('default_location_dest_id')
                if dest and isinstance(dest, (list, tuple)) and len(dest) > 0:
                    dest_id = dest[0]
                    dest_name = dest[1] if len(dest) > 1 else str(dest[0])
                else:
                    issues.append(f"Emplacement de destination par défaut manquant pour le type de picking {picking_type_id}.")

            # 2. Identify the origin-owned picking first. Its reservations must
            # not make its own retry look like a stale quant.
            if origin_pickings is not None:
                raw_existing = origin_pickings.get(req.origin, [])
                if isinstance(raw_existing, Exception):
                    issues.append(f"Impossible de vérifier les pickings existants pour l'entrepôt {wh}.")
                    existing = []
                else:
                    existing = list(raw_existing)
            else:
                try:
                    existing = list(self.gateway.find_pickings_by_origin(req.origin))
                except Exception:
                    issues.append(f"Impossible de vérifier les pickings existants pour l'entrepôt {wh}.")
                    existing = []

            active_existing = [p for p in existing if p.get('state') not in ['done', 'cancel']]
            recovery_picking_id = None
            if active_existing:
                recovery_picking_id = active_existing[0].get('id')

            own_reserved_quantities = defaultdict(float)
            own_reserved_unknown = set()
            own_snapshot_packages = set()
            for pick in active_existing:
                pick_id = pick.get('id')
                if not pick_id:
                    continue
                try:
                    snapshot = self.gateway.get_picking_snapshot(pick_id)
                except Exception:
                    continue
                for ml in snapshot.get('move_lines', []) or []:
                    pkg_id = normalize_many2one(ml.get('package_id'))
                    if pkg_id is None:
                        pkg_id = normalize_many2one(ml.get('result_package_id'))
                    if pkg_id is None:
                        continue
                    own_snapshot_packages.add(pkg_id)
                    qty = ml.get('quantity')
                    if qty is None:
                        own_reserved_unknown.add(pkg_id)
                    else:
                        own_reserved_quantities[pkg_id] += float(qty or 0)

            # 3. Check active package transfers
            package_ids = [l.package_id for l in req.lines]
            active_transfers = self.gateway.find_active_package_transfers(
                package_ids, list(WAREHOUSE_PICKING_TYPES.values())
            )

            conflicting_transfers = []
            for t in active_transfers:
                t_origin = t.get('origin')
                t_pkg = normalize_many2one(t.get('package_id'))
                t_pick_id = normalize_many2one(t.get('picking_id'))

                if t_origin == req.origin:
                    if recovery_picking_id is None and t_pick_id:
                        recovery_picking_id = t_pick_id
                    if t_pkg is not None and t_pkg not in own_snapshot_packages:
                        qty = t.get('quantity')
                        if qty is None:
                            own_reserved_unknown.add(t_pkg)
                        else:
                            own_reserved_quantities[t_pkg] += float(qty or 0)
                else:
                    conflicting_transfers.append((t_pkg, t_origin))

            if conflicting_transfers:
                issues.append("Certains colis font déjà l'objet d'un transfert actif (conflit d'origine).")

            # 4. Read quants and verify them against the reviewed lines
            quant_ids = [l.quant_id for l in req.lines]
            quants = self.gateway.get_quants(quant_ids)
            quant_map = {q['id']: q for q in quants}

            location_ids_set = set()
            total_qty = 0.0
            items_set = set()

            for line in req.lines:
                items_set.add(line.product_id)
                total_qty += line.quantity
                location_ids_set.add(line.source_location_id)

                q = quant_map.get(line.quant_id)
                if not q:
                    issues.append(f"Quant {line.quant_id} (colis {line.package_id}) introuvable ou supprimé.")
                    continue

                q_prod_id = normalize_many2one(q.get('product_id'))
                if q_prod_id != line.product_id:
                    issues.append(f"Produit modifié pour le colis {line.package_id}.")

                q_pkg_id = normalize_many2one(q.get('package_id'))
                if q_pkg_id != line.package_id:
                    issues.append(f"Colis modifié pour quant {line.quant_id}.")

                q_lot_id = normalize_many2one(q.get('lot_id'))
                if q_lot_id != line.lot_id:
                    issues.append(f"Lot modifié pour le colis {line.package_id}.")

                q_loc = q.get('location_id')
                q_loc_id = normalize_many2one(q_loc)
                q_loc_name = q_loc[1] if q_loc and isinstance(q_loc, (list, tuple)) and len(q_loc) > 1 else ''
                if q_loc_id != line.source_location_id:
                    issues.append(
                        f"Emplacement modifié pour le colis {line.package_id} "
                        f"(attendu : {line.source_location_id}, trouvé : {q_loc_id})."
                    )
                if not q_loc_name.startswith(wh):
                    issues.append(
                        f"Le colis {line.package_id} n'est plus dans l'entrepôt {wh} "
                        f"(emplacement : {q_loc_name})."
                    )

                q_uom_id = normalize_many2one(q.get('product_uom_id'))
                if q_uom_id != line.uom_id:
                    issues.append(
                        f"UoM modifiée pour le colis {line.package_id} "
                        f"(attendu : {line.uom_id}, trouvé : {q_uom_id})."
                    )

                q_qty = float(q.get('quantity', 0) or 0)
                if q_qty != line.quantity:
                    issues.append(
                        f"Quantité modifiée pour le colis {line.package_id} "
                        f"(attendu : {line.quantity}, trouvé : {q_qty})."
                    )

                raw_available = q.get('available_quantity')
                if raw_available is None or raw_available is False:
                    reserved_qty = float(q.get('reserved_quantity', 0) or 0)
                    avail_qty = q_qty - reserved_qty
                else:
                    avail_qty = float(raw_available or 0)
                if avail_qty < line.quantity:
                    if line.package_id in own_reserved_unknown:
                        own_credit = line.quantity
                    else:
                        own_credit = own_reserved_quantities.get(line.package_id, 0.0)
                    if avail_qty + own_credit < line.quantity:
                        issues.append(
                            f"Quantité disponible insuffisante pour le colis {line.package_id} "
                            f"(dispo: {avail_qty}, requis: {line.quantity})."
                        )

            # 5. Resolve source header location
            locations_list = self.gateway.get_locations(list(location_ids_set))
            locations_map = {loc['id']: loc for loc in locations_list}
            common_src = common_source_location(list(location_ids_set), locations_map)
            if not common_src and location_ids_set:
                issues.append(f"Impossible de déterminer un emplacement source commun pour l'entrepôt {wh}.")

            source_summary = locations_map.get(common_src, {}).get('complete_name', f"Emplacements multiples ({len(location_ids_set)})") if common_src else f"Emplacements multiples ({len(location_ids_set)})"

            reviews.append(
                WarehouseReview(
                    warehouse=wh,
                    picking_type_id=picking_type_id,
                    destination_location_id=dest_id,
                    destination_location_name=dest_name,
                    source_location_ids=tuple(sorted(location_ids_set)),
                    source_summary=source_summary,
                    package_count=len(req.lines),
                    item_count=len(items_set),
                    total_quantity=total_qty,
                    issues=tuple(issues),
                    recovery_picking_id=recovery_picking_id,
                )
            )
        return reviews

    def execute(self, requests: Sequence[WarehouseTransferRequest]) -> list[TransferResult]:
        # Identify origin-owned pickings before availability validation: a
        # previous attempt may already reserve the selected quants, and that
        # reservation must not block its own recovery.
        origin_pickings = {}
        for req in requests:
            try:
                origin_pickings[req.origin] = list(self.gateway.find_pickings_by_origin(req.origin))
            except Exception as exc:
                origin_pickings[req.origin] = exc

        reviews = self.preflight(requests, origin_pickings=origin_pickings)
        review_map = {r.warehouse: r for r in reviews}
        results = []

        for req in requests:
            review = review_map.get(req.warehouse)
            if not review or review.blocked:
                err_msg = ", ".join(review.issues) if review else "Entrepôt bloqué ou non pré-validé."
                results.append(TransferResult(
                    warehouse=req.warehouse,
                    success=False,
                    error=err_msg
                ))
                continue

            picking_id = None
            picking_name = None
            try:
                raw_existing = origin_pickings.get(req.origin, [])
                if isinstance(raw_existing, Exception):
                    raise raw_existing
                existing = list(raw_existing)
                if not existing and review.recovery_picking_id:
                    # Preflight saw the origin on an active package transfer;
                    # adopt that picking even if the origin search was stale.
                    recovered = self.gateway.get_picking_snapshot(review.recovery_picking_id)
                    if recovered and recovered.get('id'):
                        existing = [recovered]
                active_existing = [p for p in existing if p.get('state') not in ['done', 'cancel']]
                done_cancel_existing = [p for p in existing if p.get('state') in ['done', 'cancel']]

                if done_cancel_existing and not active_existing:
                    results.append(TransferResult(
                        warehouse=req.warehouse,
                        success=False,
                        picking_id=done_cancel_existing[0].get('id'),
                        picking_name=done_cancel_existing[0].get('name'),
                        state=done_cancel_existing[0].get('state'),
                        error="Le picking associé est déjà validé ou annulé, révision requise."
                    ))
                    continue

                if len(active_existing) > 1:
                    results.append(TransferResult(
                        warehouse=req.warehouse,
                        success=False,
                        error="Plusieurs pickings actifs trouvés pour la même origine."
                    ))
                    continue

                if active_existing:
                    pick_data = active_existing[0]
                    picking_id = pick_data.get('id')
                    picking_name = pick_data.get('name')
                    
                    snapshot = self.gateway.get_picking_snapshot(picking_id)
                    state = snapshot.get('state')

                    if state == 'done' or state == 'cancel':
                        results.append(TransferResult(
                            warehouse=req.warehouse,
                            success=False,
                            picking_id=picking_id,
                            picking_name=picking_name,
                            state=state,
                            error="Le picking associé est déjà validé ou annulé, révision requise."
                        ))
                        continue

                    if state == 'assigned':
                        ok, err = verify_snapshot(snapshot, req, review.destination_location_id)
                        results.append(TransferResult(
                            warehouse=req.warehouse,
                            success=ok,
                            picking_id=picking_id,
                            picking_name=picking_name,
                            state=state,
                            error=err
                        ))
                        continue

                    # Draft or confirmed recovery
                    existing_moves = snapshot.get('moves', [])
                    move_groups = defaultdict(list)
                    for line in req.lines:
                        key = (line.product_id, line.source_location_id, line.uom_id)
                        move_groups[key].append(line)

                    move_map = {}
                    for m in existing_moves:
                        prod = unwrap(m.get('product_id'))
                        loc = unwrap(m.get('location_id'))
                        uom = unwrap(m.get('product_uom'))
                        k = (prod, loc, uom)
                        if k in move_groups:
                            move_map[k] = m.get('id')

                    missing_move_values = []
                    missing_move_keys = []
                    for key, lines_in_group in move_groups.items():
                        if key not in move_map:
                            product_id, src_loc_id, uom_id = key
                            summed_qty = sum(l.quantity for l in lines_in_group)
                            missing_move_values.append({
                                'name': lines_in_group[0].product_name,
                                'product_id': product_id,
                                'product_uom_qty': summed_qty,
                                'product_uom': uom_id,
                                'location_id': src_loc_id,
                                'location_dest_id': review.destination_location_id,
                                'picking_id': picking_id,
                                'procure_method': 'make_to_stock',
                            })
                            missing_move_keys.append(key)

                    if missing_move_values:
                        new_mids = self.gateway.create_moves(missing_move_values)
                        for k, mid in zip(missing_move_keys, new_mids):
                            move_map[k] = mid

                    if state == 'draft':
                        self.gateway.confirm_picking(picking_id)
                        # Confirmation may auto-reserve (reservation_method
                        # 'at_confirm') and create the package lines.
                        snapshot = self.gateway.get_picking_snapshot(picking_id)
                        state = snapshot.get('state')

                    existing_lines = snapshot.get('move_lines', [])
                    existing_pkgs = {unwrap(el.get('package_id')) for el in existing_lines if el.get('package_id')}
                    req_pkgs = {l.package_id for l in req.lines}

                    if existing_pkgs - req_pkgs:
                        results.append(TransferResult(
                            warehouse=req.warehouse,
                            success=False,
                            picking_id=picking_id,
                            picking_name=picking_name,
                            state=state,
                            error="Les lignes existantes du picking ne correspondent pas à la demande (colis en trop)."
                        ))
                        continue

                    self._bind_reviewed_lines(req, review, move_map, picking_id, snapshot)
                    self.gateway.assign_picking(picking_id)
                    final_snapshot = self.gateway.get_picking_snapshot(picking_id)
                    ok, err = verify_snapshot(final_snapshot, req, review.destination_location_id)
                    results.append(TransferResult(
                        warehouse=req.warehouse,
                        success=ok,
                        picking_id=picking_id,
                        picking_name=final_snapshot.get('name') or picking_name,
                        state=final_snapshot.get('state'),
                        error=err
                    ))

                else:
                    loc_ids = [l.source_location_id for l in req.lines]
                    locations_list = self.gateway.get_locations(loc_ids)
                    locations_map = {loc['id']: loc for loc in locations_list}
                    common_src = common_source_location(loc_ids, locations_map) or (loc_ids[0] if loc_ids else False)

                    picking_id = self.gateway.create_picking({
                        'picking_type_id': req.picking_type_id,
                        'location_id': common_src,
                        'location_dest_id': review.destination_location_id,
                        'origin': req.origin,
                    })

                    move_groups = defaultdict(list)
                    for line in req.lines:
                        key = (line.product_id, line.source_location_id, line.uom_id)
                        move_groups[key].append(line)

                    move_values = []
                    group_keys = []
                    for key, lines_in_group in move_groups.items():
                        product_id, src_loc_id, uom_id = key
                        summed_qty = sum(l.quantity for l in lines_in_group)
                        move_values.append({
                            'name': lines_in_group[0].product_name,
                            'product_id': product_id,
                            'product_uom_qty': summed_qty,
                            'product_uom': uom_id,
                            'location_id': src_loc_id,
                            'location_dest_id': review.destination_location_id,
                            'picking_id': picking_id,
                            'procure_method': 'make_to_stock',
                        })
                        group_keys.append(key)

                    move_ids = self.gateway.create_moves(move_values)
                    move_map = {k: mid for k, mid in zip(group_keys, move_ids)}

                    self.gateway.confirm_picking(picking_id)
                    # Odoo may have created its own reservation lines at
                    # confirm; adopt them instead of adding a duplicate set.
                    confirmed_snapshot = self.gateway.get_picking_snapshot(picking_id)
                    self._bind_reviewed_lines(req, review, move_map, picking_id, confirmed_snapshot)
                    self.gateway.assign_picking(picking_id)

                    final_snapshot = self.gateway.get_picking_snapshot(picking_id)
                    ok, err = verify_snapshot(final_snapshot, req, review.destination_location_id)
                    results.append(TransferResult(
                        warehouse=req.warehouse,
                        success=ok,
                        picking_id=picking_id,
                        picking_name=final_snapshot.get('name'),
                        state=final_snapshot.get('state'),
                        error=err
                    ))

            except Exception as e:
                results.append(TransferResult(
                    warehouse=req.warehouse,
                    success=False,
                    picking_id=picking_id,
                    picking_name=picking_name,
                    error=str(e)
                ))

        return results
