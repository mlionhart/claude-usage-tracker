"""Optional: push what the page shows to your own server so a phone page can show it.

Off unless `mirror_url` and `mirror_secret` are set in config.json. The snapshot holds
percentages, reset times, chat advice and the Review summary. It never holds your Claude login
or any message text.
"""

import json
import logging
import threading
import time
import urllib.request

from . import advisor, fmt, metrics, pagedata, review, tailnet

INTERVAL = 30       # seconds between pushes; also keeps the page's "updated" time honest
TIMEOUT = 8
MAX_CHATS = 60
CHAT_RANGE = 7 * 86400
REVIEW_EVENTS = 10
KINDS = {"cold": "COLD CACHE", "miss": "CACHE MISS", "big": "TOO LARGE"}

GUIDE = [
    ("/compact", "Same task, big chat. Claude swaps the history for a summary. Say what to keep."),
    ("/clear or a new chat", "New task. Starts empty; CLAUDE.md and your settings still load."),
    ("Warm", "For about an hour after your last message, re-reading the chat is cheap."),
    ("Cold", "After that, the next message re-reads the whole chat at full price: the \"if cold\" figure."),
]


def _gauge(g, now):
    if g.pct is None:
        return None
    pace, elapsed = metrics.window_pace(g, now)
    return {"label": g.label, "pct": round(g.pct, 1), "official": g.official, "estimated": bool(g.estimated),
            "resets_at": g.resets_at, "reset_text": fmt.reset(g, now),
            "elapsed": None if elapsed is None else round(elapsed, 3), "pace": pace}


def _ahead(shown, g, rate, now):
    """Where it is heading: percent at the reset, and when it would reach 100% if that comes first."""
    if shown:
        at_reset, full_at = metrics.projection(g, rate, now)
        shown.update(at_reset=None if at_reset is None else round(at_reset), full_at=full_at)


def _outlook(g, rate, now):
    if g.pct is None:
        return ""
    at_reset, full_at = metrics.projection(g, rate, now)
    if g.pct >= 100:
        return "Limit reached"
    if full_at:
        return f"Burning {rate:.1f}%/h: 100% around {fmt.clock(full_at)}, before reset"
    if at_reset is not None:
        return f"Burning {rate:.1f}%/h: about {at_reset:.0f}% at reset"
    return "Not enough data for a projection yet"


def _steady(a):
    return a.prompt_cost if a.prompt_cost is not None else a.warm_cost


def _pts(a, dollars):
    points = a.points5(dollars)
    return None if points is None else round(points, 3)


def _chat(a, now):
    return {
        "title": a.title, "project": a.project, "model": a.model.replace("claude-", ""),
        "context": a.context, "window": a.window, "idle": int(a.idle), "ttl": a.ttl,
        "cache_left": int(a.cache_left), "warm": round(a.warm_cost, 3), "cold": round(a.cold_cost, 3),
        "warm5": _points(a.points5(a.warm_cost)), "cold5": _points(a.points5(a.cold_cost)),
        "warmw": _points(a.pointsweek(a.warm_cost)), "coldw": _points(a.pointsweek(a.cold_cost)),
        "level": a.level, "kind": a.kind, "headline": a.headline, "detail": a.detail, "command": a.command,
        "options": advisor.options(a),
        "prompt_warm": round(_steady(a), 4), "prompt_cold": round(_steady(a) + a.cold_cost - a.warm_cost, 4),
        "prompt_warm5": _pts(a, _steady(a)), "prompt_cold5": _pts(a, _steady(a) + a.cold_cost - a.warm_cost),
        "prompt_heavy": None if a.prompt_heavy is None else round(a.prompt_heavy + a.cold_cost - a.warm_cost, 4),
        "prompt_heavy_warm": None if a.prompt_heavy is None else round(a.prompt_heavy, 4),
        "prompt_heavy5": None if a.prompt_heavy is None or a.points5(a.prompt_heavy) is None else advisor.points_text(a.points5(a.prompt_heavy)),
        "prompt_heavy5_cold": None if a.prompt_heavy is None or a.points5(a.prompt_heavy + a.cold_cost - a.warm_cost) is None else advisor.points_text(a.points5(a.prompt_heavy + a.cold_cost - a.warm_cost)),
        "prompt_tokens": None if a.prompt_tokens is None else f"{fmt.count(a.prompt_tokens)} · {a.prompt_cached:.0%} cached",
        "cold_note": advisor.money(a, a.cold_cost) if a.cache_left > 0 and a.cold_cost >= advisor.MIN_COLD_COST else "",
        "prompt_reqs": a.prompt_requests if a.prompt_cost is not None else 0,
        "win_cost": round(a.cost_in_window, 2), "win5": _pts(a, a.cost_in_window), "win_requests": a.requests_in_window,
        "share": None if a.window_share is None or not a.cost_in_window else round(a.window_share, 3),
        "compacted_ago": None if not a.last_reset else int(now - a.last_reset),
        "recent": a.idle <= advisor.RECENT, "last_ts": a.last_ts,
    }


