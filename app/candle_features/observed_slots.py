"""Map eight equal-duration regions of a candle lattice to directly observed rows."""


def observed_bins(mask):
    """Give slices of the compact observations, retaining original slot positions."""
    width, extra = divmod(len(mask), 8)
    bins = []
    start = compact = 0
    for i in range(8):
        end = start + width + (i < extra)
        count = sum(mask[start:end])
        bins.append(slice(compact, compact + count))
        start, compact = end, compact + count
    return tuple(bins)


def supported_observations(mask):
    return (
        16 <= len(mask) <= 512
        and mask[0]
        and mask[-1]
        and sum(mask) >= max(16, 0.85 * len(mask))
        and all(b.start < b.stop for b in observed_bins(mask))
    )
