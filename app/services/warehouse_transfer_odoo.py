import json
from typing import Sequence
from utils.function_utils import id_in


class OdooWarehouseGateway:
    def __init__(self, odoo_cache):
        self.odoo_cache = odoo_cache
        self._api = odoo_cache._api

    def get_picking_type(self, picking_type_id: int) -> dict | None:
        rows = self._api.extract_from_odoo(
            'stock.picking.type',
            [['id', '=', picking_type_id]],
            ['id', 'name', 'default_location_dest_id', 'warehouse_id']
        )
        return rows[0] if rows else None

    def get_quants(self, quant_ids: Sequence[int]) -> list[dict]:
        if not quant_ids:
            return []
        return self._api.extract_from_odoo(
            'stock.quant',
            id_in(list(quant_ids)),
            ['id', 'product_id', 'package_id', 'lot_id', 'location_id', 'quantity', 'available_quantity', 'reserved_quantity', 'product_uom_id']
        )

    def get_locations(self, location_ids: Sequence[int]) -> list[dict]:
        if not location_ids:
            return []
        return self._api.extract_from_odoo(
            'stock.location',
            id_in(list(location_ids)),
            ['id', 'name', 'complete_name', 'location_id']
        )

    def find_active_package_transfers(self, package_ids: Sequence[int], picking_type_ids: Sequence[int]) -> list[dict]:
        if not package_ids or not picking_type_ids:
            return []
        domain = [
            ['package_id', 'in', list(package_ids)],
            ['picking_id.picking_type_id', 'in', list(picking_type_ids)],
            ['picking_id.state', 'not in', ['done', 'cancel']],
        ]
        fields = ['id', 'package_id', 'picking_id', 'product_id', 'quantity']
        move_lines = self._api.extract_from_odoo('stock.move.line', domain, fields)
        if not move_lines:
            return []

        picking_ids = []
        for ml in move_lines:
            pick = ml.get('picking_id')
            pid = pick[0] if isinstance(pick, (list, tuple)) and len(pick) > 0 else pick
            if pid and pid not in picking_ids:
                picking_ids.append(pid)

        pickings = []
        if picking_ids:
            pickings = self._api.extract_from_odoo(
                'stock.picking',
                id_in(picking_ids),
                ['id', 'name', 'origin', 'state', 'picking_type_id']
            )
        picking_map = {p['id']: p for p in pickings}

        results = []
        for ml in move_lines:
            pick = ml.get('picking_id')
            pid = pick[0] if isinstance(pick, (list, tuple)) and len(pick) > 0 else pick
            p_data = picking_map.get(pid, {})
            origin = p_data.get('origin')
            results.append({
                'package_id': ml.get('package_id'),
                'picking_id': ml.get('picking_id'),
                'origin': origin,
            })
        return results

    def find_pickings_by_origin(self, origin: str) -> list[dict]:
        if not origin:
            return []
        return self._api.extract_from_odoo(
            'stock.picking',
            [['origin', '=', origin]],
            ['id', 'name', 'state', 'origin', 'picking_type_id', 'location_id', 'location_dest_id']
        )

    def create_picking(self, values: dict) -> int:
        res = self._api.o_execute('stock.picking', 'create', [values])
        return int(res)

    def create_moves(self, values: list[dict]) -> list[int]:
        ids = []
        for v in values:
            res = self._api.o_execute('stock.move', 'create', [v])
            ids.append(int(res))
        return ids

    def create_move_lines(self, values: list[dict]) -> list[int]:
        ids = []
        for v in values:
            res = self._api.o_execute('stock.move.line', 'create', [v])
            ids.append(int(res))
        return ids

    def write_move_lines(self, line_ids: Sequence[int], values: dict) -> None:
        if not line_ids:
            return
        self._api.o_execute('stock.move.line', 'write', [list(line_ids), values])

    def confirm_picking(self, picking_id: int) -> None:
        self._api.o_execute('stock.picking', 'action_confirm', [[picking_id]])

    def assign_picking(self, picking_id: int) -> None:
        self._api.o_execute('stock.picking', 'action_assign', [[picking_id]])

    def get_picking_snapshot(self, picking_id: int) -> dict:
        pickings = self._api.extract_from_odoo(
            'stock.picking',
            [['id', '=', picking_id]],
            ['id', 'name', 'state', 'origin', 'location_id', 'location_dest_id', 'picking_type_id', 'move_ids', 'move_line_ids']
        )
        if not pickings:
            return {}
        picking = pickings[0]

        move_ids = picking.get('move_ids', [])
        move_line_ids = picking.get('move_line_ids', [])

        moves = []
        if move_ids:
            moves = self._api.extract_from_odoo(
                'stock.move',
                id_in(move_ids),
                ['id', 'product_id', 'product_uom_qty', 'product_uom', 'location_id', 'location_dest_id', 'state']
            )

        move_lines = []
        if move_line_ids:
            move_lines = self._api.extract_from_odoo(
                'stock.move.line',
                id_in(move_line_ids),
                ['id', 'move_id', 'product_id', 'package_id', 'result_package_id', 'lot_id', 'location_id', 'location_dest_id', 'quantity', 'product_uom_id', 'state']
            )

        snapshot = picking.copy()
        snapshot['moves'] = moves
        snapshot['move_lines'] = move_lines
        return snapshot
