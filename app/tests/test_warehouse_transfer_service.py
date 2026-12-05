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
            1001: {'id': 1001, 'product_id': [101, 'Prod 1'], 'package_id': [501, 'PACK-1'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': [301, 'LOT-A'], 'quantity': 10.0, 'available_quantity': 10.0, 'product_uom_id': [1, 'kg']},
            1002: {'id': 1002, 'product_id': [101, 'Prod 1'], 'package_id': [502, 'PACK-2'], 'location_id': [104, 'RDT/Stock/Row1'], 'lot_id': [302, 'LOT-B'], 'quantity': 20.0, 'available_quantity': 20.0, 'product_uom_id': [1, 'kg']},
            1003: {'id': 1003, 'product_id': [102, 'Prod 2'], 'package_id': [503, 'PACK-3'], 'location_id': [103, 'LGS/Stock/Row1'], 'lot_id': None, 'quantity': 5.0, 'available_quantity': 5.0, 'product_uom_id': [1, 'kg']},
        }
        self.locations = {
            103: {'id': 103, 'complete_name': 'LGS/Stock/Row1', 'location_id': [28, 'LGS/Stock']},
            104: {'id': 104, 'complete_name': 'RDT/Stock/Row1', 'location_id': [29, 'RDT/Stock']},
            28: {'id': 28, 'complete_name': 'LGS/Stock', 'location_id': False},
            29: {'id': 29, 'complete_name': 'RDT/Stock', 'location_id': False},
        }
        self.active_transfers = []

    def get_picking_type(self, picking_type_id):
        return self.picking_types.get(picking_type_id)

    def get_quants(self, quant_ids):
        return [self.quants[qid] for qid in quant_ids if qid in self.quants]

    def get_locations(self, location_ids):
        return [self.locations[lid] for lid in location_ids if lid in self.locations]

    def find_active_package_transfers(self, package_ids, picking_type_ids):
        return self.active_transfers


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


if __name__ == '__main__':
    unittest.main()
