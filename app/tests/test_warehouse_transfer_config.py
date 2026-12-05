import datetime as dt
import json
import unittest
from pathlib import Path
import sys

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.warehouse_config import WAREHOUSE_PICKING_TYPES, picking_type_ids
import utils.forecast_utils as fu
from data_connectors.inventory_service import extract_available_packages


class RecordingApi:
    def __init__(self):
        self.calls = []

    def extract_from_odoo(self, model, domain, fields):
        json.dumps(domain)
        self.calls.append((model, domain, fields))
        return []


QUANT = {
    "id": 1001,
    "product_id": [101, "[REF1] Product 1"],
    "package_id": [501, "PACK-001"],
    "location_id": [20, "LGS/Stock"],
    "lot_id": [301, "LOT-A"],
    "quantity": 25.0,
    "product_uom_id": [1, "kg"],
}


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
        package = extract_available_packages([QUANT])[0]
        self.assertEqual(package['location_id'], 20)
        self.assertEqual(package['lot_id'], 301)
        self.assertEqual(package['product_uom_id'], 1)


if __name__ == "__main__":
    unittest.main()
