"""Aggregations shown in the dashboard."""

import csv
import time
from datetime import datetime, timedelta

from . import pricing


def totals(records):
    result = dict(requests=0, cost=0.0, tokens=0, inp=0, out=0, thinking=0, cache_read=0,
                  cache_write=0, web_searches=0, savings=0.0, subagent_cost=0.0,
                  big_context_cost=0.0)
    sessions = set()
    for r in records:
        result["requests"] += 1
        result["cost"] += r.cost
        result["tokens"] += r.tokens
        result["inp"] += r.inp
        result["out"] += r.out
        result["thinking"] += r.thinking
        result["cache_read"] += r.cache_read
        result["cache_write"] += r.write_5m + r.write_1h
        result["web_searches"] += r.web_searches
        result["savings"] += pricing.cache_savings(r.model, r.cache_read, r.write_5m, r.write_1h, r.inp)
        if r.subagent:
            result["subagent_cost"] += r.cost
        if r.context > 150_000:
            result["big_context_cost"] += r.cost
        sessions.add(r.session)
    result["sessions"] = len(sessions)
    prompt = result["inp"] + result["cache_read"] + result["cache_write"]
    result["cache_hit"] = result["cache_read"] / prompt if prompt else 0.0
    return result


def grouped(records, key):
    groups = {}
    for r in records:
        groups.setdefault(key(r), []).append(r)
    rows = [(name, totals(items), items) for name, items in groups.items()]
    return sorted(rows, key=lambda row: row[1]["cost"], reverse=True)


def day_start(days_ago=0, now=None):
    day = datetime.fromtimestamp(now or time.time()).date() - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day).timestamp()


def periods(records, now=None):
    now = now or time.time()
    spans = [("Last hour", now - 3600, now), ("Today", day_start(0, now), now),
             ("Yesterday", day_start(1, now), day_start(0, now)),
             ("Last 7 days", now - 7 * 86400, now), ("Last 30 days", now - 30 * 86400, now)]
    return [(name, totals([r for r in records if start <= r.ts <= end])) for name, start, end in spans]


def daily(records, days=14, now=None):
    now = now or time.time()
    buckets = {}
    for r in records:
        date = datetime.fromtimestamp(r.ts).date()
        buckets[date] = buckets.get(date, 0.0) + r.cost
    today = datetime.fromtimestamp(now).date()
    return [(today - timedelta(days=i), buckets.get(today - timedelta(days=i), 0.0))
            for i in range(days - 1, -1, -1)]


def burn(records, minutes=30, now=None):
    """Recent rate: (tokens per minute, dollars per hour)."""
    now = now or time.time()
    recent = [r for r in records if r.ts > now - minutes * 60]
    return (sum(r.tokens for r in recent) / minutes,
            sum(r.cost for r in recent) * 60 / minutes)


def projection(gauge, rate_per_hour, now=None):
    """Return (percent at reset, time 100% is reached) at the given %/hour."""
    now = now or time.time()
    if gauge.pct is None or not gauge.resets_at or rate_per_hour is None:
        return None, None
    at_reset = gauge.pct + rate_per_hour * (gauge.resets_at - now) / 3600
    full_at = None
    if rate_per_hour > 0 and at_reset >= 100:
        full_at = now + max(0.0, 100 - gauge.pct) / rate_per_hour * 3600
    return at_reset, full_at


def window_pace(gauge, now=None):
    """Average %/hour since the window opened, and how far through it we are."""
    now = now or time.time()
    if gauge.pct is None or not gauge.resets_at or not gauge.length:
        return None, None
    elapsed = min(gauge.length, max(0.0, now - (gauge.resets_at - gauge.length)))
    if elapsed < 600:
        return None, elapsed / gauge.length
    return gauge.pct / (elapsed / 3600), elapsed / gauge.length


def export_csv(records, path):
    fields = ["model", "session", "project", "subagent", "inp", "out", "thinking",
              "cache_read", "write_5m", "write_1h", "web_searches", "fast", "cost"]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time"] + fields)
        for r in records:
            row = [getattr(r, name) for name in fields]
            # Stop spreadsheet apps treating a folder name as a formula.
            row = [f"'{v}" if isinstance(v, str) and v[:1] in "=+-@" else v for v in row]
            writer.writerow([datetime.fromtimestamp(r.ts).isoformat(timespec="seconds")] + row)