def _points(value):
    return None if value is None else advisor.points_text(value)


def snapshot(state, records, titles, cfg, now=None, starts=None, sizes=None, compactions=()):
    now = now or time.time()
    records = list(records)
    window = state.five.resets_at - state.five.length if state.five.resets_at else None
    ratio5, ratio_week = state.five.ratio, state.week.ratio
    tokens_minute, dollars_hour = metrics.burn(records, 30, now)
    five, week = _gauge(state.five, now), _gauge(state.week, now)
    if five:
        rate = state.five.ratio * dollars_hour if state.five.ratio is not None else five["pace"]
        five["outlook"] = _outlook(state.five, rate, now)
        _ahead(five, state.five, rate, now)
    if week:
        week["outlook"] = _outlook(state.week, week["pace"], now)
        _ahead(week, state.week, week["pace"], now)

    start = window if window else now - 5 * 3600
    block = metrics.totals([r for r in records if r.ts >= start])
    reading = state.reading
    extra = {"scoped": [{"label": l.label, "pct": round(l.pct, 1)} for l in reading.scoped] if reading else [],
             "breakdown": [{"name": str(n), "pct": round(s, 1)} for n, s in reading.breakdown] if reading else [],
             "credits": reading.credits if reading else ""}
    block_stats = [
        ["API-equivalent cost", fmt.money(block["cost"])],
        ["Burn rate (30 min)", f"{fmt.count(tokens_minute)} tok/min · {fmt.money(dollars_hour)}/h"],
        ["Requests / sessions", f"{block['requests']} / {block['sessions']}"],
        ["Cache hit rate", f"{block['cache_hit']:.1%}"],
        ["Saved by caching", fmt.money(block["savings"])],
    ]

    advice = advisor.assess(records, titles, now, cfg, window, max_age=CHAT_RANGE,
                            ratio5=ratio5, ratio_week=ratio_week, starts=starts,
                            sizes=sizes, compactions=compactions)
    data = review.analyze(records, titles, now, cfg, CHAT_RANGE)
    share = data.extra / data.total_cost if data.total_cost else 0
    part = lambda dollars: f"{dollars / data.total_cost:.1%}" if data.total_cost else fmt.money(dollars)
    events = [{
        "label": KINDS[e.kind], "kind": e.kind, "title": e.title, "headline": e.headline, "extra": round(e.extra, 2),
        "points": None if ratio5 is None else advisor.points_text(e.extra * ratio5),
        "extra5": None if ratio5 is None else round(e.extra * ratio5, 3),
        "meta": f"{fmt.clock(e.ts)} · {e.title[:50]} · {e.project} · {e.model.replace('claude-', '')} · "
                f"{fmt.count(e.context)}",
        "tip": e.tip} for e in data.events[:REVIEW_EVENTS]]
    size = advisor.per_50k(records, now, ratio5)
    per_50k = "" if not size else (f"50K tokens ≈ {size[0]:.2f}% of your 5-hour limit, at your "
                                   f"7-day mix ({size[1]:.0%} cached). An estimate.")
    return {
        "per_50k": per_50k,
        "five": five, "week": week, "stale": bool(state.stale), "error": state.error or "",
        "extra": extra, "window_stats": block_stats,
        "chats": [_chat(a, now) for a in advice[:MAX_CHATS]],
        "watch_at": cfg["watch_at"], "compact_at": cfg["compact_at"],
        "review": {"total": fmt.money(data.total_cost), "extra": fmt.money(data.extra), "share": round(share, 3),
                   "rows": [["Cold-cache resumes", f"{data.cold_count} · {part(data.cold_extra)}"],
                            ["Unexpected cache misses", f"{data.miss_count} · {part(data.miss_extra)}"],
                            [f"Messages above {fmt.count(cfg['compact_at'])}",
                             f"{data.big_messages:,} · {part(data.big_extra)}"],
                            ["Served from a warm cache",
                             "no data" if data.warm_share is None else f"{data.warm_share:.0%} of {data.messages:,}"]],
                   "events": events},
        "guide": GUIDE,
    }


