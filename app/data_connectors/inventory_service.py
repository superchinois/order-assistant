from utils import mongo_utils as mu
from utils import function_utils as od
from utils.function_utils import _map, compose, nth, take, _filter, _and, _in, _groupby


import functools
import datetime as dt
from typing import Callable, Mapping, Sequence
import pandas as pd
import numpy as np

EXT_WH_WAREHOUSES = ('LGS', 'RDT')
# Prefix match on the location's complete name, using the same warehouse prefixes
# as extract_available_packages. No slash after the prefix: RDT locations are
# named RDT_F/..., so 'RDT/%' would silently return nothing for RDT.
EXT_WH_QUANT_DOMAIN = [
    ['quantity', '>', 0],
    ['package_id', '!=', False],
    '|',
    ['location_id.complete_name', '=like', 'LGS%'],
    ['location_id.complete_name', '=like', 'RDT%'],
]
ORDERABLE_QUANT_FIELDS = ["id", "inventory_quantity", "location_id", "lot_id", "on_hand", "package_id", "product_id", "product_reference_code",
                          "quantity", "product_uom_id", "inventory_quantity_set", "warehouse_id"]

def fetch_masterdata(odoo_cache):
    fields_mapping =[('id', 'itemid'), ('default_code', 'itemcode'),
 ('name', 'itemname'),
 ('onhand', 'onhand'),
 ('categ_id.1', 'categorie')]
    additional_fields = ['packaging_ids', 'seller_ids']
    output_fields = _map(nth(1), fields_mapping)
    extracted_fields = _map(nth(0), fields_mapping)
    raw_data = _map(od.get_values(extracted_fields+additional_fields), odoo_cache.items.to_dict().values())
    _data = [{k:v for k,v in zip(output_fields+additional_fields, row)} for row in raw_data]
    od.merge_into(_data, od.index_on_id(odoo_cache.dao.packs), 'packaging_ids', ['qty'], renamed=['pcb_achat'])
    od.merge_into(_data, odoo_cache.suppliers.to_dict() , 'seller_ids', ['cardname'], renamed=['supplier'])
    od.modify_rows(_data,{'pcb_achat': lambda r: r['pcb_achat'] if r['pcb_achat'] else 1})
    for r in _data:
        for f in additional_fields:
            r.pop(f)
    return pd.DataFrame(_data)

def odfilter(*args, **kwargs):
    filters = args[1].copy()
    return od._filter_(args[0], filters)
    
def any_startswith(values):
    def _test_value(name):
        return any(map(lambda v: name.startswith(v),values))
    return _test_value
    
def filter_stock_quants(odoo_cache, quants, locations):
    sort_by_pid = compose(nth(0), take('product_id'))
    sum_quantity = lambda q: functools.reduce(lambda x,y: x+y['quantity'], q, 0)
    filtered_quants =  odfilter(quants, [take('location_id'), nth(1), any_startswith(locations)])
    sstock = {k:v for k,v in _map(lambda x: [odoo_cache.variants.by_id(x[0])['id'], sum_quantity(x[1])],
                                  od._groupby(filtered_quants, sort_by_pid))}
    return sstock
    
def get_stock_quantities(odoo_api):
    sq_fields=["id", "inventory_quantity", "location_id", "lot_id", "on_hand", "package_id", "product_id", "product_reference_code",
          "quantity", "product_uom_id", "inventory_quantity_set", "warehouse_id"]
    squants = odoo_api.extract_from_odoo("stock.quant", [], sq_fields)
    return squants

def get_transferred_package_ids(transfers):
    """
    Extract set of package_ids present in active transfers (stock.move.line records).
    """
    pkg_ids = set()
    for t in transfers:
        pkg = t.get('package_id')
        if pkg and isinstance(pkg, (list, tuple)) and len(pkg) > 0:
            pkg_ids.add(pkg[0])
        elif isinstance(pkg, int) and pkg:
            pkg_ids.add(pkg)
    return pkg_ids


