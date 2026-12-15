import pandas as pd
import streamlit as st
from typing import Callable, Mapping, MutableMapping, Sequence

from data_connectors.inventory_service import filter_external_warehouse_products
from tools.warehouse_browse import filter_signature, open_item_from_selection, rows_signature

DISPLAY_COLUMNS = {
    'product_name': 'Article',
    'itemcode': 'Code',
    'supplier': 'Fournisseur',
    'categorie': 'Catégorie',
    's2': 'Stock S2',
    'package_count': 'Colis',
    'lot_count': 'Lots',
    'qty_lgs': 'Qté LGS',
    'qty_rdt': 'Qté RDT',
}
REFRESH_LABEL = '🔄 Rafraîchir'
CLOSE_LABEL = "✖ Fermer l'article"


def _display_frame(rows: Sequence[Mapping]) -> pd.DataFrame:
    # reindex, not loc: a session may still hold rows cached before a column
    # was added, and a missing column must render blank instead of crashing.
    frame = pd.DataFrame(list(rows)) if rows else pd.DataFrame()
    return frame.reindex(columns=list(DISPLAY_COLUMNS)).rename(columns=DISPLAY_COLUMNS)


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
        key=f"browse_wh_{filter_signature(search, warehouses)}_{rows_signature(filtered)}",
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


def render_item_packages(
    variant_id: int,
    item_name: str,
    available_packages: Sequence[Mapping],
    transfer_summary: Mapping,
    state: MutableMapping,
) -> None:
    """Render the package picker of one item and sync it into the selection.

    Shared by the browse panel and the coverage report so both modes exclude
    in-transit packages and write to ``state["selected_packages"]`` the same way.
    """
    st.subheader(f"📦 Colis disponibles en entrepôts externes (LGS / RDT) - {item_name}")

    pkg_cnt = transfer_summary['package_count']
    tot_qty = transfer_summary['total_quantity']
    if pkg_cnt > 0 and tot_qty > 0:
        st.info(f"🚚 **En cours de transfert :** {pkg_cnt} colis ({tot_qty:.2f}) actuellement en transit depuis les entrepôts externes (exclus de la liste ci-dessous).")
    elif pkg_cnt > 0:
        st.info(f"🚚 **En cours de transfert :** {pkg_cnt} colis actuellement en transit depuis les entrepôts externes (exclus de la liste ci-dessous).")
    elif tot_qty > 0:
        st.info(f"🚚 **En cours de transfert :** {tot_qty:.2f} unités actuellement en transit depuis les entrepôts externes.")

    if not available_packages:
        st.info("Aucun colis identifié disponible pour cet article dans LGS ou RDT.")
        return

    df_pkgs = pd.DataFrame(available_packages)
    df_pkgs['Sélectionné'] = df_pkgs['quant_id'].apply(
        lambda qid: qid in state['selected_packages'])

    cols_to_show = ["Sélectionné", "warehouse", "package_name", "lot_name",
                    "quantity", "uom", "location_name"]
    edited_pkgs = st.data_editor(
        df_pkgs[cols_to_show].rename(columns={
            "warehouse": "Entrepôt",
            "package_name": "Colis",
            "lot_name": "Lot",
            "quantity": "Quantité",
            "uom": "Unité",
            "location_name": "Emplacement",
        }),
        disabled=["Entrepôt", "Colis", "Lot", "Quantité", "Unité", "Emplacement"],
        key=f"editor_pkgs_{variant_id}",
        hide_index=True,
        use_container_width=True,
    )

    for idx, row in edited_pkgs.iterrows():
        pkg_data = available_packages[idx]
        qid = pkg_data["quant_id"]
        is_selected = row["Sélectionné"]
        if is_selected and qid not in state["selected_packages"]:
            state["selected_packages"][qid] = pkg_data
        elif not is_selected and qid in state["selected_packages"]:
            del state["selected_packages"][qid]
