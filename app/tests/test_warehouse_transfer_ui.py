import unittest
import sys
import types

# Create fake streamlit module
fake_st = types.ModuleType('streamlit')
fake_st.session_state = {}
fake_st.success_calls = []
fake_st.error_calls = []
fake_st.warning_calls = []
fake_st.info_calls = []

button_returns = {}

def fake_button(label, key=None, disabled=False):
    return button_returns.get(label, False)

def fake_success(msg):
    fake_st.success_calls.append(msg)

def fake_error(msg):
    fake_st.error_calls.append(msg)

def fake_warning(msg):
    fake_st.warning_calls.append(msg)

def fake_info(msg):
    fake_st.info_calls.append(msg)

def fake_rerun():
    raise SystemExit("RERUN")

class FakeExpander:
    def __init__(self, label, expanded=True):
        self.label = label
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

fake_st.button = fake_button
fake_st.set_page_config = lambda *a, **kw: None
fake_st.cache_resource = lambda f: f
fake_st.cache_data = lambda f: f
fake_st.success = fake_success
fake_st.error = fake_error
fake_st.warning = fake_warning
fake_st.info = fake_info
fake_st.rerun = fake_rerun
fake_st.divider = lambda: None
fake_st.subheader = lambda *a, **kw: None
fake_st.write = lambda *a, **kw: None
fake_st.expander = FakeExpander

sys.modules['streamlit'] = fake_st

import tools.warehouse_transfer_ui as ui
from services.warehouse_transfer_service import WarehouseTransferRequest, WarehouseReview, TransferResult, TransferLine


class FakeTransferService:
    def __init__(self):
        self.preflight_called = False
        self.execute_called = False
        self.executed_requests = None
        self.fail_execute = False

    def preflight(self, requests):
        self.preflight_called = True
        return [
            WarehouseReview(
                warehouse=r.warehouse,
                picking_type_id=r.picking_type_id,
                destination_location_id=93,
                destination_location_name='Froid',
                source_location_ids=(103,),
                source_summary='LGS/Stock',
                package_count=len(r.lines),
                item_count=1,
                total_quantity=sum(l.quantity for l in r.lines),
                issues=(),
            ) for r in requests
        ]

    def execute(self, requests):
        self.execute_called = True
        self.executed_requests = requests
        results = []
        for r in requests:
            if self.fail_execute and r.warehouse == 'RDT':
                results.append(TransferResult(warehouse=r.warehouse, success=False, error="Erreur RDT"))
            else:
                results.append(TransferResult(warehouse=r.warehouse, success=True, picking_id=900, picking_name=f"{r.warehouse}/OUT/900", state="assigned"))
        return results


class TestWarehouseTransferUi(unittest.TestCase):
    def setUp(self):
        global button_returns
        button_returns.clear()
        fake_st.success_calls.clear()
        fake_st.error_calls.clear()
        fake_st.warning_calls.clear()
        fake_st.info_calls.clear()
        self.state = {}
        self.selected = {
            1001: {
                'quant_id': 1001,
                'warehouse': 'LGS',
                'product_id': 101,
                'product_name': 'Prod 1',
                'package_id': 501,
                'lot_id': 301,
                'location_id': 103,
                'quantity': 10.0,
                'product_uom_id': 1,
            }
        }
        self.service = FakeTransferService()

    def test_prepare_only_preflights_and_does_not_execute(self):
        button_returns['Préparer les transferts'] = True
        with self.assertRaises(SystemExit):
            ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)
        self.assertTrue(self.service.preflight_called)
        self.assertFalse(self.service.execute_called)
        self.assertIn('warehouse_transfer_review', self.state)

    def test_selection_change_invalidates_previous_review(self):
        fp_old = ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {'fingerprint': 'old_fp', 'requests': [], 'reviews': []}
        
        # Render without clicking prepare (review should be discarded due to fingerprint mismatch)
        ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)
        self.assertNotIn('warehouse_transfer_review', self.state)

    def test_confirm_uses_reviewed_requests_and_clears_successes(self):
        requests = [
            WarehouseTransferRequest(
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
        ]
        fp = ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {
            'fingerprint': fp,
            'token': 'tok-1',
            'requests': requests,
            'reviews': [],
        }
        button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)

        self.assertTrue(self.service.execute_called)
        self.assertEqual(self.service.executed_requests, requests)
        self.assertNotIn(1001, self.selected)

    def test_partial_success_keeps_failed_packages_and_token(self):
        selected_two = {
            1001: {'quant_id': 1001, 'warehouse': 'LGS', 'product_id': 101, 'product_name': 'Prod 1', 'package_id': 501, 'lot_id': 301, 'location_id': 103, 'quantity': 10.0, 'product_uom_id': 1},
            1002: {'quant_id': 1002, 'warehouse': 'RDT', 'product_id': 101, 'product_name': 'Prod 1', 'package_id': 502, 'lot_id': 302, 'location_id': 104, 'quantity': 20.0, 'product_uom_id': 1},
        }
        requests = [
            WarehouseTransferRequest(warehouse='LGS', picking_type_id=14, lines=(), request_token='tok-2'),
            WarehouseTransferRequest(warehouse='RDT', picking_type_id=38, lines=(), request_token='tok-2'),
        ]
        fp = ui.selection_fingerprint(selected_two)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-2', 'requests': requests, 'reviews': []}
        self.state['warehouse_transfer_token'] = 'tok-2'
        self.service.fail_execute = True
        button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            ui.render_warehouse_transfer_workflow(selected_two, self.service, self.state)

        # LGS success (quant 1001 removed), RDT failure (quant 1002 remains)
        self.assertNotIn(1001, selected_two)
        self.assertIn(1002, selected_two)
        self.assertIn('warehouse_transfer_token', self.state)

    def test_success_invalidates_transfer_and_package_caches(self):
        self.state['ext_wh_transfers'] = [1, 2]
        self.state['available_pkgs_101'] = [3, 4]
        requests = [WarehouseTransferRequest(warehouse='LGS', picking_type_id=14, lines=(), request_token='tok-3')]
        fp = ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-3', 'requests': requests, 'reviews': []}
        button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)

        self.assertNotIn('ext_wh_transfers', self.state)
        self.assertNotIn('available_pkgs_101', self.state)

    def test_results_still_render_when_selection_is_empty(self):
        self.state['warehouse_transfer_results'] = [
            TransferResult(warehouse='LGS', success=True, picking_id=900, picking_name='LGS/OUT/900', state='assigned')
        ]
        ui.render_warehouse_transfer_workflow({}, self.service, self.state)
        self.assertTrue(any('LGS/OUT/900' in call for call in fake_st.success_calls))


if __name__ == '__main__':
    unittest.main()