def get_variant_transfer_summary(transfers, variant_id):
    """
    Compute total packages and total quantity in transit for a specific variant.
    """
    package_count = 0
    total_quantity = 0.0
    for t in transfers:
        prod = t.get('product_id')
        prod_id = prod[0] if isinstance(prod, (list, tuple)) and len(prod) > 0 else prod
        if prod_id == variant_id:
            pkg = t.get('package_id')
            if pkg:
                package_count += 1
            total_quantity += float(t.get('quantity', 0) or 0)
    return {
        "package_count": package_count,
        "total_quantity": total_quantity,
    }


def extract_available_packages(squants, target_warehouses=('LGS', 'RDT'), variant_id=None, excluded_package_ids=None):
    """
    Filter stock quants to orderable packages in specified external warehouses.
    Returns a list of dicts with package details.
    """
    excluded = set(excluded_package_ids) if excluded_package_ids else set()
    packages = []
    for q in squants:
        qty = q.get('quantity', 0)
        if qty <= 0:
            continue
        pkg = q.get('package_id')
        if not pkg or not isinstance(pkg, (list, tuple)) or len(pkg) < 2:
            continue
        if pkg[0] in excluded:
            continue
        loc = q.get('location_id')
        loc_name = loc[1] if loc and isinstance(loc, (list, tuple)) and len(loc) > 1 else ''
        loc_id = loc[0] if loc and isinstance(loc, (list, tuple)) and len(loc) > 0 else None
        wh = next((w for w in target_warehouses if loc_name.startswith(w)), None)
        if not wh:
            continue
        prod = q.get('product_id')
        prod_id = prod[0] if prod and isinstance(prod, (list, tuple)) else None
        if variant_id is not None and prod_id != variant_id:
            continue
        prod_name = prod[1] if prod and isinstance(prod, (list, tuple)) and len(prod) > 1 else ''
        lot = q.get('lot_id')
        lot_name = lot[1] if lot and isinstance(lot, (list, tuple)) and len(lot) > 1 else ''
        lot_id = lot[0] if lot and isinstance(lot, (list, tuple)) and len(lot) > 0 else None
        uom = q.get('product_uom_id')
        uom_name = uom[1] if uom and isinstance(uom, (list, tuple)) and len(uom) > 1 else ''
        uom_id = uom[0] if uom and isinstance(uom, (list, tuple)) and len(uom) > 0 else None

        packages.append({
            'quant_id': q.get('id'),
            'warehouse': wh,
            'package_id': pkg[0],
            'package_name': pkg[1],
            'lot_name': lot_name,
            'quantity': qty,
            'uom': uom_name,
            'product_id': prod_id,
            'product_name': prod_name,
            'location_name': loc_name,
            'location_id': loc_id,
            'lot_id': lot_id,
            'product_uom_id': uom_id,
        })
    return packages


def get_stock_values(stocks, item_id):
    s2stock  = stocks['s2']
    s1stock  = stocks['s1']
    lgsstock = stocks.get('lgs', {})
    rdtstock = stocks.get('rdt', {})
    badstock = stocks.get('bad', {})
    extstock = stocks['extw']
    s2   = s2stock[item_id] if item_id in s2stock else 0
    s1   = s1stock[item_id] if item_id in s1stock else 0
    lgs  = lgsstock[item_id] if item_id in lgsstock else 0
    rdt  = rdtstock[item_id] if item_id in rdtstock else 0
    bad  = badstock[item_id] if item_id in badstock else 0
    extw = extstock[item_id] if item_id in extstock else 0
    return [s2, s1, lgs, rdt, bad, extw]



def build_ext_wh_catalog(masterdata: pd.DataFrame) -> dict[int, dict]:
    """Index the Odoo masterdata by template id for the external-stock browser."""
    catalog = {}
    for record in masterdata.to_dict('records'):
        catalog[int(record['itemid'])] = {
            'itemcode': _as_text(record.get('itemcode')),
            'supplier': _as_text(record.get('supplier')),
            'categorie': _as_text(record.get('categorie')),
        }
    return catalog


def _as_text(value) -> str:
    return value if isinstance(value, str) else ''


