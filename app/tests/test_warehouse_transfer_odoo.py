import unittest
import json
from services.warehouse_transfer_odoo import OdooWarehouseGateway


class RecordingApi:
    def __init__(self):
        self.calls = []
        self.read_calls = []

    def extract_from_odoo(self, model, domain, fields):
        json.dumps(domain)
        self.read_calls.append((model, domain, fields))
        return []

    def o_execute(self, model, method, params, context=None):
        self.calls.append((model, method, params))
        if method == 'create':
            return 900
        return True


class FakeCache:
    def __init__(self):
        self._api = RecordingApi()


class TestWarehouseTransferOdoo(unittest.TestCase):
    def test_create_moves_uses_one_create_per_record(self):
        cache = FakeCache()
        gateway = OdooWarehouseGateway(cache)
        gateway.create_moves([{'product_id': 1}, {'product_id': 2}])
        self.assertEqual(cache._api.calls, [
            ('stock.move', 'create', [{'product_id': 1}]),
            ('stock.move', 'create', [{'product_id': 2}]),
        ])

    def test_confirm_and_assign_use_standard_picking_methods(self):
        cache = FakeCache()
        gateway = OdooWarehouseGateway(cache)
        gateway.confirm_picking(900)
        gateway.assign_picking(900)
        self.assertEqual(cache._api.calls, [
            ('stock.picking', 'action_confirm', [[900]]),
            ('stock.picking', 'action_assign', [[900]]),
        ])
        self.assertNotIn('button_validate', [c[1] for c in cache._api.calls])

    def test_write_move_lines_uses_one_write_call(self):
        cache = FakeCache()
        gateway = OdooWarehouseGateway(cache)
        gateway.write_move_lines([11, 12], {'result_package_id': 822})
        self.assertEqual(cache._api.calls, [
            ('stock.move.line', 'write', [[11, 12], {'result_package_id': 822}]),
        ])

    def test_quant_read_requests_reservation_fields(self):
        cache = FakeCache()
        gateway = OdooWarehouseGateway(cache)
        gateway.get_quants([8148])
        model, domain, fields = cache._api.read_calls[0]
        self.assertEqual(model, 'stock.quant')
        self.assertIn('available_quantity', fields)
        self.assertIn('reserved_quantity', fields)

    def test_active_package_transfers_excludes_done_and_cancelled(self):
        cache = FakeCache()
        gateway = OdooWarehouseGateway(cache)
        gateway.find_active_package_transfers([822], (14, 38))
        domain = cache._api.read_calls[0][1]
        self.assertIn(['picking_id.state', 'not in', ['done', 'cancel']], domain)
        self.assertIn(['package_id', 'in', [822]], domain)


if __name__ == '__main__':
    unittest.main()
