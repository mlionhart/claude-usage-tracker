"""Background loop: tail logs, schedule official checks, publish gauges."""

import json
import logging
import threading
import time

from . import advisor, config, estimate, official, pagedata, pricing, store
from .logs import LogReader

SCAN_SECONDS = 2
ACTIVE_WINDOW = 180
JUMP_POINTS = 5       # an estimated jump this big triggers an early check
EARLY_GAP = 30        # never check officially more often than this
STALE_AFTER = 1500      # grey out only after this long without an official reading (rate limits cause 10-15 min gaps)
COOL_OFF = 900          # after a rate limit, check less often for this long
COOL_OFF_INTERVAL = 180
COMPUTE_BUSY, COMPUTE_IDLE = 5, 10    # seconds between recalculations while logs grow, and while nothing changes
TABLE_SECONDS = 60
SAVE_SECONDS = 300      # how often the daily totals are brought up to date


class State:
    def __init__(self):
        self.five = estimate.Gauge("5-hour")
        self.week = estimate.Gauge("Weekly")
        self.reading = None
        self.error = ""
        self.stale = True
        self.next_check = 0.0
        self.active = False
        self.loading = True
        self.advice = []
        self.unpriced = []      # models without a price: their cost counts as nothing, so say so


def next_delay(failures, rate_limited, retry_after=0):
    """Back-off after failed checks, in seconds."""
    if rate_limited:
        return max(retry_after, min(900, 120 * 2 ** (failures - 1)))
    return min(600, 30 * 2 ** (failures - 1))


