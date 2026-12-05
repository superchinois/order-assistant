import unittest
import sys
import types
from unittest import mock

class TestWarehouseTransferUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake_st = types.ModuleType('streamlit')
        cls.fake_st.session_state = {}
        cls.fake_st.success_calls = []
        cls.fake_st.error_calls = []
        cls.fake_st.warning_calls = []
        cls.fake_st.info_calls = []

        cls.button_returns = {}

        def fake_button(label, key=None, disabled=False):
            return cls.button_returns.get(label, False)

        def fake_success(msg):
            cls.fake_st.success_calls.append(msg)

        def fake_error(msg):
            cls.fake_st.error_calls.append(msg)

        def fake_warning(msg):
            cls.fake_st.warning_calls.append(msg)

        def fake_info(msg):
            cls.fake_st.info_calls.append(msg)

        def fake_rerun():
            raise SystemExit("RERUN")

        class FakeExpander:
            def __init__(self, label, expanded=True):
                self.label = label
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        cls.fake_st.button = fake_button
        cls.fake_st.set_page_config = lambda *a, **kw: None
        cls.fake_st.cache_resource = lambda f: f
        cls.fake_st.cache_data = lambda f: f
        cls.fake_st.success = fake_success
        cls.fake_st.error = fake_error
        cls.fake_st.warning = fake_warning
        cls.fake_st.info = fake_info
        cls.fake_st.rerun = fake_rerun
        cls.fake_st.divider = lambda: None
        cls.fake_st.subheader = lambda *a, **kw: None
        cls.fake_st.write = lambda *a, **kw: None
        cls.fake_st.expander = FakeExpander

        cls._streamlit_patcher = mock.patch.dict(sys.modules, {'streamlit': cls.fake_st})
        cls._streamlit_patcher.start()

        import tools.warehouse_transfer_ui as ui
        cls.ui = ui

    @classmethod
    def tearDownClass(cls):
        cls._streamlit_patcher.stop()
        sys.modules.pop('tools.warehouse_transfer_ui', None)

    def setUp(self):
        self.button_returns.clear()
        self.fake_st.success_calls.clear()
        self.fake_st.error_calls.clear()
        self.fake_st.warning_calls.clear()
        self.fake_st.info_calls.clear()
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
        self.button_returns['Préparer les transferts'] = True
        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)
        self.assertTrue(self.service.preflight_called)
        self.assertFalse(self.service.execute_called)
        self.assertIn('warehouse_transfer_review', self.state)

    def test_selection_change_invalidates_previous_review(self):
        fp_old = self.ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {'fingerprint': 'old_fp', 'requests': [], 'reviews': []}
        
        # Render without clicking prepare (review should be discarded due to fingerprint mismatch)
        self.ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)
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
        fp = self.ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {
            'fingerprint': fp,
            'token': 'tok-1',
            'requests': requests,
            'reviews': [],
        }
        self.button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)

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
        fp = self.ui.selection_fingerprint(selected_two)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-2', 'requests': requests, 'reviews': []}
        self.state['warehouse_transfer_token'] = 'tok-2'
        self.service.fail_execute = True
        self.button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(selected_two, self.service, self.state)

        # LGS success (quant 1001 removed), RDT failure (quant 1002 remains)
        self.assertNotIn(1001, selected_two)
        self.assertIn(1002, selected_two)
        self.assertIn('warehouse_transfer_token', self.state)

    def test_success_invalidates_transfer_and_package_caches(self):
        self.state['ext_wh_transfers'] = [1, 2]
        self.state['available_pkgs_101'] = [3, 4]
        requests = [WarehouseTransferRequest(warehouse='LGS', picking_type_id=14, lines=(), request_token='tok-3')]
        fp = self.ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-3', 'requests': requests, 'reviews': []}
        self.button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)

        self.assertNotIn('ext_wh_transfers', self.state)
        self.assertNotIn('available_pkgs_101', self.state)

    def test_results_still_render_when_selection_is_empty(self):
        self.state['warehouse_transfer_results'] = [
            TransferResult(warehouse='LGS', success=True, picking_id=900, picking_name='LGS/OUT/900', state='assigned')
        ]
        self.ui.render_warehouse_transfer_workflow({}, self.service, self.state)
        self.assertTrue(any('LGS/OUT/900' in call for call in self.fake_st.success_calls))


    def test_partial_success_second_render_preserves_retry_origin_then_edit_resets(self):
        selected_two = {
            1001: {'quant_id': 1001, 'warehouse': 'LGS', 'product_id': 101, 'product_name': 'Prod 1', 'package_id': 501, 'lot_id': 301, 'location_id': 103, 'quantity': 10.0, 'product_uom_id': 1},
            1002: {'quant_id': 1002, 'warehouse': 'RDT', 'product_id': 101, 'product_name': 'Prod 1', 'package_id': 502, 'lot_id': 302, 'location_id': 104, 'quantity': 20.0, 'product_uom_id': 1},
        }
        requests = [
            WarehouseTransferRequest(warehouse='LGS', picking_type_id=14, lines=(), request_token='tok-2'),
            WarehouseTransferRequest(warehouse='RDT', picking_type_id=38, lines=(), request_token='tok-2'),
        ]
        fp = self.ui.selection_fingerprint(selected_two)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-2', 'requests': requests, 'reviews': []}
        self.state['warehouse_transfer_token'] = 'tok-2'
        self.service.fail_execute = True
        self.button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(selected_two, self.service, self.state)

        self.assertEqual(self.state['warehouse_transfer_token'], 'tok-2')
        self.assertEqual(self.state['warehouse_transfer_retry']['token'], 'tok-2')

        # Second render after the automatic successful-package cleanup must
        # keep the retry token and origin for the failed warehouse.
        self.button_returns['Confirmer et créer les transferts'] = False
        self.ui.render_warehouse_transfer_workflow(selected_two, self.service, self.state)
        self.assertEqual(self.state.get('warehouse_transfer_token'), 'tok-2')
        review = self.state.get('warehouse_transfer_review')
        self.assertIsNotNone(review)
        self.assertEqual([r.warehouse for r in review['requests']], ['RDT'])
        self.assertTrue(all(r.request_token == 'tok-2' for r in review['requests']))

        # A genuine user edit to the remaining selection rotates the token.
        selected_two[1002] = dict(selected_two[1002], quantity=21.0)
        self.ui.render_warehouse_transfer_workflow(selected_two, self.service, self.state)
        self.assertNotEqual(self.state.get('warehouse_transfer_token'), 'tok-2')
        self.assertNotIn('warehouse_transfer_retry', self.state)

    def test_failed_execution_still_invalidates_transfer_and_package_caches(self):
        selected_rdt = {
            1002: {'quant_id': 1002, 'warehouse': 'RDT', 'product_id': 101, 'product_name': 'Prod 1', 'package_id': 502, 'lot_id': 302, 'location_id': 104, 'quantity': 20.0, 'product_uom_id': 1},
        }
        requests = [
            WarehouseTransferRequest(warehouse='RDT', picking_type_id=38, lines=(), request_token='tok-fail'),
        ]
        fp = self.ui.selection_fingerprint(selected_rdt)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-fail', 'requests': requests, 'reviews': []}
        self.state['warehouse_transfer_token'] = 'tok-fail'
        self.state['ext_wh_transfers'] = [1, 2]
        self.state['available_pkgs_101'] = [3, 4]
        self.service.fail_execute = True
        self.button_returns['Confirmer et créer les transferts'] = True

        with self.assertRaises(SystemExit):
            self.ui.render_warehouse_transfer_workflow(selected_rdt, self.service, self.state)

        self.assertNotIn('ext_wh_transfers', self.state)
        self.assertNotIn('available_pkgs_101', self.state)

    def test_execute_exception_still_invalidates_caches(self):
        requests = [
            WarehouseTransferRequest(warehouse='LGS', picking_type_id=14, lines=(), request_token='tok-exc'),
        ]
        fp = self.ui.selection_fingerprint(self.selected)
        self.state['warehouse_transfer_review'] = {'fingerprint': fp, 'token': 'tok-exc', 'requests': requests, 'reviews': []}
        self.state['warehouse_transfer_token'] = 'tok-exc'
        self.state['ext_wh_transfers'] = [1]
        self.state['available_pkgs_101'] = [2]
        self.service.raise_execute = True
        self.button_returns['Confirmer et créer les transferts'] = True

        self.ui.render_warehouse_transfer_workflow(self.selected, self.service, self.state)

        self.assertNotIn('ext_wh_transfers', self.state)
        self.assertNotIn('available_pkgs_101', self.state)

    def test_failure_result_with_created_picking_displays_name_id_and_state(self):
        self.state['warehouse_transfer_results'] = [
            TransferResult(
                warehouse='RDT',
                success=False,
                picking_id=901,
                picking_name='RDT/OUT/901',
                state='confirmed',
                error='boom',
            )
        ]
        self.ui.render_warehouse_transfer_workflow({}, self.service, self.state)
        error_text = ' '.join(self.fake_st.error_calls)
        self.assertIn('RDT/OUT/901', error_text)
        self.assertIn('901', error_text)
        self.assertIn('confirmed', error_text)
        self.assertIn('boom', error_text)

    def test_success_result_renders_odoo_link_from_base_url(self):
        self.state['warehouse_transfer_results'] = [
            TransferResult(
                warehouse='LGS',
                success=True,
                picking_id=900,
                picking_name='LGS/OUT/900',
                state='assigned',
            )
        ]
        self.ui.render_warehouse_transfer_workflow(
            {}, self.service, self.state, odoo_base_url='https://odoo.example/'
        )
        self.assertTrue(any(
            'https://odoo.example/web#id=900&model=stock.picking&view_type=form' in call
            for call in self.fake_st.success_calls
        ))



class FakeTransferService:
    def __init__(self):
        self.preflight_called = False
        self.execute_called = False
        self.executed_requests = None
        self.fail_execute = False
        self.raise_execute = False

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
        if self.raise_execute:
            raise RuntimeError("Échec d'écriture simulé")
        results = []
        for r in requests:
            if self.fail_execute and r.warehouse == 'RDT':
                results.append(TransferResult(warehouse=r.warehouse, success=False, error="Erreur RDT"))
            else:
                results.append(TransferResult(warehouse=r.warehouse, success=True, picking_id=900, picking_name=f"{r.warehouse}/OUT/900", state="assigned"))
        return results


from services.warehouse_transfer_service import WarehouseTransferRequest, WarehouseReview, TransferResult, TransferLine

if __name__ == '__main__':
    unittest.main()
