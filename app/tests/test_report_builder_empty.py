import unittest

import pandas as pd

from data_connectors.sales_service import WarehouseItemsProjection
from services.report_builder import ReportBuilder

TREND_COLUMNS = [
    'item_id', 'itemcode', 'dscription', '7d', 'prev7d', '14d', 'prev14d',
    'daily_sales_last_6d',
]


class EmptySalesService:
    def get_sales_and_trends(self):
        return pd.DataFrame(columns=TREND_COLUMNS)

    def compute_projections(self, trends_df, masterdata, strategy):
        return strategy.compute(trends_df, masterdata)


class EmptyInventoryService:
    def get_masterdata(self):
        return pd.DataFrame(columns=['itemid', 'categorie', 'supplier', 'pcb_achat'])

    def augment_with_stocks(self, trends):
        trends = trends.copy()
        for col in ['s2', 's1', 'lgs', 'rdt', 'bad', 'ext_wh', 'day_cover']:
            trends[col] = pd.Series(dtype=float)
        trends['tmpl_id'] = pd.Series(dtype=int)
        return trends


class EmptyReportBuilderTest(unittest.TestCase):
    def test_empty_trends_return_an_empty_summary_with_expected_columns(self):
        builder = object.__new__(ReportBuilder)
        builder.sales_services = EmptySalesService()
        builder.inventory_service = EmptyInventoryService()
        builder.masterdata = builder.inventory_service.get_masterdata()

        summary, filtered = builder.compute_report_data(
            WarehouseItemsProjection(), cutoff=5
        )

        self.assertTrue(summary.empty)
        self.assertEqual(list(summary.columns), ['supplier', 'under_5day_cover'])
        self.assertTrue(filtered.empty)


if __name__ == '__main__':
    unittest.main()