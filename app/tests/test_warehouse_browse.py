import contextlib
import sys
import types
import unittest
from unittest import mock

import pandas as pd

from data_connectors.inventory_service import (
    InventoryService,
    build_ext_wh_catalog,
    compute_s2_stock,
    filter_external_warehouse_products,
    summarize_external_warehouse_products,
)
from tools.warehouse_browse import (
    filter_signature,
    load_item_packages,
    open_item_from_selection,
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
        self.assertEqual(lgs['tmpl_id'], 900)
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
        self.assertIsNone(unknown['tmpl_id'])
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


class ComputeS2StockTest(unittest.TestCase):
    QUANTS = [
        {'product_id': [500], 'location_id': [28, 's/s/2_/Froid'],
         'quantity': 100.0, 'warehouse_id': [1, 'SIS']},
        {'product_id': [500], 'location_id': [29, 's/s/2_/Stock'],
         'quantity': 50.0, 'warehouse_id': [1, 'SIS']},
        {'product_id': [500], 'location_id': [30, 's/s/2_/Froid'],
         'quantity': -20.0, 'warehouse_id': [1, 'SIS']},
        {'product_id': [500], 'location_id': [28, 'LGS/Stock'],
         'quantity': 999.0, 'warehouse_id': [1, 'SIS']},
        {'product_id': [600], 'location_id': [28, 's/s/2_/Froid'],
         'quantity': 5.0, 'warehouse_id': [1, 'SIS']},
        {'product_id': [700], 'location_id': [28, 's/s/2_/Froid'],
         'quantity': -7.0, 'warehouse_id': [2, 'other']},
    ]

    def test_sums_s2_locations_per_template_and_zeroes_internal_negatives(self):
        templates = {500: 900, 700: 901}
        totals = compute_s2_stock(self.QUANTS, lambda vid: templates.get(vid))
        self.assertEqual(totals, {900: 150.0, 901: -7.0})

    def test_empty_quants(self):
        self.assertEqual(compute_s2_stock([], lambda vid: 900), {})


class RecordingApi:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def extract_from_odoo(self, model, domain, fields):
        self.calls.append((model, domain, fields))
        return self.rows


class FakeVariants:
    def by_id(self, variant_id):
        return {'id': 900} if variant_id == 500 else None


class FakeCache:
    def __init__(self, rows):
        self._api = RecordingApi(rows)
        self.variants = FakeVariants()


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
            ['location_id.complete_name', '=like', 'LGS%'],
            ['location_id.complete_name', '=like', 'RDT%'],
        ])
        for field in ('location_id', 'package_id', 'lot_id', 'product_uom_id'):
            self.assertIn(field, fields)
        self.assertEqual(packages[0]['warehouse'], 'LGS')
        self.assertEqual(packages[0]['quant_id'], 1)

    def test_s2_stock_read_is_filtered_on_the_s2_locations(self):
        rows = [{'id': 1, 'product_id': [500, 'P'], 'location_id': [28, 's/s/2_/Froid'],
                 'quantity': 120.0, 'warehouse_id': [1, 'SIS']}]
        service = InventoryService(FakeCache(rows))
        totals = service.get_s2_stock([500])
        self.assertEqual(totals, {900: 120.0})
        model, domain, fields = service.odoo_api.calls[0]
        self.assertEqual(model, 'stock.quant')
        self.assertEqual(domain, [
            ['product_id', 'in', [500]],
            ['location_id.complete_name', '=like', 's/s/2_%'],
        ])
        self.assertIn('warehouse_id', fields)

    def test_s2_stock_without_variants_does_not_query(self):
        service = InventoryService(FakeCache([]))
        self.assertEqual(service.get_s2_stock([]), {})
        self.assertEqual(service.odoo_api.calls, [])

    def test_rdt_f_location_is_classified_as_rdt(self):
        rows = [{'id': 2, 'product_id': [500, 'P'], 'package_id': [502, 'PACK-502'],
                 'lot_id': False, 'location_id': [44, 'RDT_F/Stock'], 'quantity': 5.0,
                 'product_uom_id': [1, 'kg']}]
        service = InventoryService(FakeCache(rows))
        self.assertEqual(service.get_external_warehouse_packages()[0]['warehouse'], 'RDT')


class SignatureTest(unittest.TestCase):
    def test_signature_is_stable_trimmed_and_order_insensitive(self):
        self.assertEqual(filter_signature('Frite ', ['RDT', 'LGS']),
                         filter_signature('frite', ['LGS', 'RDT']))
        self.assertNotEqual(filter_signature('frite', ['LGS', 'RDT']),
                            filter_signature('filt', ['LGS', 'RDT']))


class OpenItemTest(unittest.TestCase):
    ROWS = [{'variant_id': 500}, {'variant_id': 600}]

    def test_returns_the_selected_row(self):
        self.assertEqual(open_item_from_selection([1], self.ROWS), self.ROWS[1])

    def test_no_or_out_of_range_selection_returns_none(self):
        self.assertIsNone(open_item_from_selection([], self.ROWS))
        self.assertIsNone(open_item_from_selection([5], self.ROWS))


