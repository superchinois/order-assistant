"""Warehouses page: the browse panel must render without the Excel report.

The page runs a lot of module-level Streamlit code, so this test patches the
real ``streamlit`` attributes and ``utils.config_utils.init_odoo_cache`` before
importing ``tools.warehouses`` (same approach as tests/test_suppliers_sync_page.py).
"""
import contextlib
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from data_connectors.inventory_service import InventoryService

PACKAGE = {
    'quant_id': 1, 'product_id': 500, 'warehouse': 'LGS', 'package_id': 501,
    'package_name': 'PACK-501', 'lot_id': 301, 'lot_name': 'LOT-301',
    'quantity': 216.0, 'uom': 'kg', 'product_uom_id': 1,
    'product_name': '[323045] FRITE 517', 'location_id': 28,
    'location_name': 'LGS/Stock',
}
MASTERDATA = pd.DataFrame([
    {'itemid': 900, 'itemcode': '323045', 'supplier': 'FRANSA', 'categorie': 'SURGELES'},
])


class FakeVariants:
    @staticmethod
    def by_id(variant_id):
        return {'id': 900} if variant_id == 500 else None


class FakePageStreamlit:
    def __init__(self):
        self.dataframe_calls = []
        self.info_calls = []
        self.radio_value = 'Stock entrepôt externe'
        self.buttons = {}

    def set_page_config(self, *args, **kwargs):
        pass

    def title(self, *args, **kwargs):
        pass

    def write(self, *args, **kwargs):
        pass

    def caption(self, *args, **kwargs):
        pass

    def divider(self, *args, **kwargs):
        pass

    def subheader(self, *args, **kwargs):
        pass

    def success(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def rerun(self, *args, **kwargs):
        pass

    def spinner(self, *args, **kwargs):
        return contextlib.nullcontext()

    def expander(self, *args, **kwargs):
        return contextlib.nullcontext()

    def button(self, label, *args, **kwargs):
        return self.buttons.get(label, False)

    def download_button(self, *args, **kwargs):
        return False

    def radio(self, *args, **kwargs):
        return self.radio_value

    def text_input(self, *args, **kwargs):
        return ''

    def multiselect(self, *args, **kwargs):
        return ['LGS', 'RDT']

    def columns(self, spec):
        if isinstance(spec, int):
            spec = list(range(spec))
        return [contextlib.nullcontext() for _ in spec]

    def dataframe(self, data, **kwargs):
        self.dataframe_calls.append((data, kwargs))
        return SimpleNamespace(selection={'rows': []})

    def data_editor(self, data, **kwargs):
        return data

    def plotly_chart(self, *args, **kwargs):
        return SimpleNamespace(selection={'points': []})

    def info(self, text, *args, **kwargs):
        self.info_calls.append(text)


class WarehousesPageTest(unittest.TestCase):
    def setUp(self):
        import streamlit
        import utils.config_utils as config_utils

        self.st = FakePageStreamlit()
        patchers = [
            mock.patch.object(
                config_utils, 'init_odoo_cache',
                lambda: SimpleNamespace(_api=object(), variants=FakeVariants())),
            mock.patch.object(InventoryService, 'get_masterdata',
                              lambda self: MASTERDATA),
            mock.patch.object(InventoryService, 'get_external_warehouse_packages',
                              lambda self: [dict(PACKAGE)]),
            mock.patch.object(InventoryService, 'get_s2_stock',
                              lambda self, variant_ids: {900: 1234.0}),
        ]
        for name in ('set_page_config', 'title', 'write', 'caption', 'divider',
                     'subheader', 'success', 'error', 'warning', 'rerun', 'spinner',
                     'expander', 'button', 'download_button', 'radio', 'text_input',
                     'multiselect', 'columns', 'dataframe', 'data_editor',
                     'plotly_chart', 'info'):
            patchers.append(mock.patch.object(streamlit, name, getattr(self.st, name)))
        patchers.append(mock.patch.object(streamlit, 'session_state', {}))
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

        sys.modules.pop('tools.warehouses', None)
        self.addCleanup(sys.modules.pop, 'tools.warehouses', None)

    def _load(self):
        return importlib.import_module('tools.warehouses')

    def test_browse_mode_renders_the_stock_table_without_report_data(self):
        self._load()
        keys = [kwargs.get('key', '') for _data, kwargs in self.st.dataframe_calls]
        self.assertTrue(any(key.startswith('browse_wh_') for key in keys))
        data, _kwargs = self.st.dataframe_calls[-1]
        self.assertIn('Stock S2', data.columns)
        self.assertEqual(data.iloc[0]['Stock S2'], 1234.0)
        self.assertNotIn('Qté totale', data.columns)
        infos = [str(info) for info in self.st.info_calls]
        self.assertFalse(any('Sélectionnez un ou plusieurs fournisseurs' in info
                             for info in infos))

    def test_report_mode_without_report_data_keeps_the_existing_info(self):
        self.st.radio_value = 'Rapport de couverture'
        page = self._load()
        self.assertEqual(page.REPORT_MODE, 'Rapport de couverture')
        infos = [str(info) for info in self.st.info_calls]
        self.assertTrue(any('Générez le rapport Excel' in info for info in infos))
        keys = [kwargs.get('key', '') for _data, kwargs in self.st.dataframe_calls]
        self.assertFalse(any(key.startswith('browse_wh_') for key in keys))


if __name__ == '__main__':
    unittest.main()
