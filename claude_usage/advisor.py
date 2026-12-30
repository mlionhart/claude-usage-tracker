"""Per-chat context advice: how big is each chat, is its cache warm, what to do next.

Cache warmth is inferred from the logs. Measured on this account, Claude Code's
cache stays warm for an hour after each message (every message restarts the
clock) and is cold after that. The rules below are rules of thumb, not
Anthropic guidance.
"""

import bisect
import statistics
from dataclasses import dataclass

from . import fmt, pricing

OK, WATCH, ACT = 0, 1, 2
RECENT = 6 * 3600       # chats idle longer than this are shown, but not nagged about
MIN_COLD_COST = 0.75    # a cold cache is only worth a warning above this cost


@dataclass
class Advice:
    session: str
    title: str
    project: str
    model: str
    last_ts: float
    context: int
    window: int
    idle: float
    ttl: int
    cache_left: float
    warm_cost: float
    cold_cost: float
    growth: float | None
    last_reset: float | None
    kind: str             # ok, large, cap, cold, expiring, idle
    level: int
    headline: str
    detail: str
    command: str
    cost_in_window: float = 0.0
    requests_in_window: int = 0
    prompt_cost: float | None = None   # typical cost of one prompt of yours (all its requests)
    prompt_requests: int = 1
    prompt_heavy: float | None = None  # a heavier prompt (about 1 in 5 costs more than this)
    prompt_tokens: int | None = None  # tokens processed by a typical prompt, across all its requests
    prompt_cached: float | None = None  # share of those re-read from the cache
    window_share: float | None = None
    ratio5: float | None = None       # 5-hour percentage points per dollar, learned from readings
    ratio_week: float | None = None
    compact_to: int = 0               # size this chat would have after /compact
    clear_to: int = 0                 # size of a new chat
    fresh_cold: float = 1.0           # share of a new chat's start that is not in the cache yet

    def points5(self, dollars):
        return None if self.ratio5 is None else dollars * self.ratio5

    def pointsweek(self, dollars):
        return None if self.ratio_week is None else dollars * self.ratio_week


def cache_ttl(items, default):
    """1 hour or 5 minutes, judged from which cache tier recent writes used."""
    recent = items[-30:]
    hour = sum(r.write_1h for r in recent)
    short = sum(r.write_5m for r in recent)
    if hour + short < 2000:
        return default
    return 3600 if hour >= short else 300


PROMPT_GAP = 60         # requests closer together than this (seconds) count as one prompt


def _groups(items, starts=None):
    """This chat's last 12 prompts from its last day, each a list of requests. Uses the times you sent
    prompts when the logs have them; otherwise guesses a prompt as a run of requests with no gap over
    PROMPT_GAP."""
    tail = [r for r in items if r.ts >= items[-1].ts - 86400]
    marks = sorted(t for t in (starts or ()) if t >= tail[0].ts - 600)
    groups = []
    if marks:
        for r in tail:
            slot = bisect.bisect_right(marks, r.ts)
            if groups and groups[-1][0] == slot:
                groups[-1][1].append(r)
            else:
                groups.append((slot, [r]))
        groups = [g for _, g in groups]
    else:
        cur = [tail[0]]
        for before, after in zip(tail, tail[1:]):
            if after.ts - before.ts > PROMPT_GAP:
                groups.append(cur)
                cur = []
            cur.append(after)
        groups.append(cur)
    return groups[-12:]


