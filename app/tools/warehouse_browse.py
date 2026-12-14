import hashlib
from typing import Callable, Mapping, MutableMapping, Sequence

from data_connectors.inventory_service import (
    get_transferred_package_ids,
    get_variant_transfer_summary,
)


def filter_signature(search: str, warehouses: Sequence[str]) -> str:
    """Stable identity of the browse-table filter, used to key its widget."""
    raw = f"{(search or '').strip().lower()}|{','.join(sorted(warehouses or ()))}"
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]


def rows_signature(rows: Sequence[Mapping]) -> str:
    """Stable identity of the displayed row set, used to key its widget.

    The table selection is positional, so a re-read that changes the rows must
    start a fresh widget: otherwise a stale index could resolve to another item.
    """
    raw = ','.join(str(row.get('variant_id')) for row in rows)
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]


def open_item_from_selection(selected_rows: Sequence[int], rows: Sequence[Mapping]) -> Mapping | None:
    """Return the row selected in the table currently on screen, or None."""
    if not selected_rows:
        return None
    index = selected_rows[0]
    if index is None or index < 0 or index >= len(rows):
        return None
    return rows[index]


def load_item_packages(
    variant_id: int,
    inventory_service,
    transfers_provider: Callable[[], Sequence[Mapping]],
    state: MutableMapping,
) -> tuple[list[dict], dict]:
    """Load (and cache) the transferable packages of one variant.

    Shared by the browse panel and the coverage report so both modes use the
    same exclusion of packages that are already in an active transfer.
    """
    if "ext_wh_transfers" not in state:
        state["ext_wh_transfers"] = list(transfers_provider())
    active_transfers = state["ext_wh_transfers"]

    cache_key = f"available_pkgs_{variant_id}"
    if cache_key not in state:
        state[cache_key] = inventory_service.get_orderable_packages(
            variant_id=variant_id,
            excluded_package_ids=get_transferred_package_ids(active_transfers),
        )
    return state[cache_key], get_variant_transfer_summary(active_transfers, variant_id)
