import time
from datetime import datetime


def pct(gauge):
    if gauge.pct is None:
        return "?"
    return f"{'~' if gauge.estimated else ''}{int(gauge.pct + 0.5)}%"


def duration(seconds):
    minutes = max(0, int(seconds // 60))
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def duration_precise(seconds):
    return f"{max(0, int(seconds))}s" if seconds < 90 else duration(seconds)


def clock(ts):
    when = datetime.fromtimestamp(ts)
    text = when.strftime("%I:%M %p").lstrip("0")
    return text if when.date() == datetime.now().date() else when.strftime("%a ") + text


def reset(gauge, now=None):
    if not gauge.resets_at:
        return "reset time pending"
    return f"resets in {duration(gauge.resets_at - (now or time.time()))} ({clock(gauge.resets_at)})"


def count(number):
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(number) >= limit:
            return f"{number / limit:.1f}{suffix}"
    return str(int(number))


def money(value):
    return f"${value:,.2f}"
