WAREHOUSE_PICKING_TYPES = {'LGS': 14, 'RDT': 38}

def picking_type_ids() -> tuple[int, ...]:
    return tuple(sorted(WAREHOUSE_PICKING_TYPES.values()))
