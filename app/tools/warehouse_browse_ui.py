import pandas as pd
import streamlit as st
from typing import Callable, Mapping, MutableMapping, Sequence

from data_connectors.inventory_service import filter_external_warehouse_products
from tools.warehouse_browse import filter_signature, open_item_from_selection

DISPLAY_COLUMNS = {
    'product_name': 'Article',
    'itemcode': 'Code',
    'supplier': 'Fournisseur',
    'categorie': 'Catégorie',
    'package_count': 'Colis',
    'lot_count': 'Lots',
    'qty_lgs': 'Qté LGS',
    'qty_rdt': 'Qté RDT',
    'total_quantity': 'Qté totale',
}
REFRESH_LABEL = '🔄 Rafraîchir'
CLOSE_LABEL = "✖ Fermer l'article"


def _display_frame(rows: Sequence[Mapping]) -> pd.DataFrame:
    if rows:
        frame = pd.DataFrame(list(rows))
    else:
        frame = pd.DataFrame(columns=list(DISPLAY_COLUMNS))
    return frame.loc[:, list(DISPLAY_COLUMNS)].rename(columns=DISPLAY_COLUMNS)


def render_browse_panel(
    rows: Sequence[Mapping],
    state: MutableMapping,
    on_refresh: Callable[[], None],
) -> Mapping | None:
    """Render the external-stock table and return the pinned open item.

    The open item is pinned in ``state["wh_browse_item"]`` so filtering and
    sorting can never re-target the package list under the operator's hands.
    """
    left, right = st.columns([4, 1])
    with right:
        if st.button(REFRESH_LABEL, key='browse_wh_refresh'):
            on_refresh()
            return None
        if st.button(CLOSE_LABEL, key='browse_wh_close'):
            state.pop('wh_browse_item', None)
            return None
    with left:
        search = st.text_input("Rechercher (code ou nom)", key='browse_search')

    warehouses = st.multiselect(
        "Entrepôt", ['LGS', 'RDT'], default=['LGS', 'RDT'], key='browse_wh_filter')
    filtered = filter_external_warehouse_products(rows, search, warehouses or ())
    st.caption(f"{len(filtered)} article(s) · {sum(r['package_count'] for r in filtered)} colis")
    if not filtered:
        st.info("Aucun article avec du stock en entrepôt externe pour ce filtre.")

    event = st.dataframe(
        _display_frame(filtered),
        key=f"browse_wh_{filter_signature(search, warehouses)}",
        on_select='rerun',
        selection_mode='single-row',
        hide_index=True,
        use_container_width=True,
    )
    selected = open_item_from_selection(event.selection['rows'], filtered)
    if selected is not None:
        state['wh_browse_item'] = selected['variant_id']

    pinned = state.get('wh_browse_item')
    for row in rows:
        if row.get('variant_id') == pinned:
            return row
    return None
