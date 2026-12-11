import unittest
from services.warehouse_transfer_service import (
    build_transfer_requests,
    common_source_location,
    WarehouseTransferService,
    WarehouseTransferRequest,
    TransferLine,
    WarehouseReview,
)

def pkg(quant_id, warehouse, product_id=101, product_name='Product 1', package_id=501, lot_id=301, location_id=103, quantity=10.0, product_uom_id=1):
    return {
        'quant_id': quant_id,
        'warehouse': warehouse,
        'product_id': product_id,
        'product_name': product_name,
        'package_id': package_id,
        'lot_id': lot_id,
        'location_id': location_id,
        'quantity': quantity,
        'product_uom_id': product_uom_id,
    }


class FakeGateway:
    def __init__(self):
        self.picking_types = {
            14: {'id': 14, 'default_location_dest_id': [93, 's/s/2_/Froid']},
            38: {'id': 38, 'default_location_dest_id': [94, 's/s/1_/Froid']},
        }
        self.quants = {
            8148: {'id': 8148, 'product_id': [101, 'Prod 1'], 'package_id': [822, 'PACK-822'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': [301, 'LOT-A'], 'quantity': 216.0, 'available_quantity': 216.0, 'product_uom_id': [1, 'kg']},
            8149: {'id': 8149, 'product_id': [101, 'Prod 1'], 'package_id': [859, 'PACK-859'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': [301, 'LOT-A'], 'quantity': 252.0, 'available_quantity': 252.0, 'product_uom_id': [1, 'kg']},
            1001: {'id': 1001, 'product_id': [101, 'Prod 1'], 'package_id': [501, 'PACK-1'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': [301, 'LOT-A'], 'quantity': 10.0, 'available_quantity': 10.0, 'product_uom_id': [1, 'kg']},
            1002: {'id': 1002, 'product_id': [101, 'Prod 1'], 'package_id': [502, 'PACK-2'], 'location_id': [104, 'RDT/Stock/Row1'], 'lot_id': [302, 'LOT-B'], 'quantity': 20.0, 'available_quantity': 20.0, 'product_uom_id': [1, 'kg']},
            1003: {'id': 1003, 'product_id': [102, 'Prod 2'], 'package_id': [503, 'PACK-3'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': None, 'quantity': 5.0, 'available_quantity': 5.0, 'product_uom_id': [1, 'kg']},
        }
        self.locations = {
            103: {'id': 103, 'complete_name': 'LGS/Stock/Row1', 'location_id': [28, 'LGS/Stock']},
            104: {'id': 104, 'complete_name': 'RDT/Stock/Row1', 'location_id': [29, 'RDT/Stock']},
            28: {'id': 28, 'complete_name': 'LGS/Stock', 'location_id': False},
            29: {'id': 29, 'complete_name': 'RDT/Stock', 'location_id': False},
            93: {'id': 93, 'complete_name': 's/s/2_/Froid'},
            94: {'id': 94, 'complete_name': 's/s/1_/Froid'},
        }
        self.active_transfers = []
        self.created_pickings = []
        self.created_moves = []
        self.created_move_lines = []
        self.assign_calls = []
        self.methods = []
        self.written_move_lines = []
        self.existing_by_origin = []
        self.snapshot_override = None
        self.fail_create_for = None
        self._next_pid = 900
        self._next_mid = 5000
        self._next_mlid = 8000
        self.pickings_store = {}
        self.moves_store = {}
        self.move_lines_store = {}

    def get_picking_type(self, picking_type_id):
        return self.picking_types.get(picking_type_id)

    def get_quants(self, quant_ids):
        res = []
        for qid in quant_ids:
            if qid in self.quants:
                q = self.quants[qid].copy()
                res.append(q)
        return res

    def get_locations(self, location_ids):
        return [self.locations[lid] for lid in location_ids if lid in self.locations]

    def find_active_package_transfers(self, package_ids, picking_type_ids):
        return self.active_transfers

    def find_pickings_by_origin(self, origin: str) -> list[dict]:
        if self.existing_by_origin:
            return self.existing_by_origin
        return [p for p in self.pickings_store.values() if p.get('origin') == origin]

    def create_picking(self, values: dict) -> int:
        self.methods.append('create_picking')
        wh = 'LGS' if values.get('picking_type_id') == 14 else 'RDT'
        if self.fail_create_for == wh:
            raise RuntimeError(f"Échec création picking pour {wh}")
        pid = self._next_pid
        self._next_pid += 1
        p = {
            'id': pid,
            'name': f"{wh}/OUT/{pid}",
            'state': 'draft',
            'origin': values.get('origin'),
            'picking_type_id': values.get('picking_type_id'),
            'location_id': values.get('location_id'),
            'location_dest_id': values.get('location_dest_id'),
            'move_ids': [],
            'move_line_ids': [],
        }
        self.created_pickings.append(values)
        self.pickings_store[pid] = p
        return pid

    def create_moves(self, values: list[dict]) -> list[int]:
        self.methods.append('create_moves')
        ids = []
        for v in values:
            mid = self._next_mid
            self._next_mid += 1
            self.created_moves.append(v)
            self.moves_store[mid] = {
                'id': mid,
                'product_id': [v.get('product_id'), 'Prod'],
                'product_uom_qty': v.get('product_uom_qty'),
                'product_uom': v.get('product_uom'),
                'location_id': v.get('location_id'),
                'location_dest_id': v.get('location_dest_id'),
                'state': 'draft',
            }
            pid = v.get('picking_id')
            if pid in self.pickings_store:
                self.pickings_store[pid]['move_ids'].append(mid)
            ids.append(mid)
        return ids

    def create_move_lines(self, values: list[dict]) -> list[int]:
        self.methods.append('create_move_lines')
        ids = []
        for v in values:
            mlid = self._next_mlid
            self._next_mlid += 1
            self.created_move_lines.append(v)
            self.move_lines_store[mlid] = {
                'id': mlid,
                'move_id': v.get('move_id'),
                'product_id': [v.get('product_id'), 'Prod'],
                'package_id': [v.get('package_id'), 'Pkg'],
                'result_package_id': [v.get('result_package_id'), 'Pkg'],
                'lot_id': [v.get('lot_id'), 'Lot'] if v.get('lot_id') else False,
                'location_id': v.get('location_id'),
                'location_dest_id': v.get('location_dest_id'),
                'quantity': v.get('quantity'),
                'product_uom_id': v.get('product_uom_id'),
                'quant_id': v.get('quant_id'),
                'state': 'draft',
            }
            pid = v.get('picking_id')
            if pid in self.pickings_store:
                self.pickings_store[pid]['move_line_ids'].append(mlid)
            ids.append(mlid)
        return ids

    def confirm_picking(self, picking_id: int) -> None:
        self.methods.append('confirm_picking')
        if picking_id in self.pickings_store:
            self.pickings_store[picking_id]['state'] = 'confirmed'

    def write_move_lines(self, line_ids: list[int], values: dict) -> None:
        self.methods.append('write_move_lines')
        self.written_move_lines.append((list(line_ids), dict(values)))
        for lid in line_ids:
            if lid in self.move_lines_store:
                self.move_lines_store[lid].update(values)

    def assign_picking(self, picking_id: int) -> None:
        self.methods.append('assign_picking')
        self.assign_calls.append(picking_id)
        if picking_id in self.pickings_store:
            self.pickings_store[picking_id]['state'] = 'assigned'

    def get_picking_snapshot(self, picking_id: int) -> dict:
        if self.snapshot_override is not None:
            return self.snapshot_override
        if picking_id in self.pickings_store:
            p = self.pickings_store[picking_id].copy()
            moves = [self.moves_store[mid] for mid in p.get('move_ids', []) if mid in self.moves_store]
            if not moves and p.get('moves'):
                moves = p.get('moves')
            move_lines = [self.move_lines_store[mlid] for mlid in p.get('move_line_ids', []) if mlid in self.move_lines_store]
            if not move_lines and p.get('move_lines'):
                move_lines = p.get('move_lines')
            if not move_lines and self.created_move_lines:
                move_lines = [{
                    'id': 888,
                    'package_id': [l['package_id'], 'Pkg'],
                    'result_package_id': [l['result_package_id'], 'Pkg'],
                    'product_id': [l['product_id'], 'Prod'],
                    'product_uom_id': l['product_uom_id'],
                    'location_id': l['location_id'],
                    'location_dest_id': l['location_dest_id'],
                    'lot_id': [l['lot_id'], 'Lot'] if l.get('lot_id') else False,
                    'quantity': l['quantity'],
                    'quant_id': l['quant_id'],
                } for l in self.created_move_lines]
            p['moves'] = moves
            p['move_lines'] = move_lines
            return p
        if self.existing_by_origin:
            for p in self.existing_by_origin:
                if p.get('id') == picking_id:
                    cp = p.copy()
                    if picking_id in self.pickings_store:
                        cp['state'] = self.pickings_store[picking_id]['state']
                        ml_list = [self.move_lines_store[mlid] for mlid in self.pickings_store[picking_id].get('move_line_ids', []) if mlid in self.move_lines_store]
                        if ml_list:
                            cp['move_lines'] = ml_list
                    return cp
        return {
            'id': picking_id,
            'name': f'LGS/OUT/{picking_id}',
            'state': 'assigned',
            'origin': 'order-assistant:warehouse:tok-1:LGS',
            'location_id': [103, 'LGS/Stock/Row1'],
            'location_dest_id': [93, 's/s/2_/Froid'],
            'picking_type_id': 14,
            'moves': [],
            'move_lines': [],
        }


class AutoReserveGateway(FakeGateway):
    """Fake Odoo picking types configured with ``reservation_method='at_confirm'``.

    Odoo 18 reserves stock during ``picking.action_confirm`` for these picking
    types: it creates one ``stock.move.line`` per reserved quant/package,
    without a destination package. The transfer service must adopt those lines
    instead of creating a duplicate set.
    """

    def confirm_picking(self, picking_id: int) -> None:
        super().confirm_picking(picking_id)
        picking = self.pickings_store.get(picking_id)
        if not picking:
            return
        for move_id in list(picking.get('move_ids', [])):
            move = self.moves_store.get(move_id)
            if not move:
                continue
            product_id = move['product_id'][0]
            location_id = move['location_id']
            remaining = float(move['product_uom_qty'])
            candidates = [
                q for q in self.quants.values()
                if q['product_id'][0] == product_id
                and q['location_id'][0] == location_id
                and q.get('package_id')
                and float(q.get('quantity', 0)) > 0
            ]
            for quant in sorted(candidates, key=lambda q: q['id']):
                if remaining <= 0:
                    break
                qty = min(float(quant['quantity']), remaining)
                remaining -= qty
                self._add_reserved_line(picking, move_id, move, quant, qty)

    def _add_reserved_line(self, picking, move_id, move, quant, qty):
        mlid = self._next_mlid
        self._next_mlid += 1
        self.move_lines_store[mlid] = {
            'id': mlid,
            'move_id': move_id,
            'product_id': [quant['product_id'][0], 'Prod'],
            'package_id': [quant['package_id'][0], 'Pkg'],
            'result_package_id': False,
            'lot_id': quant['lot_id'],
            'location_id': quant['location_id'][0],
            'location_dest_id': move['location_dest_id'],
            'quantity': qty,
            'product_uom_id': move['product_uom'],
            'quant_id': None,
            'state': 'assigned',
        }
        picking.setdefault('move_line_ids', []).append(mlid)
        picking['state'] = 'assigned'


def make_request(token='tok-1', warehouse='LGS', picking_type_id=14, quant_id=1001,
                 product_id=101, product_name='Prod 1', package_id=501, lot_id=301,
                 location_id=103, quantity=10.0, uom_id=1):
    return WarehouseTransferRequest(
        warehouse=warehouse,
        picking_type_id=picking_type_id,
        lines=(
            TransferLine(
                quant_id=quant_id,
                product_id=product_id,
                product_name=product_name,
                package_id=package_id,
                lot_id=lot_id,
                source_location_id=location_id,
                quantity=quantity,
                uom_id=uom_id,
                warehouse=warehouse,
            ),
        ),
        request_token=token,
    )


class TestWarehouseTransferService(unittest.TestCase):
    def test_build_requests_groups_one_per_warehouse_and_is_deterministic(self):
        selected = {
            1002: pkg(1002, 'RDT', package_id=502),
            1001: pkg(1001, 'LGS', package_id=501),
            1003: pkg(1003, 'LGS', package_id=503),
        }
        requests = build_transfer_requests(selected, 'tok-1')
        self.assertEqual([r.warehouse for r in requests], ['LGS', 'RDT'])
        self.assertEqual([r.picking_type_id for r in requests], [14, 38])
        self.assertEqual([line.quant_id for line in requests[0].lines], [1001, 1003])
        self.assertEqual(requests[0].origin, 'order-assistant:warehouse:tok-1:LGS')

    def test_preflight_uses_quant_locations_and_picking_type_destination(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-1',
        )
        review = service.preflight([request])[0]
        self.assertEqual(review.source_location_ids, (103,))
        self.assertEqual(review.destination_location_id, 93)
        self.assertEqual(review.destination_location_name, 's/s/2_/Froid')
        self.assertFalse(review.blocked)

    def test_preflight_blocks_missing_destination_and_stale_quant(self):
        gateway = FakeGateway()
        gateway.quants[1001]['available_quantity'] = 2.0
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-1',
        )
        gateway.picking_types[14] = {'id': 14}
        review = service.preflight([request])[0]
        self.assertTrue(review.blocked)
        issues_text = ' '.join(review.issues).lower()
        self.assertIn('destination', issues_text)
        self.assertIn('quantité', issues_text)

    def test_preflight_exempts_own_origin_for_recovery(self):
        gateway = FakeGateway()
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-1',
        )
        gateway.active_transfers = [{'package_id': 501, 'picking_id': [900, 'LGS/OUT/1'], 'origin': request.origin}]
        service = WarehouseTransferService(gateway)
        review = service.preflight([request])[0]
        self.assertEqual(review.recovery_picking_id, 900)
        self.assertFalse(review.blocked)

    def test_common_source_location_uses_deepest_common_ancestor(self):
        locations = {
            103: {'id': 103, 'location_id': [28, 'LGS/Stock']},
            104: {'id': 104, 'location_id': [28, 'LGS/Stock']},
            28: {'id': 28, 'location_id': False},
        }
        self.assertEqual(common_source_location([103, 104], locations), 28)

    def test_execute_creates_one_picking_per_warehouse_and_assigns(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        lgs_req = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-1',
        )
        rdt_req = WarehouseTransferRequest(
            warehouse='RDT',
            picking_type_id=38,
            lines=(
                TransferLine(
                    quant_id=1002,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=502,
                    lot_id=302,
                    source_location_id=104,
                    quantity=20.0,
                    uom_id=1,
                    warehouse='RDT',
                ),
            ),
            request_token='tok-1',
        )
        results = service.execute([lgs_req, rdt_req])
        self.assertTrue(all(r.success for r in results))
        self.assertEqual(gateway.created_pickings[0]['picking_type_id'], 14)
        self.assertEqual(gateway.created_pickings[1]['picking_type_id'], 38)
        self.assertEqual(gateway.assign_calls, [900, 901])
        self.assertNotIn('button_validate', gateway.methods)

    def test_execute_groups_same_product_moves_but_keeps_package_lines(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=8148,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=822,
                    lot_id=301,
                    source_location_id=103,
                    quantity=216.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
                TransferLine(
                    quant_id=8149,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=859,
                    lot_id=301,
                    source_location_id=103,
                    quantity=252.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-2',
        )
        results = service.execute([request])
        self.assertTrue(results[0].success)
        self.assertEqual(len(gateway.created_moves), 1)
        self.assertEqual(gateway.created_moves[0]['product_uom_qty'], 468.0)
        self.assertEqual(len(gateway.created_move_lines), 2)
        self.assertEqual({l['package_id'] for l in gateway.created_move_lines}, {822, 859})

    def test_move_line_uses_exact_quant_and_preserves_package(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=8148,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=822,
                    lot_id=301,
                    source_location_id=103,
                    quantity=216.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-3',
        )
        service.execute([request])
        line = gateway.created_move_lines[0]
        self.assertEqual(line['quant_id'], 8148)
        self.assertEqual(line['location_id'], 103)
        self.assertEqual(line['location_dest_id'], 93)
        self.assertEqual(line['package_id'], 822)
        self.assertEqual(line['result_package_id'], 822)
        self.assertEqual(line['quantity'], 216.0)
        self.assertEqual(line['product_uom_id'], 1)

    def test_stale_quant_fails_preflight_without_writes(self):
        gateway = FakeGateway()
        gateway.quants[1001]['available_quantity'] = 0
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-4',
        )
        result = service.execute([request])[0]
        self.assertFalse(result.success)
        self.assertEqual(gateway.created_pickings, [])

    def test_execute_recovers_own_assigned_picking_without_duplicate(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-5',
        )
        gateway.existing_by_origin = [{
            'id': 950,
            'name': 'LGS/OUT/950',
            'state': 'assigned',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_lines': [{
                'id': 888,
                'package_id': [501, 'PACK-1'],
                'result_package_id': [501, 'PACK-1'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 93,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }]
        }]
        result = service.execute([request])[0]
        self.assertTrue(result.success)
        self.assertEqual(gateway.created_pickings, [])

    def test_execute_resumes_after_confirm_without_recreating_picking(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-6',
        )
        gateway.existing_by_origin = [{
            'id': 960,
            'name': 'LGS/OUT/960',
            'state': 'confirmed',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_ids': [5010],
            'move_line_ids': [],
            'moves': [{
                'id': 5010,
                'product_id': [101, 'Prod 1'],
                'product_uom_qty': 10.0,
                'product_uom': 1,
                'location_id': 103,
                'location_dest_id': 93,
            }],
            'move_lines': []
        }]
        gateway.pickings_store[960] = gateway.existing_by_origin[0]
        result = service.execute([request])[0]
        self.assertTrue(result.success)
        self.assertEqual(gateway.created_pickings, [])
        self.assertTrue(gateway.created_move_lines)

    def test_wrong_or_missing_line_in_readback_is_not_success(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-7',
        )
        gateway.snapshot_override = {
            'id': 970,
            'name': 'LGS/OUT/970',
            'state': 'assigned',
            'origin': request.origin,
            'move_lines': [{
                'id': 889,
                'package_id': [999, 'WRONG'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 93,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }]
        }
        self.assertFalse(service.execute([request])[0].success)

    def test_partial_failure_is_reported_per_warehouse(self):
        gateway = FakeGateway()
        gateway.fail_create_for = 'LGS'
        service = WarehouseTransferService(gateway)
        lgs_req = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=501,
                    lot_id=301,
                    source_location_id=103,
                    quantity=10.0,
                    uom_id=1,
                    warehouse='LGS',
                ),
            ),
            request_token='tok-8',
        )
        rdt_req = WarehouseTransferRequest(
            warehouse='RDT',
            picking_type_id=38,
            lines=(
                TransferLine(
                    quant_id=1002,
                    product_id=101,
                    product_name='Prod 1',
                    package_id=502,
                    lot_id=302,
                    source_location_id=104,
                    quantity=20.0,
                    uom_id=1,
                    warehouse='RDT',
                ),
            ),
            request_token='tok-8',
        )
        results = service.execute([lgs_req, rdt_req])
        self.assertEqual([r.success for r in results], [False, True])
        self.assertIsNotNone(results[1].picking_id)


    def test_execute_recovers_own_assigned_picking_when_quant_available_is_zero(self):
        gateway = FakeGateway()
        gateway.quants[1001]['available_quantity'] = 0.0
        service = WarehouseTransferService(gateway)
        request = make_request(token='tok-recovery-zero')
        gateway.existing_by_origin = [{
            'id': 950,
            'name': 'LGS/OUT/950',
            'state': 'assigned',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_lines': [{
                'id': 888,
                'package_id': [501, 'PACK-1'],
                'result_package_id': [501, 'PACK-1'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 93,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }],
        }]

        review = service.preflight([request])[0]
        self.assertFalse(review.blocked)
        self.assertEqual(review.recovery_picking_id, 950)

        result = service.execute([request])[0]
        self.assertTrue(result.success)
        self.assertEqual(gateway.created_pickings, [])

    def test_preflight_normalizes_raw_odoo_false_many2one_values(self):
        gateway = FakeGateway()
        gateway.quants[1003]['lot_id'] = False
        service = WarehouseTransferService(gateway)
        request = make_request(quant_id=1003, product_id=102, package_id=503, lot_id=None, quantity=5.0)

        review = service.preflight([request])[0]
        self.assertFalse(review.blocked)
        self.assertNotIn('Lot modifié', ' '.join(review.issues))

        gateway.quants[1003]['location_id'] = False
        gateway.quants[1003]['product_uom_id'] = False
        review = service.preflight([request])[0]
        issues = ' '.join(review.issues)
        self.assertIn('Emplacement modifié', issues)
        self.assertIn('UoM modifiée', issues)

    def test_preflight_blocks_changed_exact_location_within_same_warehouse(self):
        gateway = FakeGateway()
        gateway.locations[105] = {
            'id': 105,
            'complete_name': 'LGS/Stock/Row2',
            'location_id': [28, 'LGS/Stock'],
        }
        gateway.quants[1001]['location_id'] = [105, 'LGS/Stock/Row2']
        service = WarehouseTransferService(gateway)

        review = service.preflight([make_request()])[0]
        self.assertTrue(review.blocked)
        self.assertIn('Emplacement modifié', ' '.join(review.issues))

    def test_preflight_blocks_changed_uom(self):
        gateway = FakeGateway()
        gateway.quants[1001]['product_uom_id'] = [2, 'g']
        service = WarehouseTransferService(gateway)

        review = service.preflight([make_request()])[0]
        self.assertTrue(review.blocked)
        self.assertIn('UoM modifiée', ' '.join(review.issues))

    def test_preflight_blocks_changed_quantity_even_when_available_is_sufficient(self):
        gateway = FakeGateway()
        gateway.quants[1001]['quantity'] = 12.0
        gateway.quants[1001]['available_quantity'] = 12.0
        service = WarehouseTransferService(gateway)

        review = service.preflight([make_request(quantity=10.0)])[0]
        self.assertTrue(review.blocked)
        self.assertIn('Quantité modifiée', ' '.join(review.issues))

    def test_readback_wrong_line_destination_is_not_success(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = make_request(token='tok-dest')
        gateway.snapshot_override = {
            'id': 970,
            'name': 'LGS/OUT/970',
            'state': 'assigned',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_lines': [{
                'id': 889,
                'package_id': [501, 'PACK-1'],
                'result_package_id': [501, 'PACK-1'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 999,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }],
        }
        result = service.execute([request])[0]
        self.assertFalse(result.success)
        self.assertIn('Destination de ligne', result.error)

    def test_readback_wrong_header_destination_is_not_success(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = make_request(token='tok-header-dest')
        gateway.snapshot_override = {
            'id': 970,
            'name': 'LGS/OUT/970',
            'state': 'assigned',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [94, 's/s/1_/Froid'],
            'move_lines': [{
                'id': 889,
                'package_id': [501, 'PACK-1'],
                'result_package_id': [501, 'PACK-1'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 93,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }],
        }
        result = service.execute([request])[0]
        self.assertFalse(result.success)
        self.assertIn('Destination du picking', result.error)

    def test_readback_wrong_result_package_is_not_success(self):
        gateway = FakeGateway()
        service = WarehouseTransferService(gateway)
        request = make_request(token='tok-result-pkg')
        gateway.snapshot_override = {
            'id': 970,
            'name': 'LGS/OUT/970',
            'state': 'assigned',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_lines': [{
                'id': 889,
                'package_id': [501, 'PACK-1'],
                'result_package_id': [999, 'WRONG'],
                'product_id': [101, 'Prod 1'],
                'product_uom_id': 1,
                'location_id': 103,
                'location_dest_id': 93,
                'lot_id': [301, 'LOT-A'],
                'quantity': 10.0,
                'quant_id': 1001,
            }],
        }
        result = service.execute([request])[0]
        self.assertFalse(result.success)
        self.assertIn('Colis résultant', result.error)



    def test_preflight_uses_reserved_quantity_when_available_is_missing(self):
        gateway = FakeGateway()
        del gateway.quants[1001]['available_quantity']
        gateway.quants[1001]['reserved_quantity'] = 10.0
        service = WarehouseTransferService(gateway)

        review = service.preflight([make_request()])[0]
        self.assertTrue(review.blocked)
        self.assertIn('Quantité disponible insuffisante', ' '.join(review.issues))


class TestAutoReserveAtConfirm(unittest.TestCase):
    """Odoo 'at_confirm' picking types auto-create move lines during confirm.

    Regression: the service used to create its own package lines after
    ``action_confirm``, which doubled every line (and the quant reservations)
    and made the read-back verification fail on a perfectly valid picking.
    """

    def _two_package_lgs_request(self, token='tok-auto'):
        return WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=8148, product_id=101, product_name='Prod 1',
                    package_id=822, lot_id=301, source_location_id=103,
                    quantity=216.0, uom_id=1, warehouse='LGS',
                ),
                TransferLine(
                    quant_id=8149, product_id=101, product_name='Prod 1',
                    package_id=859, lot_id=301, source_location_id=103,
                    quantity=252.0, uom_id=1, warehouse='LGS',
                ),
            ),
            request_token=token,
        )

    def test_execute_adopts_auto_reserved_lines_instead_of_duplicating(self):
        gateway = AutoReserveGateway()
        # Reserve only the two reviewed packages at LGS/Stock/Row1.
        gateway.quants = {k: v for k, v in gateway.quants.items() if k in (8148, 8149)}
        service = WarehouseTransferService(gateway)

        result = service.execute([self._two_package_lgs_request()])[0]

        self.assertTrue(result.success, result.error)
        self.assertEqual(len(gateway.move_lines_store), 2)
        self.assertEqual(gateway.created_move_lines, [])
        packages = sorted(line['package_id'][0] for line in gateway.move_lines_store.values())
        self.assertEqual(packages, [822, 859])
        for line in gateway.move_lines_store.values():
            self.assertEqual(line['result_package_id'], line['package_id'][0])
        self.assertEqual(gateway.assign_calls, [900])

    def test_draft_recovery_adopts_auto_reserved_lines_after_confirm(self):
        gateway = AutoReserveGateway()
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001, product_id=101, product_name='Prod 1',
                    package_id=501, lot_id=301, source_location_id=103,
                    quantity=10.0, uom_id=1, warehouse='LGS',
                ),
            ),
            request_token='tok-draft',
        )
        gateway.existing_by_origin = [{
            'id': 960,
            'name': 'LGS/OUT/960',
            'state': 'draft',
            'origin': request.origin,
            'picking_type_id': 14,
            'location_dest_id': [93, 's/s/2_/Froid'],
            'move_ids': [5010],
            'move_line_ids': [],
            'moves': [{
                'id': 5010,
                'product_id': [101, 'Prod 1'],
                'product_uom_qty': 10.0,
                'product_uom': 1,
                'location_id': 103,
                'location_dest_id': 93,
            }],
            'move_lines': [],
        }]
        gateway.pickings_store[960] = gateway.existing_by_origin[0]
        gateway.moves_store[5010] = {
            'id': 5010,
            'product_id': [101, 'Prod 1'],
            'product_uom_qty': 10.0,
            'product_uom': 1,
            'location_id': 103,
            'location_dest_id': 93,
            'state': 'draft',
        }

        result = service.execute([request])[0]

        self.assertTrue(result.success, result.error)
        self.assertEqual(len(gateway.move_lines_store), 1)
        self.assertEqual(gateway.created_move_lines, [])
        line = next(iter(gateway.move_lines_store.values()))
        self.assertEqual(line['package_id'][0], 501)
        self.assertEqual(line['result_package_id'], 501)

    def test_manual_reservation_still_creates_the_reviewed_lines(self):
        gateway = FakeGateway()  # confirm does not auto-reserve here
        service = WarehouseTransferService(gateway)
        request = WarehouseTransferRequest(
            warehouse='LGS',
            picking_type_id=14,
            lines=(
                TransferLine(
                    quant_id=1001, product_id=101, product_name='Prod 1',
                    package_id=501, lot_id=301, source_location_id=103,
                    quantity=10.0, uom_id=1, warehouse='LGS',
                ),
            ),
            request_token='tok-manual',
        )

        result = service.execute([request])[0]

        self.assertTrue(result.success, result.error)
        self.assertEqual(len(gateway.created_move_lines), 1)
        line = gateway.created_move_lines[0]
        self.assertEqual(line['package_id'], 501)
        self.assertEqual(line['result_package_id'], 501)


if __name__ == '__main__':
    unittest.main()
