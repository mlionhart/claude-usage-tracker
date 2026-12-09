"""Background loop: tail logs, schedule official checks, publish gauges."""

import json
import logging
import threading
import time

from . import advisor, config, estimate, official
from .logs import LogReader

SCAN_SECONDS = 2
ACTIVE_WINDOW = 180
JUMP_POINTS = 5       # an estimated jump this big triggers an early check
EARLY_GAP = 30        # never check officially more often than this
STALE_AFTER = 1500      # grey out only after this long without an official reading (rate limits cause 10-15 min gaps)
COOL_OFF = 900          # after a rate limit, check less often for this long
COOL_OFF_INTERVAL = 180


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


def next_delay(failures, rate_limited, retry_after=0):
    """Back-off after failed checks, in seconds."""
    if rate_limited:
        return max(retry_after, min(900, 120 * 2 ** (failures - 1)))
    return min(600, 30 * 2 ** (failures - 1))


class Engine:
    def __init__(self, cfg, on_update, client=None, reader=None):
        self.cfg = cfg
        self.on_update = on_update
        self.client = client or official.Client()
        self.reader = reader or LogReader(config.CLAUDE_DIR / "projects", cfg["history_days"])
        self.history_path = config.DATA_DIR / "history.jsonl"
        self.history = self._load_history()
        self.state = State()
        self.records = []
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
                if reading.fetched_at > cutoff:
                    readings.append(reading)
            self._write_history(readings, "w")
        except OSError:
            pass
        return readings

    def _write_history(self, readings, mode):
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.history_path, mode, encoding="utf-8") as handle:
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
            self._write_history([reading], "a")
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
        window = state.five.resets_at - state.five.length if state.five.resets_at else None
        state.advice = advisor.assess(self.records, self.reader.titles, now, self.cfg, window,
                                      ratio5=state.five.ratio, ratio_week=state.week.ratio,
                                      starts=self.reader.prompt_starts())
        return state

    def tick(self):
        if self.reader.scan() or not self.records:
            self.records = self.reader.snapshot()
        now = time.time()
        self.state = self.compute(now)
        if not self.checking and self.due(now):
            self.checking = True
            self.force = False
            self.last_attempt = now
            threading.Thread(target=self.check, daemon=True).start()
        self.on_update(self.state)

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception:
                logging.exception("update failed")
            self.wake.wait(SCAN_SECONDS)
            self.wake.clear()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()
