import unittest

import pandas as pd

from data_connectors.inventory_service import (
    InventoryService,
    build_ext_wh_catalog,
    filter_external_warehouse_products,
    summarize_external_warehouse_products,
)


def package(quant_id, product_id, warehouse, package_id, lot_id, quantity,
            product_name='[323045] FRITE 517', location_id=28):
    return {
        'quant_id': quant_id, 'product_id': product_id, 'warehouse': warehouse,
        'package_id': package_id, 'package_name': f'PACK-{package_id}',
        'lot_id': lot_id, 'lot_name': f'LOT-{lot_id}' if lot_id else '',
        'quantity': quantity, 'uom': 'kg', 'product_uom_id': 1,
        'product_name': product_name, 'location_id': location_id,
        'location_name': f'{warehouse}/Stock',
    }


CATALOG = {900: {'itemcode': '323045', 'supplier': 'FRANSA', 'categorie': 'SURGELES'}}

PACKAGES = [
    package(1, 500, 'LGS', 501, 301, 216.0),
    package(2, 500, 'LGS', 502, 301, 216.0),
    package(3, 500, 'RDT', 503, 302, 10.0),
    package(4, 600, 'RDT', 504, None, 5.0, product_name='[324070] FILET DE POULET'),
    package(5, 500, 'BAD', 505, 303, 99.0),
]


def template_of(variant_id):
    return 900 if variant_id == 500 else None


class ExtWhCatalogTest(unittest.TestCase):
    def test_catalog_is_keyed_by_template_id_with_blank_fallbacks(self):
        masterdata = pd.DataFrame([
            {'itemid': 900, 'itemcode': '323045', 'supplier': 'FRANSA', 'categorie': 'SURGELES'},
            {'itemid': 901, 'itemcode': '324070', 'supplier': float('nan'), 'categorie': 'SURGELES'},
        ])
        catalog = build_ext_wh_catalog(masterdata)
        self.assertEqual(catalog[900], {'itemcode': '323045', 'supplier': 'FRANSA',
                                        'categorie': 'SURGELES'})
        self.assertEqual(catalog[901], {'itemcode': '324070', 'supplier': '',
                                        'categorie': 'SURGELES'})


class SummarizeExtWhTest(unittest.TestCase):
    def test_one_row_per_variant_with_warehouse_split_and_counts(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        self.assertEqual([r['variant_id'] for r in rows], [500, 600])
        lgs = rows[0]
        self.assertEqual(lgs['product_name'], '[323045] FRITE 517')
        self.assertEqual(lgs['itemcode'], '323045')
        self.assertEqual(lgs['supplier'], 'FRANSA')
        self.assertEqual(lgs['categorie'], 'SURGELES')
        self.assertEqual(lgs['package_count'], 3)
        self.assertEqual(lgs['lot_count'], 2)
        self.assertEqual(lgs['qty_lgs'], 432.0)
        self.assertEqual(lgs['qty_rdt'], 10.0)
        self.assertEqual(lgs['total_quantity'], 442.0)

    def test_variant_whose_template_is_unknown_is_kept_with_blanks(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        unknown = rows[1]
        self.assertEqual(unknown['product_name'], '[324070] FILET DE POULET')
        self.assertEqual(unknown['itemcode'], '')
        self.assertEqual(unknown['supplier'], '')
        self.assertEqual(unknown['categorie'], '')
        self.assertEqual(unknown['lot_count'], 0)
        self.assertEqual(unknown['qty_lgs'], 0.0)
        self.assertEqual(unknown['qty_rdt'], 5.0)

    def test_other_warehouses_are_ignored(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)
        self.assertEqual(sum(r['package_count'] for r in rows), 4)
        self.assertEqual(rows[0]['total_quantity'], 442.0)

    def test_empty_package_list(self):
        self.assertEqual(summarize_external_warehouse_products([], CATALOG, template_of=template_of), [])

    def test_template_of_defaults_to_no_join(self):
        rows = summarize_external_warehouse_products(PACKAGES, CATALOG)
        self.assertEqual(rows[0]['itemcode'], '')


class FilterExtWhTest(unittest.TestCase):
    def setUp(self):
        self.rows = summarize_external_warehouse_products(PACKAGES, CATALOG, template_of=template_of)

    def test_search_matches_code_or_name_case_insensitively(self):
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, 'frite')], [500])
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, ' 324070 ')], [600])

    def test_warehouse_filter_keeps_rows_with_stock_in_that_warehouse(self):
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, '', ('LGS',))], [500])
        self.assertEqual([r['variant_id'] for r in filter_external_warehouse_products(self.rows, '', ('RDT',))], [500, 600])

    def test_no_warehouse_selected_keeps_nothing(self):
        self.assertEqual(filter_external_warehouse_products(self.rows, '', ()), [])

    def test_empty_search_keeps_everything(self):
        self.assertEqual(len(filter_external_warehouse_products(self.rows, '')), 2)


class RecordingApi:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def extract_from_odoo(self, model, domain, fields):
        self.calls.append((model, domain, fields))
        return self.rows


class FakeCache:
    def __init__(self, rows):
        self._api = RecordingApi(rows)


class GetExternalWarehousePackagesTest(unittest.TestCase):
    def test_domain_is_server_side_filtered_on_warehouse_locations(self):
        rows = [{'id': 1, 'product_id': [500, '[323045] FRITE 517'],
                 'package_id': [501, 'PACK-501'], 'lot_id': [301, 'LOT-301'],
                 'location_id': [28, 'LGS/Stock'], 'quantity': 216.0,
                 'product_uom_id': [1, 'kg']}]
        service = InventoryService(FakeCache(rows))
        packages = service.get_external_warehouse_packages()
        model, domain, fields = service.odoo_api.calls[0]
        self.assertEqual(model, 'stock.quant')
        self.assertEqual(domain, [
            ['quantity', '>', 0],
            ['package_id', '!=', False],
            '|',
            ['location_id.complete_name', '=like', 'LGS/%'],
            ['location_id.complete_name', '=like', 'RDT/%'],
        ])
        for field in ('location_id', 'package_id', 'lot_id', 'product_uom_id'):
            self.assertIn(field, fields)
        self.assertEqual(packages[0]['warehouse'], 'LGS')
        self.assertEqual(packages[0]['quant_id'], 1)

    def test_rdt_f_location_is_classified_as_rdt(self):
        rows = [{'id': 2, 'product_id': [500, 'P'], 'package_id': [502, 'PACK-502'],
                 'lot_id': False, 'location_id': [44, 'RDT_F/Stock'], 'quantity': 5.0,
                 'product_uom_id': [1, 'kg']}]
        service = InventoryService(FakeCache(rows))
        self.assertEqual(service.get_external_warehouse_packages()[0]['warehouse'], 'RDT')


if __name__ == '__main__':
    unittest.main()
