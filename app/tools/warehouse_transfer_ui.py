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


def build_picking_url(base_url: str | None, picking_id: int | None) -> str | None:
    """Build a direct Odoo picking form URL without making any request."""
    if not base_url or not picking_id:
        return None
    return f"{base_url.rstrip('/')}/web#id={picking_id}&model=stock.picking&view_type=form"


def _invalidate_transfer_caches(state: MutableMapping) -> None:
    state.pop("ext_wh_transfers", None)
    state.pop("ext_wh_browse", None)
    state.pop("ext_wh_catalog", None)
    for key in list(state.keys()):
        if key.startswith("available_pkgs_"):
            del state[key]


def _result_url(result: TransferResult, odoo_base_url: str | None) -> str | None:
    return getattr(result, 'url', None) or build_picking_url(odoo_base_url, result.picking_id)


def render_warehouse_transfer_workflow(
    selected_packages: dict[int, dict],
    service: WarehouseTransferService,
    state: MutableMapping,
    odoo_base_url: str | None = None,
    base_url: str | None = None,
) -> None:
    if odoo_base_url is None:
        odoo_base_url = base_url
    if "warehouse_transfer_results" not in state:
        state["warehouse_transfer_results"] = []

    # 1. Display results independently of current selection if any exist
    results = state.get("warehouse_transfer_results", [])
    if results:
        st.subheader("📋 Résultats des transferts Odoo")
        for res in results:
            link = _result_url(res, odoo_base_url)
            if res.success:
                msg = f"✅ **{res.warehouse}** : Picking `{res.picking_name or res.picking_id}` créé et réservé avec succès."
                if res.state:
                    msg += f" (État : {res.state})"
                if link:
                    msg += f" [Ouvrir dans Odoo]({link})"
                st.success(msg)
            else:
                parts = [f"❌ **{res.warehouse}** : Échec du transfert."]
                if res.picking_name or res.picking_id:
                    label = res.picking_name or f"ID {res.picking_id}"
                    parts.append(f"Picking créé : `{label}`.")
                    if res.picking_name and res.picking_id:
                        parts.append(f"ID : {res.picking_id}.")
                if res.state:
                    parts.append(f"État : {res.state}.")
                if res.error:
                    parts.append(f"Erreur : {res.error}")
                if link:
                    parts.append(f"[Ouvrir dans Odoo]({link})")
                st.error(" ".join(parts))

        if st.button("Effacer les résultats", key="clear_transfer_results"):
            state.pop("warehouse_transfer_results", None)
            st.rerun()

    if not selected_packages:
        return

    st.divider()
    st.subheader("🔄 Préparation et transfert vers les entrepôts")

    # Check fingerprint / selection change. A retry state records the exact
    # post-cleanup selection so automatic successful-package removal does not
    # rotate the origin token, while a genuine user edit still does.
    current_fp = selection_fingerprint(selected_packages)
    stored_review = state.get("warehouse_transfer_review")
    retry_state = state.get("warehouse_transfer_retry")

    if retry_state and retry_state.get("fingerprint") != current_fp:
        # The operator changed the remaining selection: this is a new attempt.
        state.pop("warehouse_transfer_review", None)
        state.pop("warehouse_transfer_retry", None)
        state.pop("warehouse_transfer_token", None)
    elif stored_review and stored_review.get("fingerprint") != current_fp:
        # Automatic cleanup may leave a stale review behind. Keep the retry
        # token when the current selection matches the recorded retry state.
        state.pop("warehouse_transfer_review", None)
        if retry_state and retry_state.get("token") == state.get("warehouse_transfer_token"):
            state["warehouse_transfer_token"] = retry_state["token"]
        else:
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
            state.pop("warehouse_transfer_retry", None)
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
            except Exception as e:
                _invalidate_transfer_caches(state)
                state.pop("warehouse_transfer_executing", None)
                st.error(f"Erreur lors de l'exécution : {e}")
                return

            # Any execution is a write attempt: cached availability and
            # transfer lists may be stale even when every warehouse failed.
            _invalidate_transfer_caches(state)
            state["warehouse_transfer_results"] = exec_results

            success_warehouses = {res.warehouse for res in exec_results if res.success}
            fail_warehouses = {res.warehouse for res in exec_results if not res.success}

            quants_to_remove = [
                qid for qid, pkg in selected_packages.items()
                if pkg.get('warehouse') in success_warehouses
            ]
            for qid in quants_to_remove:
                del selected_packages[qid]

            if fail_warehouses:
                # Keep the same token/origin so the remaining warehouses can
                # recover their own picking. Restrict the stored review to
                # the failed warehouses and track the automatic cleanup
                # selection explicitly.
                remaining_fp = selection_fingerprint(selected_packages)
                review_data = state.get("warehouse_transfer_review")
                if review_data:
                    review_data["requests"] = [
                        r for r in review_data.get("requests", [])
                        if r.warehouse in fail_warehouses
                    ]
                    review_data["reviews"] = [
                        r for r in review_data.get("reviews", [])
                        if r.warehouse in fail_warehouses
                    ]
                    review_data["fingerprint"] = remaining_fp
                    review_data["token"] = state.get("warehouse_transfer_token")
                state["warehouse_transfer_retry"] = {
                    "token": state.get("warehouse_transfer_token"),
                    "fingerprint": remaining_fp,
                }
            else:
                state.pop("warehouse_transfer_token", None)
                state.pop("warehouse_transfer_review", None)
                state.pop("warehouse_transfer_retry", None)

            state.pop("warehouse_transfer_executing", None)
            st.rerun()
