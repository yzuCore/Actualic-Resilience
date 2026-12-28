"""Thin line graphs drawn with braille dots: two readings across and four levels up in each character."""

import numpy as np

DOTS = ((0x40, 0x04, 0x02, 0x01), (0x80, 0x20, 0x10, 0x08))  # left and right column, from the bottom up
GAP = "·"

# What the graph's height stands for: (lowest top, or least share of the value to span). Without this a wobble
# of a few milliseconds would look like a mountain.
FROM_ZERO = {"latency": 250.0, "db_ms": 40.0, "loop_ms": 20.0, "errors": 5.0}


def scale(key, seen):
    """(bottom, top) for a measure's graph."""
    low, high = min(seen), max(seen)
    if key in FROM_ZERO:
        return 0.0, max(FROM_ZERO[key], high * 1.1)
    room = max(high - low, 0.15 * high, 1.0)
    middle = (low + high) / 2
    return middle - room * 0.6, middle + room * 0.6


def spread(points, count, start, end, hold):
    """Put (time, value) points into `count` equal steps of time.

    Steps between two readings no more than `hold` seconds apart are joined. Anything longer stays None, so
    a missing stretch never looks like a reading.
    """
    out = np.full(count, np.nan)
    known = [(at, value) for at, value in points if value is not None and start <= at <= end]
    if not known or end <= start:
        return out
    places = np.array([(at - start) / (end - start) * (count - 1) for at, _ in known])
    values = np.array([value for _, value in known], float)
    steps = np.rint(places).astype(int)
    total, seen = np.bincount(steps, values, count), np.bincount(steps, minlength=count)
    out[seen > 0] = total[seen > 0] / seen[seen > 0]
    reach = hold / (end - start) * (count - 1)
    for i in np.flatnonzero(np.diff(places) <= max(reach, 1.01)):
        inside = np.arange(steps[i] + 1, steps[i + 1])
        out[inside] = np.interp(inside, places[i:i + 2], values[i:i + 2])
    return out


def trace(values, width, height, low, high):
    """`height` lines of `width` characters. `values` has two entries for each character across."""
    cells = np.zeros((height, width), int)
    levels = height * 4
    span = (high - low) or 1
    before = None
    for i, value in enumerate(values[:width * 2]):
        if value is None or value != value:
            before = None
            continue
        level = int(min(levels - 1, max(0, round((value - low) / span * (levels - 1)))))
        # Join to the last point, so a steep change is still one line.
        first, last = (level, level) if before is None else sorted((level, before + (level > before) - (level < before)))
        for dot in range(first, last + 1):
            cells[height - 1 - dot // 4, i // 2] |= DOTS[i % 2][dot % 4]
        before = level
    lines = []
    for row in range(height):
        empty = GAP if row == height - 1 else " "
        blank = ~cells.any(0)
        lines.append("".join(chr(0x2800 + c) if c else (empty if blank[x] else " ") for x, c in enumerate(cells[row])))
    return lines


def bar(share, width):
    """A thin gauge as (full, empty) pieces."""
    full = min(width, max(0, round(share * width)))
    return "━" * full, "─" * (width - full)