class LoadItemPackagesTest(unittest.TestCase):
    class Service:
        def __init__(self, calls):
            self.calls = calls

        def get_orderable_packages(self, variant_id=None, excluded_package_ids=None):
            self.calls.append((variant_id, excluded_package_ids))
            return [{'quant_id': 7, 'package_id': 501}]

    def test_caches_packages_and_transfers_and_excludes_in_transit(self):
        state = {'selected_packages': {}}
        calls = []
        transfers = [{'package_id': [501, 'PACK'], 'product_id': [500, 'P'], 'quantity': 10.0}]
        packages, summary = load_item_packages(
            500, self.Service(calls), lambda: transfers, state)
        self.assertEqual(calls, [(500, {501})])
        self.assertEqual(packages, [{'quant_id': 7, 'package_id': 501}])
        self.assertEqual(summary, {'package_count': 1, 'total_quantity': 10.0})
        self.assertIn('available_pkgs_500', state)
        self.assertEqual(state['ext_wh_transfers'], transfers)

        packages2, _ = load_item_packages(
            500, self.Service(calls), lambda: self.fail('transfers must be cached'), state)
        self.assertEqual(packages2, packages)
        self.assertEqual(len(calls), 1)


class _FakeStreamlitState:
    def reset(self):
        self.text_input_value = ''
        self.multiselect_value = ['LGS', 'RDT']
        self.button_returns = {}
        self.selection = []
        self.dataframe_calls = []
        self.info_calls = []
        self.editor_transform = None
        self.editor_calls = []
        self.editor_kwargs = {}

    def text_input(self, label, **kwargs):
        return self.text_input_value

    def multiselect(self, label, options, **kwargs):
        return self.multiselect_value

    def columns(self, spec):
        return [contextlib.nullcontext() for _ in spec]

    def button(self, label, **kwargs):
        return self.button_returns.get(label, False)

    def caption(self, text):
        pass

    def info(self, text):
        self.info_calls.append(text)

    def dataframe(self, data, **kwargs):
        self.dataframe_calls.append((data, kwargs))
        return types.SimpleNamespace(selection={'rows': self.selection})

    def rerun(self):
        raise SystemExit('RERUN')

    def subheader(self, text):
        pass

    def data_editor(self, data, **kwargs):
        self.editor_calls.append(data)
        self.editor_kwargs.update(kwargs)
        if self.editor_transform is not None:
            return self.editor_transform(data)
        return data


class _PanelTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = _FakeStreamlitState()
        cls.fake_st = types.ModuleType('streamlit')
        for name in ('text_input', 'multiselect', 'columns', 'button', 'caption',
                     'dataframe', 'info', 'rerun', 'subheader', 'data_editor'):
            setattr(cls.fake_st, name, getattr(cls.fake, name))
        cls._patcher = mock.patch.dict(sys.modules, {'streamlit': cls.fake_st})
        cls._patcher.start()
        import tools.warehouse_browse_ui as ui
        cls.ui = ui

    @classmethod
    def tearDownClass(cls):
        cls._patcher.stop()
        sys.modules.pop('tools.warehouse_browse_ui', None)

    def setUp(self):
        self.fake.reset()
        self.state = {'selected_packages': {}}


