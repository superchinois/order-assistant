from dataclasses import dataclass, field
from typing import Mapping, Sequence, Protocol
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
        
        # Verify required write fields
        required_fields = ['quant_id', 'product_id', 'product_name', 'package_id', 'location_id', 'quantity', 'product_uom_id']
        for fld in required_fields:
            if pkg.get(fld) is None:
                raise ValueError(f"Le paquet {qid} manque du champ obligatoire '{fld}' pour l'écriture.")
        
        qty = float(pkg.get('quantity', 0))
        if qty <= 0:
            raise ValueError(f"Le paquet {qid} a une quantité invalide : {qty}")

        line = TransferLine(
            quant_id=int(pkg['quant_id']),
            product_id=int(pkg['product_id']),
            product_name=str(pkg['product_name']),
            package_id=int(pkg['package_id']),
            lot_id=int(pkg['lot_id']) if pkg.get('lot_id') is not None else None,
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


class WarehouseTransferService:
    def __init__(self, gateway: WarehouseTransferGateway):
        self.gateway = gateway

    def preflight(self, requests: Sequence[WarehouseTransferRequest]) -> list[WarehouseReview]:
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

            # 2. Read quants and verify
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

                # Verify product
                q_prod = q.get('product_id')
                q_prod_id = q_prod[0] if isinstance(q_prod, (list, tuple)) else q_prod
                if q_prod_id != line.product_id:
                    issues.append(f"Produit modifié pour le colis {line.package_id}.")

                # Verify package
                q_pkg = q.get('package_id')
                q_pkg_id = q_pkg[0] if isinstance(q_pkg, (list, tuple)) else q_pkg
                if q_pkg_id != line.package_id:
                    issues.append(f"Colis modifié pour quant {line.quant_id}.")

                # Verify lot
                q_lot = q.get('lot_id')
                q_lot_id = q_lot[0] if isinstance(q_lot, (list, tuple)) and q_lot[0] else (q_lot if isinstance(q_lot, int) else None)
                if q_lot_id != line.lot_id:
                    issues.append(f"Lot modifié pour le colis {line.package_id}.")

                # Verify location warehouse
                q_loc = q.get('location_id')
                q_loc_name = q_loc[1] if q_loc and isinstance(q_loc, (list, tuple)) and len(q_loc) > 1 else ''
                if not q_loc_name.startswith(wh):
                    issues.append(f"Le colis {line.package_id} n'est plus dans l'entrepôt {wh} (emplacement : {q_loc_name}).")

                # Verify available quantity
                avail_qty = float(q.get('available_quantity', q.get('quantity', 0)))
                if avail_qty < line.quantity:
                    issues.append(f"Quantité disponible insuffisante pour le colis {line.package_id} (dispo: {avail_qty}, requis: {line.quantity}).")

            # 3. Check active package transfers
            package_ids = [l.package_id for l in req.lines]
            active_transfers = self.gateway.find_active_package_transfers(package_ids, list(WAREHOUSE_PICKING_TYPES.values()))
            
            recovery_picking_id = None
            conflicting_transfers = []
            for t in active_transfers:
                t_origin = t.get('origin')
                t_pkg = t.get('package_id')
                t_pick = t.get('picking_id')
                t_pick_id = t_pick[0] if isinstance(t_pick, (list, tuple)) else t_pick

                if t_origin == req.origin:
                    if recovery_picking_id is None and t_pick_id:
                        recovery_picking_id = t_pick_id
                else:
                    conflicting_transfers.append((t_pkg, t_origin))

            if conflicting_transfers:
                issues.append(f"Certains colis font déjà l'objet d'un transfert actif (conflit d'origine).")

            # 4. Resolve source header location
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