def view(state, engine, now=None, private=True):
    """Everything the page shows. `private` adds what stays on this PC: the table of chats."""
    now = now or time.time()
    records = engine.records
    shown = snapshot(state, records, engine.reader.titles, engine.cfg, now, starts=engine.reader.prompt_starts(),
                     sizes=engine.sizes, compactions=engine.compactions)
    window = state.five.resets_at - state.five.length if state.five.resets_at else now - 5 * 3600
    shown.update(trends=engine.trends, tables=[t for t in engine.tables(now) if private or t["name"] != "Chats"],
                 last_day=pagedata.last_day(engine.history, now), unpriced=state.unpriced,
                 backup_error=engine.backup_error, price_notes=engine.prices.lines(now) if engine.prices else [],
                 window_more=pagedata.window_rows(records, window, now), loading=state.loading,
                 read_at=state.reading.fetched_at if state.reading else None)
    return shown


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would carry the secret along to wherever a redirect points."""
    def redirect_request(self, *args):
        return None


class Mirror:
    def __init__(self, cfg, engine=None):
        self.cfg = cfg
        self.engine = engine
        self.url = str(cfg.get("mirror_url") or "").rstrip("/")
        self.secret = str(cfg.get("mirror_secret") or "")
        self.server = str(cfg.get("mirror_tailscale_name") or "")
        self.enabled = bool(self.url and self.secret)
        self.noted = ""
        self.last_sent = 0.0
        self.busy = threading.Lock()

    def offer(self, state, now=None):
        """Called on every engine update. Builds and sends in the background, at most every INTERVAL."""
        if not self.enabled or self.engine is None:
            return
        now = now or time.time()
        if now - self.last_sent < INTERVAL or not self.busy.acquire(blocking=False):
            return
        self.last_sent = now
        threading.Thread(target=self._send, args=(state,), daemon=True).start()

    def _note(self, text):
        """One log line per change, not one per push."""
        if text and text != self.noted:
            logging.warning("mirror: %s", text)
        self.noted = text

    def _open(self, request):
        handlers = [_NoRedirect]
        if tailnet.is_local(self.url) or tailnet.applies(self.url, self.server):
            handlers.append(urllib.request.ProxyHandler({}))    # straight there, never through a proxy
        return urllib.request.build_opener(*handlers).open(request, timeout=TIMEOUT)

    def _send(self, state):
        try:
            body = json.dumps(view(state, self.engine, private=False))
            why = tailnet.refusal(self.url, self.server)     # last thing before sending, so the answer is fresh
            if why:
                return self._note(f"nothing sent: {why}")
            open_text = self.url.startswith("http:") and not tailnet.is_local(self.url) \
                and not tailnet.applies(self.url, self.server)
            self._note("mirror_url is plain http without Tailscale, so others on the way can read the secret; "
                       "use https" if open_text else "")
            request = urllib.request.Request(
                self.url + "/push", data=body.encode(), method="POST",
                headers={"Content-Type": "application/json", "X-Push-Secret": self.secret})
            with self._open(request) as reply:
                reply.read()
        except Exception as error:      # the server or tailnet being down must never bother the tray app
            logging.warning("mirror push failed: %s", type(error).__name__)
        finally:
            self.busy.release()