def summarize_external_warehouse_products(
    packages: Sequence[Mapping],
    catalog: Mapping[int, Mapping],
    template_of: Callable[[int], int | None] | None = None,
) -> list[dict]:
    """Aggregate external-warehouse package stock into one row per variant.

    Sales are not an input: items that never sold are listed like any other.
    """
    grouped = {}
    for pkg in packages:
        warehouse = pkg.get('warehouse')
        if warehouse not in EXT_WH_WAREHOUSES:
            continue
        variant_id = int(pkg['product_id'])
        row = grouped.get(variant_id)
        if row is None:
            row = {
                'variant_id': variant_id,
                'product_name': pkg.get('product_name', ''),
                'package_count': 0,
                'lot_ids': set(),
                'qty_lgs': 0.0,
                'qty_rdt': 0.0,
            }
            grouped[variant_id] = row
        row['package_count'] += 1
        lot_id = pkg.get('lot_id')
        if lot_id is not None:
            row['lot_ids'].add(lot_id)
        row['qty_lgs' if warehouse == 'LGS' else 'qty_rdt'] += float(pkg.get('quantity') or 0.0)

    rows = []
    for variant_id, row in grouped.items():
        template_id = None
        if template_of is not None:
            try:
                template_id = template_of(variant_id)
            except Exception:
                template_id = None
        info = catalog.get(template_id) or {}
        rows.append({
            'variant_id': variant_id,
            'tmpl_id': template_id,
            'product_name': row['product_name'],
            'itemcode': info.get('itemcode', ''),
            'supplier': info.get('supplier', ''),
            'categorie': info.get('categorie', ''),
            'package_count': row['package_count'],
            'lot_count': len(row['lot_ids']),
            'qty_lgs': row['qty_lgs'],
            'qty_rdt': row['qty_rdt'],
            'total_quantity': row['qty_lgs'] + row['qty_rdt'],
        })

    return sorted(rows, key=lambda r: (r['supplier'] or '\uffff', r['itemcode'], r['product_name']))


def compute_s2_stock(squants: Sequence[Mapping], template_of: Callable[[int], int | None]) -> dict[int, float]:
    """S2 stock per template id, using the coverage report's definition.

    Quants located at an ``s/s/2_`` location count; negative quantities in the
    internal warehouse (id 1) are zeroed, mirroring
    ``InventoryService.get_current_stocks``. Variants without a resolvable
    template (archived/orphaned products) are ignored rather than raising.
    """
    totals = {}
    for quant in squants:
        location = quant.get('location_id')
        location_name = location[1] if isinstance(location, (list, tuple)) and len(location) > 1 else ''
        if not location_name.startswith('s/s/2_'):
            continue
        quantity = float(quant.get('quantity') or 0.0)
        warehouse = quant.get('warehouse_id')
        warehouse_id = warehouse[0] if isinstance(warehouse, (list, tuple)) and warehouse else warehouse
        if quantity < 0 and warehouse_id == 1:
            continue
        product = quant.get('product_id')
        variant_id = product[0] if isinstance(product, (list, tuple)) and product else product
        if variant_id is None:
            continue
        try:
            template_id = template_of(int(variant_id))
        except Exception:
            template_id = None
        if template_id is None:
            continue
        totals[template_id] = totals.get(template_id, 0.0) + quantity
    return totals


def filter_external_warehouse_products(
    rows: Sequence[Mapping],
    search: str = '',
    warehouses: Sequence[str] = EXT_WH_WAREHOUSES,
) -> list[dict]:
    """Client-side search (code or name) and warehouse filter for the browse table."""
    wanted = set(warehouses)
    if not wanted:
        return []
    needle = (search or '').strip().lower()
    filtered = []
    for row in rows:
        itemcode = (row.get('itemcode') or '').lower()
        product_name = (row.get('product_name') or '').lower()
        if needle and needle not in itemcode and needle not in product_name:
            continue
        qty_by_warehouse = {'LGS': row.get('qty_lgs') or 0.0, 'RDT': row.get('qty_rdt') or 0.0}
        if not any(qty_by_warehouse.get(warehouse, 0.0) > 0 for warehouse in wanted):
            continue
        filtered.append(row)
    return filtered


