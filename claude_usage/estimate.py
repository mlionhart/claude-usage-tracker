"""Estimate usage between official readings.

An official reading always wins: every new one replaces the estimate. Between
readings, local token use since the reading is converted to percentage points
using a ratio learned from earlier readings.
"""

import time
from bisect import bisect_right
from dataclasses import dataclass

SAME_WINDOW = 180  # reset timestamps jitter slightly between responses


@dataclass
class Gauge:
    label: str
    pct: float | None = None        # what to display
    official: float | None = None   # last official value for the current window
    estimated: bool = False
    resets_at: float | None = None
    length: int = 0
    ratio: float | None = None      # percentage points per API-equivalent dollar


class Costs:
    """Fast cost-between-two-times lookups over time-sorted records."""

    def __init__(self, records):
        self.times = [r.ts for r in records]
        self.totals = [0.0]
        for record in records:
            self.totals.append(self.totals[-1] + record.cost)

    def between(self, start, end=float("inf")):
        """Cost of records with start < ts <= end."""
        low = bisect_right(self.times, start)
        high = bisect_right(self.times, end)
        return max(0.0, self.totals[high] - self.totals[low])


def same_window(a, b):
    return a is not None and b is not None and abs(a - b) < SAME_WINDOW


# How many points of climb to learn from, newest first. Enough to even out whole-percent readings, few enough
# that a change of plan or a temporary 2x is picked up soon.
ENOUGH = {"five_hour": 40, "week": 10}


def learn_ratio(history, name, costs):
    """Percentage points per dollar over the latest climb, or None when there is not enough evidence."""
    steps = []
    anchor = None
    for reading in history:
        limit = getattr(reading, name)
        if not limit:
            continue
        if anchor is None or not same_window(anchor[1].resets_at, limit.resets_at) or limit.pct < anchor[1].pct:
            anchor = (reading.fetched_at, limit)
            continue
        delta = limit.pct - anchor[1].pct
        # Readings are whole percentages, so wait for a real step before counting.
        if delta >= 1:
            cost = costs.between(anchor[0], reading.fetched_at)
            if cost > 0:
                steps.append((delta, cost))
            anchor = (reading.fetched_at, limit)
    gained = spent = 0.0
    for delta, cost in reversed(steps):
        gained += delta
        spent += cost
        if gained >= ENOUGH.get(name, 40):
            break
    if gained >= 5 and spent > 0:
        return gained / spent

    # Not enough observed steps yet: use the current window's overall average.
    for reading in reversed(history):
        limit = getattr(reading, name)
        if limit and limit.resets_at and limit.pct >= 3:
            cost = costs.between(limit.resets_at - limit.length, reading.fetched_at)
            if cost >= 0.25:
                return limit.pct / cost
    return None


def gauge(history, name, label, costs, enabled=True, now=None, learn_since=0):
    now = now or time.time()
    result = Gauge(label)
    if not history:
        return result
    reading = history[-1]
    limit = getattr(reading, name)
    if not limit:
        return result
    result.length = limit.length
    result.resets_at = limit.resets_at
    # Readings from before a plan change say nothing about what a dollar costs now.
    result.ratio = learn_ratio([r for r in history if r.fetched_at >= learn_since], name, costs)
    usable = enabled and result.ratio is not None

    if limit.resets_at and now >= limit.resets_at:
        # The window rolled over since the last reading.
        result.resets_at = None
        added = costs.between(limit.resets_at, now) * result.ratio if usable else 0.0
        result.pct = min(100.0, added)
        result.estimated = True
        return result

    result.official = result.pct = limit.pct
    if usable:
        added = costs.between(reading.fetched_at, now) * result.ratio
        if added >= 0.5 and limit.pct < 100:
            result.pct = min(100.0, limit.pct + added)
            result.estimated = True
    return result
