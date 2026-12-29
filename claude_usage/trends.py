"""Per day and per plan week: what the saved totals say. Blank (None) wherever there is not enough to say it."""

import argparse
import json
import statistics
import time
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config, official, store

GAP = 3 * 3600          # readings further apart than this: what happened between them is unknown
MIN_POINTS = 3          # fewer points of climb than this say too little about work per 1%
WEEK = 7 * 86400


def climbs(readings, name="week"):
    """[(from, to, points)] between readings of the same window, leaving out gaps and resets."""
    found, last = [], None
    for n, ts, pct, resets_at in readings:
        if n != name:
            continue
        if last and resets_at and last[2] and abs(last[2] - resets_at) < 600 and pct >= last[1] \
                and ts - last[0] <= GAP:
            found.append((last[0], ts, pct - last[1]))
        last = (ts, pct, resets_at)
    return found


def summarise(data, start, end, project=None, model=None):
    """The figures for one stretch of time. Percentages belong to the whole account, so a split by project or
    model leaves them blank."""
    rows = [r for r in data["hourly"] if start <= r["hour"] < end
            and (project is None or r["project"] == project) and (model is None or r["model"] == model)]
    total = {k: sum(r[k] for r in rows) for k in
             ("steps", "output", "cost", "tools", "test_steps", "input", "cache_read", "write_5m", "write_1h")}
    main = [r for r in rows if not r["subagent"]]
    steps, main_steps = total["steps"], sum(r["steps"] for r in main)
    packed = [c for c in data["compactions"] if start <= c[0] < end and (project is None or c[1] == project)]
    result = {
        "steps": steps, "cost": round(total["cost"], 2), "output": total["output"],
        "cost_per_step": round(total["cost"] / steps, 4) if steps else None,
        "output_per_step": round(total["output"] / steps) if steps else None,
        "tools_per_step": round(total["tools"] / steps, 2) if steps else None,
        "test_share": round(total["test_steps"] / steps, 4) if steps else None,
        "chat_size": round(sum(r["context_sum"] for r in main) / main_steps) if main_steps else None,
        "compactions": None if model else len(packed),
        "size_before": round(statistics.median(c[2] for c in packed)) if packed and not model else None,
        "unpriced": sorted({r["model"] for r in rows if not r["priced"]}),
        "used": None, "work_per_point": None,
    }
    if project is None and model is None:
        inside = [c for c in data["_climbs"] if start <= c[1] < end]
        if inside:
            result["used"] = sum(c[2] for c in inside)
            if result["used"] >= MIN_POINTS and not result["unpriced"]:
                # Only the hours the readings cover count, so a gap does not lower the figure.
                result["work_per_point"] = round(_covered(data, inside) / result["used"], 2)
    return result


def _covered(data, inside):
    """List-price value of the work done while readings were coming in. Hours are split by how much is covered."""
    total = 0.0
    starts, ends = [c[0] for c in inside], [c[1] for c in inside]
    for hour, cost in data["_hours"][bisect_left(data["_hours"], (starts[0] - 3600,)):
                                     bisect_right(data["_hours"], (ends[-1],))]:
        a, b = bisect_right(ends, hour), bisect_left(starts, hour + 3600)
        seconds = sum(max(0, min(e, hour + 3600) - max(s, hour)) for s, e in zip(starts[a:b], ends[a:b]))
        total += cost * min(1, seconds / 3600)
    return total


def prepare(data):
    data["_climbs"] = climbs(data["readings"])
    hours = {}
    for r in data["hourly"]:
        hours[r["hour"]] = hours.get(r["hour"], 0) + r["cost"]
    data["_hours"] = sorted(hours.items())
    return data


def by_day(data, first, last, **split):
    """[(date, figures)] for each local day from `first` to `last`."""
    prepare(data)
    out, day = [], first
    while day <= last:
        start = datetime(day.year, day.month, day.day)
        out.append((day, summarise(data, start.timestamp(), (start + timedelta(days=1)).timestamp(), **split)))
        day += timedelta(days=1)
    return out


