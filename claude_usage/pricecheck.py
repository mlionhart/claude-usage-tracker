"""Once a day: does Anthropic's public price page still match the list in pricing.py?

It only tells you. No price is changed by it, because a page read wrongly would make every figure wrong.
The page is public: nothing is sent but the request itself, no login and no account details. Whatever comes back is treated as
untrusted: only model names and prices of the expected shape are kept, everything else is dropped.
"""

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from . import config, official, pricing

URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
EVERY, RETRY = 86400, 6 * 3600
QUIET = 7 * 86400           # this long without a readable page is worth a line
MAX_BYTES = 2_000_000
COLUMNS = ("model", "base input tokens", "5m cache writes", "1h cache writes", "cache hits and refreshes", "output tokens")
NAME = re.compile(r"Claude ([A-Z][a-z]{2,14}) (\d{1,2}(?:\.\d{1,2})?)(?![\w.])")
PRICE = re.compile(r"\$(\d{1,4}(?:\.\d{1,4})?) / MTok(?:<sup>\d{1,2}</sup>)?")
LONG = "claude-haiku-5-5 long"      # the one model with a second price, for long prompts


class Unreadable(Exception):
    pass


def parse(text):
    """{model id: [input, output, cache read, 5-minute write, 1-hour write]} from the page's model table."""
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]
    start = next((i for i, row in enumerate(rows) if tuple(cell.lower() for cell in row) == COLUMNS), None)
    if start is None:
        raise Unreadable("its table has changed")
    found = {}
    for row in rows[start + 2:]:
        name = NAME.match(row[0])
        if len(row) != len(COLUMNS) or not name:
            break       # the next table
        if "retired" in row[0]:
            continue
        prices = [PRICE.fullmatch(cell) for cell in row[1:]]
        if not all(prices):
            raise Unreadable("a price has a new form")
        base, five, hour, read, out = (float(p[1]) for p in prices)
        model = f"claude-{name[1].lower()}-{name[2].replace('.', '-')}"
        found[LONG if model == "claude-haiku-5-5" and "over 100,000" in row[0] else model] = [base, out, read, five, hour]
    if len(set(found) & set(pricing.PRICES)) < 3:
        raise Unreadable("too few known models on it")
    return found


def differences(found):
    """One short line for each difference that matters. Empty when all is well."""
    title = lambda model: re.sub(r"(\d)-(\d)", r"\1.\2", model.removeprefix("claude-")).replace("-", " ").capitalize()
    new, changed = [], []
    for model, (base, out, read, five, hour) in found.items():
        ours = pricing.HAIKU_55_LONG if model == LONG else pricing.PRICES.get(model)
        if ours is None:
            new.append(title(model))
        elif any(abs(a - b) > 1e-9 for a, b in zip((base, out, read, five, hour), (*ours, ours[0] * 1.25, ours[0] * 2))):
            changed.append(title(model))
    return ([f"New Claude model without a price here: {', '.join(new)}"] if new else []) + \
           ([f"Claude price changed: {', '.join(changed)}. Costs here still use the old price"] if changed else [])


def fetch():
    request = urllib.request.Request(URL, headers={"User-Agent": "claude-usage-tray/1.0", "Accept": "text/markdown"})
    try:
        with official.OPENER.open(request, timeout=20) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise Unreadable(f"HTTP {error.code}") from None
    except (OSError, ValueError) as error:
        raise Unreadable(type(error).__name__) from None
    if len(body) > MAX_BYTES:
        raise Unreadable("it is far too large")
    return body.decode("utf-8", "replace")


class PriceCheck:
    def __init__(self, get=fetch):
        self.get, self.path, self.busy = get, config.DATA_DIR / "prices.json", threading.Lock()
        self.tried, self.read, self.found, self.notes = 0.0, 0.0, {}, []
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            tried, read, found = float(saved["tried"]), float(saved["read"]), saved["found"]
            notes = differences(found)          # against today's list: an update of the app clears its own line
            self.tried, self.read, self.found, self.notes = tried, read, found, notes
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def offer(self, now=None):
        """Called on every update; asks the page in the background at most once a day, sooner after a failure."""
        now = now or time.time()
        wait = EVERY if self.read and self.read >= self.tried else RETRY
        if 0 <= now - self.tried < wait or not self.busy.acquire(blocking=False):
            return
        threading.Thread(target=self.check, args=(now,), daemon=True).start()

    def check(self, now):
        try:
            self.tried = now
            self.found = parse(self.get())
            self.read, self.notes = now, differences(self.found)
        except Unreadable as error:
            logging.warning("price page not read: %s", error)
        except Exception:
            logging.exception("price check failed")
        finally:
            try:
                config.write_whole(self.path, json.dumps({"tried": self.tried, "read": self.read, "found": self.found}))
            except OSError:
                logging.warning("could not save the price check")
            self.busy.release()

    def lines(self, now=None):
        now = now or time.time()
        if self.read and now - self.read > QUIET:
            return self.notes + [f"Claude prices last checked {int((now - self.read) // 86400)} days ago"]
        return self.notes