class Engine:
    def __init__(self, cfg, on_update, client=None, reader=None, prices=None):
        self.cfg = cfg
        self.on_update = on_update
        self.client = client or official.Client()
        self.prices = prices        # pricecheck.PriceCheck, or None to never ask
        self.reader = reader or LogReader(config.CLAUDE_DIR / "projects", cfg["history_days"])
        self.history_path = config.DATA_DIR / "history.jsonl"
        self.store = store.Store(config.DATA_DIR / "usage.db")
        self.history = self._load_history()
        self.state = State()
        self.records = []
        self.compactions = []
        self.sizes = advisor.Sizes()
        self.unpriced = []
        self.table_list, self.tables_at, self.tables_lock = [], 0.0, threading.Lock()
        self.trends = None      # what the Trends screen shows, rebuilt after each save
        self.backup_error = None
        self.last_computed = 0.0
        self.grown = False
        self.last_saved = 0.0
        self.saving = False
        self.error = ""
        self.failures = 0
        self.last_attempt = 0.0
        self.blocked_until = 0.0
        self.last_rate_limit = 0.0
        self.checking = False
        self.force = True
        self.stop_event = threading.Event()
        self.wake = threading.Event()

    def _load_history(self):
        cutoff = time.time() - 14 * 86400
        readings = []
        try:
            for line in self.history_path.read_text(encoding="utf-8").splitlines():
                try:
                    reading = official.Reading.from_dict(json.loads(line))
                except (ValueError, TypeError, KeyError):
                    continue
                readings.append(reading)
        except OSError:
            return []
        # Everything goes to the permanent store first; only then is this file cut to two weeks.
        saved = self.store.add_readings(readings)
        readings = [r for r in readings if r.fetched_at > cutoff]
        if saved:
            try:
                config.write_whole(self.history_path, "".join(json.dumps(r.to_dict()) + "\n" for r in readings))
            except OSError:
                logging.warning("could not shorten the usage history")
        return readings

    def _write_history(self, readings):
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.history_path, "a", encoding="utf-8") as handle:
                for reading in readings:
                    handle.write(json.dumps(reading.to_dict()) + "\n")
        except OSError:
            logging.warning("could not save usage history")

    def refresh_now(self):
        self.force = True
        self.wake.set()

    def interval(self, now):
        active = now - self.reader.last_activity < ACTIVE_WINDOW
        seconds = self.cfg["poll_active_seconds" if active else "poll_idle_seconds"]
        if now - self.last_rate_limit < COOL_OFF:
            seconds = max(seconds, COOL_OFF_INTERVAL)  # recently throttled: ease off
        return seconds

    def due(self, now):
        if now < self.blocked_until:
            return False
        since = now - self.last_attempt
        if self.force:
            return since >= 10
        if self.failures:
            return True  # blocked_until already enforced the back-off
        if since >= self.interval(now):
            return True
        if since < EARLY_GAP:
            return False
        five = self.state.five
        if not five.estimated:
            return False
        if five.official is None:  # the window rolled over: confirm it soon
            return since >= 2 * EARLY_GAP
        return five.pct - five.official >= JUMP_POINTS

    def check(self):
        try:
            reading = self.client.fetch()
        except official.Deferred as wait:
            self.blocked_until = time.time() + wait.wait
        except official.RateLimited as error:
            self.failures += 1
            self.blocked_until = time.time() + next_delay(self.failures, True, error.retry_after)
            self.error = str(error)
            self.last_rate_limit = time.time()
            logging.warning("rate limited, attempt %s", self.failures)
        except official.FetchError as error:
            self.failures += 1
            self.blocked_until = time.time() + next_delay(self.failures, False)
            self.error = str(error)
            logging.warning("check failed: %s", error)
        except Exception as error:  # an unexpected format must not kill the loop
            self.failures += 1
            self.blocked_until = time.time() + next_delay(self.failures, False)
            self.error = f"Unexpected error: {type(error).__name__}"
            logging.exception("check crashed")
        else:
            self.failures = 0
            self.blocked_until = 0.0
            self.error = ""
            self.history = self.history + [reading]
            self._write_history([reading])
            self.store.add_readings([reading])
        finally:
            self.checking = False
            self.wake.set()

    def compute(self, now=None):
        now = now or time.time()
        history = self.history
        costs = estimate.Costs(self.records)
        state = State()
        enabled = self.cfg["estimates"]
        state.five = estimate.gauge(history, "five_hour", "5-hour", costs, enabled, now, self.cfg["ratio_since"])
        state.week = estimate.gauge(history, "week", "Weekly", costs, enabled, now, self.cfg["ratio_since"])
        state.reading = history[-1] if history else None
        state.error = self.error
        state.stale = not state.reading or now - state.reading.fetched_at > STALE_AFTER
        state.active = now - self.reader.last_activity < ACTIVE_WINDOW
        state.next_check = max(self.blocked_until, self.last_attempt + self.interval(now))
        state.loading = False
        state.unpriced = self.unpriced
        window = state.five.resets_at - state.five.length if state.five.resets_at else None
        state.advice = advisor.assess(self.records, self.reader.titles, now, self.cfg, window,
                                      ratio5=state.five.ratio, ratio_week=state.week.ratio,
                                      starts=self.reader.prompt_starts(), sizes=self.sizes,
                                      compactions=self.compactions)
        return state

    def tables(self, now):
        """The page's tables. They read every record, so a minute-old answer is good enough."""
        with self.tables_lock:
            if now - self.tables_at >= TABLE_SECONDS or now < self.tables_at or not self.table_list:
                self.table_list, self.tables_at = pagedata.build_tables(self.records, self.reader.titles, now), now
            return self.table_list

    def build_page(self):
        self.trends = pagedata.build_trends(self.store)

    def save_totals(self):
        """Bring the permanent hourly totals up to date. The first time, everything still in the logs is read."""
        try:
            now = time.time()
            if self.store.needs_backfill(now):
                everything = LogReader(self.reader.root, history_days=3650)
                everything.scan()
                self.store.save(everything.snapshot(), everything.compacted(), now, full=True)
            else:
                self.store.save(self.records, self.reader.compacted(), now, since=now - self.reader.history)
            self.build_page()
            if self.cfg.get("backup_dir"):
                self.backup_error = self.store.copy_to(self.cfg["backup_dir"], now)
        except Exception:
            logging.exception("could not save the daily totals")
        finally:
            self.saving = False

    def tick(self, woken=True):
        self.grown |= self.reader.scan()
        since = time.time() - self.last_computed
        if not woken and 0 <= since < (COMPUTE_BUSY if self.grown else COMPUTE_IDLE):
            return
        if self.grown or not self.records:
            self.records = self.reader.snapshot()
        self.grown, self.last_computed = False, time.time()
        now = time.time()
        if now - self.last_saved >= SAVE_SECONDS and not self.saving:
            self.last_saved, self.saving = now, True
            self.compactions = list(self.reader.compacted().values())
            self.sizes = advisor.measure_sizes(self.records, self.compactions, now)
            self.unpriced = sorted({r.model for r in self.records if not pricing.rates(r.model)[1]})
            threading.Thread(target=self.save_totals, daemon=True).start()
        self.state = self.compute(now)
        if not self.checking and self.due(now):
            self.checking = True
            self.force = False
            self.last_attempt = now
            threading.Thread(target=self.check, daemon=True).start()
        if self.prices:
            self.prices.offer(now)
        self.on_update(self.state)

    def run(self):
        woken = True
        while not self.stop_event.is_set():
            try:
                self.tick(woken)
            except Exception:
                logging.exception("update failed")
            woken = self.wake.wait(SCAN_SECONDS)    # a finished check or a click: show it at once
            self.wake.clear()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