class BrowsePanelTest(_PanelTestCase):

    ROWS = [
        {'variant_id': 500, 'product_name': '[323045] FRITE 517', 'itemcode': '323045',
         'supplier': 'FRANSA', 'categorie': 'SURGELES', 'package_count': 3,
         'lot_count': 2, 'qty_lgs': 432.0, 'qty_rdt': 10.0, 's2': 1234.0,
         'total_quantity': 442.0},
        {'variant_id': 600, 'product_name': '[324070] FILET DE POULET', 'itemcode': '324070',
         'supplier': '', 'categorie': '', 'package_count': 1, 'lot_count': 0,
         'qty_lgs': 0.0, 'qty_rdt': 5.0, 's2': None, 'total_quantity': 5.0},
    ]

    def setUp(self):
        self.fake.reset()
        self.state = {'selected_packages': {}}

    def test_renders_the_filtered_table_and_returns_the_opened_row(self):
        self.fake.text_input_value = 'frite'
        self.fake.multiselect_value = ['LGS']
        self.fake.selection = [0]
        opened = self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertEqual(opened['variant_id'], 500)
        self.assertEqual(self.state['wh_browse_item'], 500)
        data, kwargs = self.fake.dataframe_calls[-1]
        self.assertEqual(len(data), 1)
        self.assertIn('Stock S2', data.columns)
        self.assertEqual(data.iloc[0]['Stock S2'], 1234.0)
        self.assertNotIn('Qté totale', data.columns)
        self.assertTrue(kwargs['key'].startswith('browse_wh_'))
        self.assertEqual(kwargs['selection_mode'], 'single-row')
        self.assertEqual(kwargs['on_select'], 'rerun')

    def test_table_key_changes_with_the_filter_so_a_stale_row_index_cannot_retarget(self):
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        first_key = self.fake.dataframe_calls[-1][1]['key']
        self.fake.text_input_value = 'frite'
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        second_key = self.fake.dataframe_calls[-1][1]['key']
        self.assertNotEqual(first_key, second_key)

    def test_table_key_changes_when_the_rows_change_so_a_refresh_cannot_retarget(self):
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        first_key = self.fake.dataframe_calls[-1][1]['key']
        self.ui.render_browse_panel(self.ROWS[:1], self.state, on_refresh=lambda: None)
        second_key = self.fake.dataframe_calls[-1][1]['key']
        self.assertNotEqual(first_key, second_key)

    def test_open_item_survives_a_filter_that_no_longer_matches_it(self):
        self.fake.selection = [1]  # variant 600
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.fake.selection = []
        self.fake.text_input_value = 'frite'  # only variant 500 matches now
        opened = self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertEqual(opened['variant_id'], 600)

    def test_close_action_clears_the_open_item(self):
        self.state['wh_browse_item'] = 500
        self.fake.button_returns[self.ui.CLOSE_LABEL] = True
        self.assertIsNone(self.ui.render_browse_panel(
            self.ROWS, self.state, on_refresh=lambda: None))
        self.assertNotIn('wh_browse_item', self.state)

    def test_no_selection_opens_nothing(self):
        self.fake.selection = []
        self.assertIsNone(self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None))

    def test_rows_cached_before_the_s2_column_still_render(self):
        rows = [{'variant_id': 500, 'product_name': 'X', 'itemcode': '',
                 'supplier': '', 'categorie': '', 'package_count': 1,
                 'lot_count': 0, 'qty_lgs': 1.0, 'qty_rdt': 0.0}]
        self.ui.render_browse_panel(rows, self.state, on_refresh=lambda: None)
        data, _kwargs = self.fake.dataframe_calls[-1]
        self.assertIn('Stock S2', data.columns)

    def test_empty_filter_shows_an_info_and_an_empty_table(self):
        self.fake.text_input_value = 'zzz'
        self.ui.render_browse_panel(self.ROWS, self.state, on_refresh=lambda: None)
        self.assertTrue(any('Aucun article' in str(c) for c in self.fake.info_calls))
        data, _kwargs = self.fake.dataframe_calls[-1]
        self.assertEqual(len(data), 0)

    def test_refresh_click_calls_the_callback_and_skips_the_table(self):
        called = []
        self.fake.button_returns[self.ui.REFRESH_LABEL] = True
        self.assertIsNone(self.ui.render_browse_panel(
            self.ROWS, self.state, on_refresh=lambda: called.append(True)))
        self.assertEqual(called, [True])
        self.assertEqual(self.fake.dataframe_calls, [])


class ItemPackagesTest(_PanelTestCase):
    PKG = {'quant_id': 1, 'warehouse': 'LGS', 'package_id': 501, 'package_name': 'PACK-501',
           'lot_id': 301, 'lot_name': 'LOT-301', 'quantity': 216.0, 'uom': 'kg',
           'product_id': 500, 'product_name': '[323045] FRITE 517',
           'location_id': 28, 'location_name': 'LGS/Stock', 'product_uom_id': 1}

    def test_selecting_a_package_adds_it_to_selected_packages(self):
        self.fake.editor_transform = lambda df: df.assign(Sélectionné=df['Colis'] == 'PACK-501')
        self.ui.render_item_packages(500, '[323045] FRITE 517', [self.PKG],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertIn(1, self.state['selected_packages'])
        self.assertEqual(self.state['selected_packages'][1]['package_id'], 501)
        self.assertEqual(self.fake.editor_kwargs['key'], 'editor_pkgs_500')

    def test_deselecting_removes_the_package(self):
        self.state['selected_packages'][1] = self.PKG
        self.fake.editor_transform = lambda df: df.assign(Sélectionné=False)
        self.ui.render_item_packages(500, 'X', [self.PKG],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertNotIn(1, self.state['selected_packages'])

    def test_empty_package_list_shows_info(self):
        self.ui.render_item_packages(500, 'X', [],
                                     {'package_count': 0, 'total_quantity': 0.0}, self.state)
        self.assertTrue(any('Aucun colis' in str(c) for c in self.fake.info_calls))
        self.assertEqual(self.fake.editor_calls, [])

    def test_in_transit_banner_is_rendered(self):
        self.ui.render_item_packages(500, 'X', [],
                                     {'package_count': 2, 'total_quantity': 15.0}, self.state)
        self.assertTrue(any('En cours de transfert' in str(c) for c in self.fake.info_calls))


if __name__ == '__main__':
    unittest.main()
