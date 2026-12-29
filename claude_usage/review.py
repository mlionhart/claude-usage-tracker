"""Look back: which past moves cost extra, and what would have been cheaper.

Everything here is measured from your own logs. "Extra" is the API-equivalent cost
beyond what the same message would have cost with a warm cache. Whether a move was
avoidable depends on intent the logs cannot show, so the tips are suggestions.
"""

from dataclasses import dataclass, field

from . import advisor, fmt, pricing

MIN_CONTEXT = 50_000     # smaller chats are cheap either way
MIN_EXTRA = 0.25         # ignore tiny differences
JUST_MISSED = 900        # coming back within 15 minutes after the cache ended
MARGIN = 300             # treat the last 5 minutes of the cache lifetime as already cold


@dataclass
class Event:
    kind: str            # cold, miss, big
    ts: float
    session: str
    title: str
    project: str
    model: str
    context: int
    idle: float
    extra: float
    headline: str
    tip: str
    messages: int = 1


@dataclass
class Review:
    events: list = field(default_factory=list)
    total_cost: float = 0.0
    messages: int = 0
    warm_share: float | None = None
    cold_count: int = 0
    cold_extra: float = 0.0
    miss_count: int = 0
    miss_extra: float = 0.0
    big_messages: int = 0
    big_extra: float = 0.0

    @property
    def extra(self):
        return self.cold_extra + self.miss_extra + self.big_extra


def rewrite_extra(item):
    """Cost of rewriting the uncached part of the prompt, beyond a warm read of it."""
    (price_in, _, price_read), _ = pricing.rates(item.model, item.context)
    tier = 2 if item.write_1h >= item.write_5m else 1.25
    uncached = max(0, item.context - item.cache_read)
    speed = pricing.FAST_MULTIPLIER if item.fast else 1
    return uncached * (price_in * tier - price_read) / 1e6 * speed


def analyze(records, titles, now, cfg, max_age=7 * 86400):
    """Review of main-chat activity in the last `max_age` seconds. `records` is time-sorted."""
    cap = cfg["compact_at"]
    by = {}
    total = 0.0
    for record in reversed(records):
        if record.ts < now - max_age:
            break
        total += record.cost
        if not record.subagent:
            by.setdefault(record.session, []).append(record)
    review = Review(total_cost=total)
    warm = checked = 0
    for session, reverse in by.items():
        items = reverse[::-1]
        ttl = advisor.cache_ttl(items, cfg["cache_ttl_seconds"])
        title = titles.get(session) or session[:8]
        over = [r for r in items if r.context >= cap]
        if over:
            above = sum(max(0, r.context - cap) * pricing.rates(r.model, r.context)[0][2] / 1e6
                        for r in over)
            review.big_messages += len(over)
            review.big_extra += above
            last = over[-1]
            review.events.append(Event(
                "big", last.ts, session, title, last.project, last.model, max(r.context for r in over),
                0.0, above, f"{len(over)} messages above {fmt.count(cap)}",
                f"The tokens beyond {fmt.count(cap)} were re-read on every message, about "
                f"${above:.2f} in all. Compacting at the line would have avoided most of that "
                "(a compaction has its own small cost).", len(over)))
        for before, after in zip(items, items[1:]):
            if after.context < MIN_CONTEXT or after.context < before.context * 0.7:
                continue          # small, or the chat was just compacted or cleared
            checked += 1
            share = after.cache_read / after.context
            if share >= 0.9:
                warm += 1
            if share >= 0.5:
                continue
            extra = rewrite_extra(after)
            if extra < MIN_EXTRA:
                continue
            gap = after.ts - before.ts
            size = fmt.count(after.context)
            if gap >= ttl - MARGIN:
                late = gap - ttl
                review.cold_count += 1
                review.cold_extra += extra
                if 0 <= late <= JUST_MISSED:
                    headline = f"Just missed the cache: back after {fmt.duration(gap)}"
                    tip = (f"The cache had ended {fmt.duration(late)} earlier. A short message sent before "
                           f"the {fmt.duration(ttl)} mark would have kept {size} warm.")
                else:
                    headline = f"Resumed a {size} chat after {fmt.duration(gap)} idle"
                    tip = ("If that task was finished, /clear (or a new chat) would have cost far less. "
                           "If you needed it, /compact before stepping away, while the cache was warm, "
                           "would have shrunk what had to be rewritten.")
                kind = "cold"
            else:
                review.miss_count += 1
                review.miss_extra += extra
                headline = f"Cache missed with only {fmt.duration(gap)} idle"
                tip = ("Something changed the start of the prompt, such as switching model, editing "
                       "CLAUDE.md or changing tools. Avoid changing those mid-chat when it is large.")
                kind = "miss"
            review.events.append(Event(kind, after.ts, session, title, after.project, after.model,
                                       after.context, gap, extra, headline, tip))
    review.messages = checked
    review.warm_share = warm / checked if checked else None
    review.events.sort(key=lambda e: e.extra, reverse=True)
    return review