def prompts(items, starts=None):
    """(typical cost, typical requests, heavy cost) of one prompt."""
    groups = _groups(items, starts)
    if len(groups) < 3:
        return None, 1, None
    costs = sorted(sum(r.cost for r in g) for g in groups)
    sizes = sorted(len(g) for g in groups)
    return costs[len(costs) // 2], max(1, sizes[len(sizes) // 2]), costs[int(len(costs) * 0.8)]


def prompt_size(items, starts=None):
    """(typical tokens, share re-read from the cache) of one prompt, or (None, None)."""
    groups = _groups(items, starts)
    if len(groups) < 3:
        return None, None
    sizes = sorted(sum(r.tokens for r in g) for g in groups)
    total = sum(sizes)
    cached = sum(r.cache_read for g in groups for r in g)
    return sizes[len(sizes) // 2], cached / total if total else None


def per_50k(records, now, ratio5):
    """(5-hour points for 50K tokens, share of them cached), at the mix of the last 7 days, or None."""
    recent = [r for r in records if r.ts >= now - 7 * 86400]
    total = sum(r.tokens for r in recent)
    if ratio5 is None or not total:
        return None
    return 50_000 * sum(r.cost for r in recent) / total * ratio5, sum(r.cache_read for r in recent) / total


def last_reset(items):
    found = None
    for before, after in zip(items, items[1:]):
        if before.context > 100_000 and after.context < before.context * 0.5:
            found = after.ts
    return found


def growth(items):
    """Average tokens added per message over the last few messages, if no reset in them."""
    tail = items[-8:]
    if len(tail) < 3 or any(b.context < a.context * 0.7 for a, b in zip(tail, tail[1:])):
        return None
    return max(0.0, (tail[-1].context - tail[0].context) / (len(tail) - 1))


def costs(item, ttl):
    (price_in, _, price_read), _ = pricing.rates(item.model, item.context)
    speed = pricing.FAST_MULTIPLIER if item.fast else 1
    warm = item.context * price_read / 1e6 * speed
    cold = item.context * price_in * (2 if ttl >= 3600 else 1.25) / 1e6 * speed
    return warm, cold


def points_text(points):
    return "under 0.1%" if points < 0.05 else f"{points:.1f}%" if points < 10 else f"{points:.0f}%"


CLEAR_TO = 10_000       # assumed size of a fresh chat (system prompt and tools), until there are enough to measure
COMPACT_TO = 20_000     # assumed size of a chat after /compact (the summary), likewise
MEASURE_DAYS, MEASURE_MIN = 14, 5
WORTH = 0.2             # suggest /compact or /clear only when it cuts this share of a prompt: details get lost


@dataclass
class Sizes:
    compact_to: int = COMPACT_TO
    clear_to: int = CLEAR_TO
    fresh_cold: float = 1.0


def measure_sizes(records, compactions, now):
    """How big your chats really are right after a compaction and at their start: the middle value of the last
    two weeks. `records` is time-sorted. Tools, plugins and memory files make both far bigger than one would guess."""
    since = now - MEASURE_DAYS * 86400
    chats = {}
    for r in records:
        if not r.subagent:
            chats.setdefault(r.session, []).append(r)
    after, fresh, cold = [], [], []
    for items in chats.values():
        first = items[0]
        if first.ts >= since and first.context:
            fresh.append(first.context)
            cold.append(1 - first.cache_read / first.context)
    for c in compactions:
        items = chats.get(c.session)
        if c.ts < since or not items:
            continue
        at = bisect.bisect_right(items, c.ts, key=lambda r: r.ts)
        if 0 < at < len(items):
            after.append(items[at].context)
    sizes = Sizes()
    if len(after) >= MEASURE_MIN:
        sizes.compact_to = int(statistics.median(after))
    if len(fresh) >= MEASURE_MIN:
        sizes.clear_to, sizes.fresh_cold = int(statistics.median(fresh)), statistics.median(cold)
    return sizes


def fresh_cost(a):
    """Dollars to send the first message of a new chat."""
    per_token = a.warm_cost / a.context if a.context else 0
    cold_token = a.cold_cost / a.context if a.context else 0
    return a.clear_to * (per_token * (1 - a.fresh_cold) + cold_token * a.fresh_cold)


def money(a, dollars):
    points = a.points5(dollars)
    return f"${dollars:.2f}" if points is None else f"{points_text(points)} (${dollars:.2f})"


def options(a):
    """Choices for this chat as dicts: name, cost and saving (dollars and text), best. Per prompt when
    known, else per message. Estimates from the sizes in `Sizes`.

    `now`, `cold` and `saved` are [5-hour points or None, dollars]. `cold` is the first prompt after doing this now
    and coming back once the cache is gone."""
    def both(dollars):
        points = a.points5(dollars)
        return [None if points is None else round(points, 3), round(dollars, 4)]

    lost = a.cold_cost - a.warm_cost
    now = next_prompt(a)
    compact, clear = a.context > a.compact_to * 1.2, a.context > a.clear_to * 1.2
    if not compact and not clear:
        return [{"name": "Continue", "cost": money(a, now), "save": "", "note": "", "best": True,
                 "now": both(now), "cold": both((a.prompt_cost or a.warm_cost) + lost), "saved": None}]
    unit = "prompt" if a.prompt_cost is not None else "message"
    n = a.prompt_requests if a.prompt_cost is not None else 1
    steady = a.prompt_cost if a.prompt_cost is not None else a.warm_cost
    other = max(0.0, steady - n * a.warm_cost)             # output and new content, which a smaller chat keeps

    def per(tokens):
        return other + n * a.warm_cost * tokens / a.context

    later = per(a.compact_to)
    fresh = per(a.clear_to) + fresh_cost(a) - a.warm_cost * a.clear_to / a.context
    rows = [
        ("Continue", now, 0.0, f"Each {unit} after costs about {money(a, steady)}."),
        ("/compact", now, steady - later,
         f"Costs the same as a {unit} now, then about {money(a, later)} per {unit}. Saving is per {unit} after."),
        ("/clear", fresh, now - fresh, f"Starts empty, so the context is lost. Saving is on the next {unit}."),
    ]
    cold = {"Continue": steady + lost, "/compact": later + lost * a.compact_to / a.context, "/clear": fresh}
    rows = [r for r in rows if r[0] == "Continue" or (compact if r[0] == "/compact" else clear)]
    # /clear throws the conversation away, so it is only starred for a chat that has gone idle.
    pool = [r for r in rows if r[0] != "/clear" or a.idle > RECENT]
    top = max(pool, key=lambda r: r[2])
    best = top[0] if top[2] >= max(0.10, WORTH * now) else "Continue"
    return [{"name": n_, "cost": money(a, c), "save": money(a, v) if v > 0 else "", "note": note, "best": n_ == best,
             "now": both(c), "cold": both(cold[n_]), "saved": both(v) if v > 0 else None}
            for n_, c, v, note in rows]


def next_prompt(a):
    """Dollars for your next prompt: a typical prompt, plus the one-off cold re-read if the cache is cold."""
    if a.prompt_cost is None:
        return a.warm_cost if a.cache_left > 0 else a.cold_cost
    return a.prompt_cost + (0 if a.cache_left > 0 else a.cold_cost - a.warm_cost)


def cost_level(a):
    """Colour by what the next prompt costs: under 1% of a 5-hour limit green, under 5% amber, else red."""
    cost = next_prompt(a)
    points = a.points5(cost)
    points = cost / 0.38 if points is None else points
    return OK if points < 1 else WATCH if points < 5 else ACT


def judge(a, cap, watch):
    """Fill in kind, level, headline, detail and command."""
    size = fmt.count(a.context)
    left = fmt.duration(a.cache_left) if a.cache_left > 0 else ""
    warn_at = min(600, a.ttl * 0.2)

    def price(dollars):
        points = a.points5(dollars)
        return f"${dollars:.2f}" + ("" if points is None else f" (about {points_text(points)} of your 5-hour limit)")

    fresh, cold = price(a.warm_cost), price(a.cold_cost)
    if a.idle > RECENT:
        a.kind, a.level = "idle", OK
        a.headline = f"Idle for {fmt.duration(a.idle)}"
        a.detail = (f"The cache is cold, so resuming this chat re-reads {size} at about {cold}. "
                    f"A new chat starts at about {price(fresh_cost(a))}.") if a.cold_cost >= MIN_COLD_COST else \
            "Small chat, cheap to resume."
        a.command = "Finished? New chat or /clear. Need it? Resume" if a.cold_cost >= MIN_COLD_COST \
            else "Fine to resume"
    elif a.context >= cap:
        a.kind, a.level = "cap", ACT
        a.headline = f"Large: {size} of context"
        a.detail = (f"Every message re-reads all of it (about {fresh} each while the cache is warm). "
                    "Same task: /compact now, and say what to keep. "
                    "New task: /clear, or start a new chat.")
        a.command = "/compact or /clear"
    elif a.cache_left <= 0 and a.cold_cost >= MIN_COLD_COST:
        a.kind, a.level = "cold", ACT
        a.headline = "Cache is cold"
        a.detail = (f"Your next message re-reads {size} at full price: about {cold} instead of {fresh}. "
                    f"Next task unrelated: /clear (about {price(fresh_cost(a))}). Same task: just continue "
                    "(that message re-warms it), or /compact first to shrink it.")
        a.command = "/clear or continue"
    elif 0 < a.cache_left < warn_at and a.cold_cost >= MIN_COLD_COST:
        a.kind, a.level = "expiring", WATCH
        a.headline = f"Cache ends in {left}"
        a.detail = (f"Any message keeps it warm. If you're stepping away or switching topics, "
                    f"/clear or /compact now while it's cheap; coming back cold would cost about {cold}.")
        a.command = "/compact or /clear"
    elif a.context >= watch:
        a.kind, a.level = "large", WATCH
        a.headline = f"Getting large: {size}"
        eta = ""
        if a.growth and a.growth > 2000 and a.context < cap:
            eta = f" At +{fmt.count(a.growth)} per message, about {int((cap - a.context) / a.growth)} more reach {fmt.count(cap)}."
        a.detail = (f"About {fresh} per message while warm.{eta} At the next stopping point: "
                    "/compact to keep going on the same task, /clear if you're switching.")
        a.command = "/compact at a stopping point"
    else:
        a.kind, a.level = "ok", OK
        a.headline = "Healthy"
        a.detail = f"Small and warm: keep going. About {fresh} per message."
        a.command = "Keep going"
    return a


def assess(records, titles, now, cfg, window_start=None, max_age=86400, ratio5=None, ratio_week=None, starts=None,
           sizes=None, compactions=()):
    """Advice for each chat active in the last day, most recent first. `records` is time-sorted."""
    by = {}
    for record in reversed(records):
        if record.ts < now - max_age:
            break
        if not record.subagent:
            by.setdefault(record.session, []).append(record)
    sizes = sizes or Sizes()
    resets = {}
    for c in compactions:
        resets[c.session] = max(c.ts, resets.get(c.session, 0))
    window_total = sum(r.cost for r in records if window_start and r.ts >= window_start)
    result = []
    for session, reverse in by.items():
        items = reverse[::-1]
        latest = items[-1]
        ttl = cache_ttl(items, cfg["cache_ttl_seconds"])
        idle = max(0.0, now - latest.ts)
        warm, cold = costs(latest, ttl)
        advice = Advice(
            session=session, title=titles.get(session) or session[:8], project=latest.project,
            model=latest.model, last_ts=latest.ts, context=latest.context,
            window=pricing.context_window(latest.model), idle=idle, ttl=ttl,
            cache_left=ttl - idle, warm_cost=warm, cold_cost=cold, growth=growth(items),
            last_reset=resets.get(session) or last_reset(items), kind="", level=OK, headline="", detail="", command="",
            ratio5=ratio5, ratio_week=ratio_week,
            compact_to=sizes.compact_to, clear_to=sizes.clear_to, fresh_cold=sizes.fresh_cold)
        if window_start:
            advice.cost_in_window = sum(r.cost for r in items if r.ts >= window_start)
            advice.requests_in_window = sum(1 for r in items if r.ts >= window_start)
            if window_total > 0:
                advice.window_share = advice.cost_in_window / window_total
        advice.prompt_cost, advice.prompt_requests, advice.prompt_heavy = prompts(items, (starts or {}).get(session))
        advice.prompt_tokens, advice.prompt_cached = prompt_size(items, (starts or {}).get(session))
        result.append(judge(advice, cfg["compact_at"], cfg["watch_at"]))
    return sorted(result, key=lambda a: a.last_ts, reverse=True)


def summary(advice):
    """One short line for the tray tooltip, about the most recent chat."""
    if not advice or advice[0].idle > RECENT:
        return ""
    a = advice[0]
    cache = f"cache {fmt.duration(a.cache_left)}" if a.cache_left > 0 else "cache cold"
    flag = {"cap": " COMPACT", "cold": " (cold)", "expiring": " (ending)", "large": " (big)"}.get(a.kind, "")
    return f"Chat {fmt.count(a.context)} · {cache}{flag}"
