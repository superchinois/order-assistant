import streamlit as st
import json
import hashlib
import uuid
from typing import Mapping, MutableMapping, Sequence
from services.warehouse_transfer_service import (
    WarehouseTransferService,
    WarehouseTransferRequest,
    WarehouseReview,
    TransferResult,
    build_transfer_requests,
)


def selection_fingerprint(selected_packages: Mapping[int, Mapping]) -> str:
    if not selected_packages:
        return ""
    items = []
    for qid in sorted(selected_packages.keys()):
        pkg = selected_packages[qid]
        items.append({
            'quant_id': qid,
            'warehouse': pkg.get('warehouse'),
            'product_id': pkg.get('product_id'),
            'package_id': pkg.get('package_id'),
            'lot_id': pkg.get('lot_id'),
            'location_id': pkg.get('location_id'),
            'quantity': pkg.get('quantity'),
            'product_uom_id': pkg.get('product_uom_id'),
        })
    raw = json.dumps(items, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def render_warehouse_transfer_workflow(
    selected_packages: dict[int, dict],
    service: WarehouseTransferService,
    state: MutableMapping,
) -> None:
    if "warehouse_transfer_results" not in state:
        state["warehouse_transfer_results"] = []

    # 1. Display results independently of current selection if any exist
    results = state.get("warehouse_transfer_results", [])
    if results:
        st.subheader("📋 Résultats des transferts Odoo")
        for res in results:
            if res.success:
                msg = f"✅ **{res.warehouse}** : Picking `{res.picking_name or res.picking_id}` créé et réservé avec succès."
                if res.state:
                    msg += f" (État : {res.state})"
                st.success(msg)
            else:
                st.error(f"❌ **{res.warehouse}** : Échec du transfert. Erreur : {res.error}")

        if st.button("Effacer les résultats", key="clear_transfer_results"):
            state.pop("warehouse_transfer_results", None)
            st.rerun()

    if not selected_packages:
        return

    st.divider()
    st.subheader("🔄 Préparation et transfert vers les entrepôts")

    # Check fingerprint / selection change
    current_fp = selection_fingerprint(selected_packages)
    stored_review = state.get("warehouse_transfer_review")
    if stored_review and stored_review.get("fingerprint") != current_fp:
        state.pop("warehouse_review", None)
        state.pop("warehouse_transfer_review", None)
        state.pop("warehouse_transfer_token", None)

    if "warehouse_transfer_token" not in state:
        state["warehouse_transfer_token"] = uuid.uuid4().hex[:8]

    # Prepare button
    if st.button("Préparer les transferts", key="prepare_warehouse_transfers"):
        try:
            token = state["warehouse_transfer_token"]
            requests = build_transfer_requests(selected_packages, token)
            reviews = service.preflight(requests)
            state["warehouse_transfer_review"] = {
                "fingerprint": current_fp,
                "token": token,
                "requests": requests,
                "reviews": reviews,
            }
            state.pop("warehouse_transfer_results", None)
            st.rerun()
        except Exception as e:
            st.error(f"Erreur lors de la préparation : {e}")

    # Display review if available and matching fingerprint
    review_data = state.get("warehouse_transfer_review")
    if review_data and review_data.get("fingerprint") == current_fp:
        reviews = review_data.get("reviews", [])
        requests = review_data.get("requests", [])

        blocked_any = any(r.blocked for r in reviews)

        for rev in reviews:
            with st.expander(f"📦 Entrepôt : {rev.warehouse} ({rev.package_count} colis, {rev.total_quantity:.2f} unités)", expanded=True):
                st.write(f"- **Type de picking :** `{rev.picking_type_id}`")
                st.write(f"- **Emplacement source :** {rev.source_summary}")
                st.write(f"- **Emplacement de destination :** {rev.destination_location_name or rev.destination_location_id or 'Non défini'}")
                if rev.recovery_picking_id:
                    st.info(f"🔄 Récupération d'un picking existant associé (ID: {rev.recovery_picking_id}).")
                if rev.issues:
                    for issue in rev.issues:
                        st.error(f"⚠️ {issue}")

        if blocked_any:
            st.warning("⚠️ Certains entrepôts présentent des anomalies ou blocages. Veuillez corriger la sélection avant de confirmer.")

        executing = state.get("warehouse_transfer_executing", False)
        if st.button("Confirmer et créer les transferts", disabled=blocked_any or executing, key="confirm_warehouse_transfers"):
            state["warehouse_transfer_executing"] = True
            try:
                exec_results = service.execute(requests)
                state["warehouse_transfer_results"] = exec_results
                state.pop("warehouse_transfer_executing", None)

                success_warehouses = {res.warehouse for res in exec_results if res.success}
                fail_warehouses = {res.warehouse for res in exec_results if not res.success}

                quants_to_remove = [
                    qid for qid, pkg in selected_packages.items()
                    if pkg.get('warehouse') in success_warehouses
                ]
                for qid in quants_to_remove:
                    del selected_packages[qid]

                if success_warehouses:
                    state.pop("ext_wh_transfers", None)
                    for key in list(state.keys()):
                        if key.startswith("available_pkgs_"):
                            del state[key]

                if not fail_warehouses:
                    state.pop("warehouse_transfer_token", None)
                    state.pop("warehouse_transfer_review", None)
                else:
                    # Keep token for failures/ambiguous outcomes so same selection can recover
                    pass

                st.rerun()
            except Exception as e:
                state.pop("warehouse_transfer_executing", None)
                st.error(f"Erreur lors de l'exécution : {e}")
