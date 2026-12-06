import unittest

import pandas as pd

from data_connectors.sales_service import SalesService, convert_to_tmpl_id

TREND_COLUMNS = [
    'item_id', 'itemcode', 'dscription', '7d', 'prev7d', '14d', 'prev14d',
    'daily_sales_last_6d',
]


class FakeVariants:
    """Mimics odoo_client's ByIdObject: unknown ids return default (None)."""

    def __init__(self, mapping):
        self._mapping = mapping

    def by_id(self, id, default=None):
        return self._mapping.get(id, default)

    def values(self):
        return []


class FakeOdooCache:
    def __init__(self, variant_to_item):
        self._api = object()
        self.variants = FakeVariants(variant_to_item)


class EmptySalesDao:
    def find_query(self, query):
        return pd.DataFrame(columns=['item_id', 'docdate', 'quantity'])

    def apply_aggregate(self, *args):
        return iter([])


class TestGetSalesAndTrendsEmpty(unittest.TestCase):
    def test_returns_empty_trend_schema_when_mongo_has_no_sales(self):
        service = SalesService(FakeOdooCache({}), EmptySalesDao())

        trends = service.get_sales_and_trends()

        self.assertTrue(trends.empty)
        self.assertEqual(list(trends.columns), TREND_COLUMNS)


class TestConvertToTmplId(unittest.TestCase):
    def test_skips_variant_ids_missing_from_odoo_cache(self):
        # Mongo can keep sales rows for products deleted/archived in Odoo.
        odoo_cache = FakeOdooCache({
            10: {'id': 100},
            20: {'id': 200},
        })

        result = convert_to_tmpl_id(odoo_cache, [10, 5825, 20])

        self.assertEqual(result, [100, 200])


if __name__ == "__main__":
    unittest.main()
