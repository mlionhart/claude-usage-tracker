"""The slower parts of the page's data: trends from the saved totals, and the tables."""

import time
from datetime import date, datetime, timedelta

from . import fmt, metrics, trends

DAYS = 120              # how far back the Trends screen goes
SPLITS = 5              # projects (and models) that get their own line of figures
FIGURES = ("used", "work_per_point", "cost", "cost_per_step", "output_per_step", "tools_per_step", "chat_size",
           "compactions", "size_before", "test_share", "steps")


def week_days(readings, start, now):
    """[(date, points or None)] for each local day of the plan week that began at `start`. None: no readings."""
    inside = [r for r in readings if r[0] == "week" and start <= r[1] <= now]
    climbs = trends.climbs(inside)
    if inside and inside[0][1] - start <= trends.GAP:       # what was used between the reset and the first reading
        climbs.insert(0, (start, inside[0][1], inside[0][2]))
    seen = {}
    for _, ts, points in climbs:
        day = datetime.fromtimestamp(ts).date()
        seen[day] = seen.get(day, 0) + points
    first, last = datetime.fromtimestamp(start).date(), datetime.fromtimestamp(start + trends.WEEK - 1).date()
    return [((first + timedelta(days=i)).isoformat(), seen.get(first + timedelta(days=i)))
            for i in range((last - first).days + 1)]


def _figures(found):
    return [found[name] for name in FIGURES]


def build_trends(store, now=None):
    """Every figure per day and per plan week, for everything and for the biggest projects and models."""
    now = now or time.time()
    today = datetime.fromtimestamp(now).date()
    data = trends.prepare(store.rows())
    days, by_day = [], {}
    for row in data["hourly"]:
        by_day.setdefault(datetime.fromtimestamp(row["hour"]).date(), []).append(row)
    first = max(min(by_day, default=today), today - timedelta(days=DAYS - 1))
    while first <= today:
        days.append(first)
        first += timedelta(days=1)
    edges = [datetime(d.year, d.month, d.day).timestamp() for d in days + [today + timedelta(days=1)]]
    weeks = [w for w in trends.plan_weeks(data["readings"]) if w[1] > edges[0]]
    recent = [r for r in data["hourly"] if r["hour"] >= now - 30 * 86400]

    def biggest(field):
        spent = {}
        for row in recent:
            spent[row[field]] = spent.get(row[field], 0) + row["cost"]
        return sorted((k for k in spent if k != "?"), key=spent.get, reverse=True)[:SPLITS]

    official = {span[0]: figures for span, figures in trends.by_week(data, now)}
    series = []
    for kind, names in (("all", [None]), ("project", biggest("project")), ("model", biggest("model"))):
        for name in names:
            split = {} if name is None else {kind: name}
            daily = []
            for i, day in enumerate(days):
                part = {**data, "hourly": by_day.get(day, [])}
                daily.append(_figures(trends.summarise(part, edges[i], edges[i + 1], **split)))
            weekly = [_figures(official[a] if name is None else trends.summarise(data, a, b, **split))
                      for a, b in weeks]
            series.append({"kind": kind, "name": name or "Everything", "days": daily, "weeks": weekly})
    current = weeks[-1] if weeks and weeks[-1][1] > now else None
    return {"figures": FIGURES, "days": [d.isoformat() for d in days], "weeks": weeks, "series": series,
            "marks": [[i, ts, text] for i, ts, text in data["marks"]],
            "week_days": week_days(data["readings"], current[0], now) if current else []}


def last_day(history, now):
    """[[time, 5-hour, week]] for the last 24 hours: changes, and one at least every 20 minutes."""
    points = []
    for reading in history:
        if reading.fetched_at < now - 86400:
            continue
        row = [int(reading.fetched_at)] + [limit.pct if limit else None for limit in (reading.five_hour, reading.week)]
        if not points or row[1:] != points[-1][1:] or row[0] - points[-1][0] >= 1200:
            points.append(row)
    return points


def build_tables(records, titles, now=None):
    """The tables, as text."""
    now = now or time.time()
    week = [r for r in records if r.ts >= now - 7 * 86400]
    total = sum(r.cost for r in week) or 1
    count, money = fmt.count, fmt.money
    tables = [
        {"name": "Periods", "head": ["Period", "Cost", "Tokens", "Input", "Output", "Cache read", "Cache write", "Steps",
                                     "Chats"],
         "rows": [[name, money(t["cost"]), count(t["tokens"]), count(t["inp"]), count(t["out"]), count(t["cache_read"]),
                   count(t["cache_write"]), t["requests"], t["sessions"]] for name, t in metrics.periods(records, now)]},
        {"name": "Models", "note": "Last 7 days",
         "head": ["Model", "Cost", "Share", "Tokens", "Output", "Thinking", "From cache", "Steps"],
         "rows": [[model.replace("claude-", ""), money(t["cost"]), f"{t['cost'] / total:.0%}", count(t["tokens"]),
                   count(t["out"]), count(t["thinking"]), f"{t['cache_hit']:.1%}", t["requests"]]
                  for model, t, _ in metrics.grouped(week, lambda r: r.model)]},
        {"name": "Projects", "note": "Last 7 days", "head": ["Project", "Cost", "Share", "Tokens", "Steps", "Chats"],
         "rows": [[project, money(t["cost"]), f"{t['cost'] / total:.0%}", count(t["tokens"]), t["requests"],
                   t["sessions"]] for project, t, _ in metrics.grouped(week, lambda r: r.project)]},
    ]
    groups = sorted(metrics.grouped(week, lambda r: r.session), key=lambda g: g[2][-1].ts, reverse=True)
    rows = []
    for session, t, items in groups[:100]:
        main = next((r for r in reversed(items) if not r.subagent), items[-1])
        rows.append([titles.get(session, session[:8]), items[-1].project, money(t["cost"]), count(t["tokens"]),
                     count(main.context), fmt.clock(items[-1].ts)])
    tables.append({"name": "Chats", "note": "Last 7 days",
                   "head": ["Chat", "Project", "Cost", "Tokens", "Size", "Last active"], "rows": rows})
    return tables


def window_rows(records, start, now):
    """This 5-hour window on this PC."""
    block = metrics.totals([r for r in records if r.ts >= start])
    week = metrics.totals([r for r in records if r.ts >= now - 7 * 86400])
    tokens_minute, dollars_hour = metrics.burn(records, 30, now)
    share = lambda part: f"{part / week['cost']:.0%}" if week["cost"] else "0%"
    return [
        ["Cost at list price", fmt.money(block["cost"])],
        ["Speed, last 30 min", f"{fmt.count(tokens_minute)} tokens/min · {fmt.money(dollars_hour)}/h"],
        ["Steps / chats", f"{block['requests']} / {block['sessions']}"],
        ["Input / output", f"{fmt.count(block['inp'])} / {fmt.count(block['out'])}"],
        ["Thinking tokens", fmt.count(block["thinking"])],
        ["Cache read / write", f"{fmt.count(block['cache_read'])} / {fmt.count(block['cache_write'])}"],
        ["Served from cache", f"{block['cache_hit']:.1%}"],
        ["Saved by caching", fmt.money(block["savings"])],
        ["Web searches", str(block["web_searches"])],
        ["Subagents, last 7 days", f"{share(week['subagent_cost'])} of cost"],
        ["Above 150K, last 7 days", f"{share(week['big_context_cost'])} of cost"],
    ]