class InventoryService:
    def __init__(self, odoo_cache):
        self.odoo_cache = odoo_cache
        self.odoo_api = odoo_cache._api

    def get_masterdata(self):
        return fetch_masterdata(self.odoo_cache)

    def get_current_stocks(self):
        squants   = get_stock_quantities(self.odoo_api)
        od.modify_rows(_filter(_and([od.take_fun(od._lt)('quantity', 0),od.take_nth_eq('warehouse_id',0,1)]), squants),{'quantity':lambda x: 0})
        s2_stock  = filter_stock_quants(self.odoo_cache ,squants, ['s/s/2_'])
        s1_stock  = filter_stock_quants(self.odoo_cache ,squants, ['s/s/1_'])
        lgs_stock = filter_stock_quants(self.odoo_cache ,squants, ['LGS'])
        rdt_stock = filter_stock_quants(self.odoo_cache ,squants, ['RDT'])
        bad_stock = filter_stock_quants(self.odoo_cache ,squants, ['BAD'])
        ext_stock = filter_stock_quants(self.odoo_cache ,squants, ['LGS','RDT', 'BAD'])
        stocks    = {
            's2': s2_stock,
            's1': s1_stock,
            'lgs': lgs_stock,
            'rdt': rdt_stock,
            'bad': bad_stock,
            'extw': ext_stock,
        }
        return stocks

    def get_variant(self, item_id):
        return self.odoo_cache.variants.by_id(item_id)['id']

    def build_stock_merge(self, dataframe, stocks):
        urgent_df = dataframe.merge(pd.DataFrame([[r.item_id]+get_stock_values(stocks, self.get_variant(r.item_id)) for r in dataframe.itertuples()]
                , columns=['item_id', 's2', 's1', 'lgs', 'rdt', 'bad', 'ext_wh']), on='item_id', how='inner')
        urgent_df.loc[:,'day_cover'] = (urgent_df.loc[:,'s2']/urgent_df.loc[:,'7d']).round(2)
        return urgent_df

    def augment_with_stocks(self, trends):
        trends.loc[:, 'tmpl_id'] = [self.get_variant(r.item_id) for r in trends.itertuples()]
        stocks = self.get_current_stocks()
        return self.build_stock_merge(trends, stocks)

    def get_orderable_packages(self, variant_id=None, target_warehouses=('LGS', 'RDT'), excluded_package_ids=None):
        sq_fields = ORDERABLE_QUANT_FIELDS
        # Filter server-side in Odoo to avoid downloading all stock quants across the whole company
        domain = [('quantity', '>', 0), ('package_id', '!=', False)]
        if variant_id is not None:
            domain.append(('product_id', '=', variant_id))
        squants = self.odoo_api.extract_from_odoo("stock.quant", domain, sq_fields)
        return extract_available_packages(squants, target_warehouses=target_warehouses, variant_id=variant_id, excluded_package_ids=excluded_package_ids)

    def get_s2_stock(self, variant_ids: Sequence[int]) -> dict[int, float]:
        """S2 stock per template for the given variants (one targeted read)."""
        ids = list(variant_ids)
        if not ids:
            return {}
        squants = self.odoo_api.extract_from_odoo("stock.quant", [
            ['product_id', 'in', ids],
            ['location_id.complete_name', '=like', 's/s/2_%'],
        ], ORDERABLE_QUANT_FIELDS)
        return compute_s2_stock(
            squants,
            lambda variant_id: (self.odoo_cache.variants.by_id(variant_id) or {}).get('id'),
        )

    def get_external_warehouse_packages(self) -> list[dict]:
        """Every packaged quant currently in LGS/RDT, regardless of sales history."""
        squants = self.odoo_api.extract_from_odoo("stock.quant", EXT_WH_QUANT_DOMAIN, ORDERABLE_QUANT_FIELDS)
        return extract_available_packages(squants, target_warehouses=EXT_WH_WAREHOUSES)