def plan_weeks(readings):
    """[(start, end)] of the plan's own weeks, from the reset times in the readings. A reset that came early
    starts a new week at that moment."""
    weeks, last = [], None
    for name, ts, pct, resets_at in readings:
        if name != "week" or not resets_at:
            continue
        if last is None or abs(resets_at - last[2]) > 600 or pct < last[1]:
            begin = resets_at - WEEK
            if weeks:
                begin = max(begin, weeks[-1][1]) if abs(resets_at - last[2]) > 600 and pct >= last[1] else \
                    (begin if begin >= weeks[-1][1] - 600 else ts)
                weeks[-1][1] = min(weeks[-1][1], begin)
            weeks.append([begin, resets_at])
        last = (ts, pct, resets_at)
    return [tuple(w) for w in weeks if w[1] - w[0] > 3600]


def by_week(data, now=None, **split):
    """[((start, end), figures)] per plan week. `used` is the last official percentage of that week, blank when the
    readings stopped long before its end; `last_known` then still says (percent, when)."""
    prepare(data)
    now = now or time.time()
    out = []
    for a, b in plan_weeks(data["readings"]):
        figures = summarise(data, a, b, **split)
        last = [(r[2], r[1]) for r in data["readings"] if r[0] == "week" and a <= r[1] < b]
        figures["last_known"] = last[-1] if last else None
        if figures["used"] is not None or not any(split.values()):
            known = last and min(b, now) - last[-1][1] <= GAP
            figures["used"] = last[-1][0] if known else None
        out.append(((a, b), figures))
    return out


def main():
    """python -m claude_usage.trends: print the daily or weekly figures, add marks, bring in saved readings."""
    ask = argparse.ArgumentParser(prog="python -m claude_usage.trends", description=main.__doc__)
    ask.add_argument("--days", type=int, default=30)
    ask.add_argument("--weeks", action="store_true", help="per plan week instead of per day")
    ask.add_argument("--project")
    ask.add_argument("--model")
    ask.add_argument("--mark", nargs=2, metavar=("YYYY-MM-DD[THH:MM]", "TEXT"), help="add an event")
    ask.add_argument("--import-readings", type=Path, metavar="FILE", help="add an older history.jsonl")
    given = ask.parse_args()
    db = store.Store(config.DATA_DIR / "usage.db")
    if given.mark:
        db.mark(datetime.fromisoformat(given.mark[0]).timestamp(), given.mark[1])
    if given.import_readings:
        lines = given.import_readings.read_text(encoding="utf-8").splitlines()
        db.add_readings(sorted((official.Reading.from_dict(json.loads(x)) for x in lines), key=lambda r: r.fetched_at))
    data = db.rows()
    split = {"project": given.project, "model": given.model}
    if given.weeks:
        table = [(datetime.fromtimestamp(a).strftime("%m/%d %H:%M"), f) for (a, _), f in by_week(data, **split)]
    else:
        today = date.today()
        table = [(d.strftime("%m/%d"), f) for d, f in by_day(data, today - timedelta(days=given.days - 1), today, **split)]
    show = (("used", "used %"), ("work_per_point", "$ per 1%"), ("steps", "steps"), ("cost", "$"),
            ("cost_per_step", "$/step"), ("output_per_step", "out/step"), ("tools_per_step", "tools/step"),
            ("chat_size", "chat size"), ("compactions", "compacted"), ("size_before", "size before"),
            ("test_share", "test steps"))
    print("".join(["from".ljust(12)] + [title.rjust(12) for _, title in show]))
    for name, figures in table:
        print("".join([name.ljust(12)] + [("" if figures[k] is None else f"{figures[k]:.1%}" if k == "test_share"
                                           else str(figures[k])).rjust(12) for k, _ in show]))
    for _, ts, text in data["marks"]:
        print(datetime.fromtimestamp(ts).strftime("mark %m/%d %H:%M  "), text)


if __name__ == "__main__":
    main()
