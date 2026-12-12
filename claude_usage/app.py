import ctypes
import logging
import logging.handlers
import queue
import subprocess
import sys
import time
import tkinter as tk
import winreg
from pathlib import Path

from . import advisor, config, fmt, icons, mirror, tray
from .dashboard import Dashboard
from .engine import Engine

FIVE, WEEK = 1, 2
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ClaudeUsageTray"
LAUNCHER = Path(__file__).resolve().parent.parent / "ClaudeUsage.pyw"


def startup_command():
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    return subprocess.list2cmdline([str(exe), str(LAUNCHER)])


def starts_with_windows():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, RUN_NAME)[0] == startup_command()
    except OSError:
        return False


def set_startup(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


class Alerts:
    """Notify once when a limit crosses a threshold, and when it resets."""

    def __init__(self, thresholds):
        self.thresholds = sorted(thresholds)
        self.level = {}

    def check(self, gauge):
        """Return a message to show, or None."""
        if gauge.pct is None or gauge.estimated:
            return None  # only official values raise alerts
        level = max((t for t in self.thresholds if gauge.pct >= t), default=0)
        previous = self.level.get(gauge.label)
        self.level[gauge.label] = level
        if previous is None:
            previous = 0  # warn at startup if already high
        if level > previous:
            return f"{gauge.label} usage is at {gauge.pct:.0f}%. It {fmt.reset(gauge)}."
        if previous >= self.thresholds[0] and level == 0:
            return f"{gauge.label} limit has reset."
        return None


class ContextAlerts:
    """Notify once when a chat needs attention: it crossed the compact line, or its cache is ending."""

    def __init__(self):
        self.fired = set()

    def check(self, advice):
        messages = []
        for a in advice:
            cap = (a.session, "cap")
            if a.kind != "cap":
                self.fired.discard(cap)
            if a.idle > advisor.RECENT:
                continue
            if a.kind == "cap" and cap not in self.fired:
                self.fired.add(cap)
                messages.append(f"\"{a.title}\" is at {fmt.count(a.context)} of context. "
                                "Same task: /compact. New task: /clear.")
            elif a.kind == "expiring":
                token = (a.session, "expiring", int(a.last_ts))
                if token not in self.fired:
                    self.fired.add(token)
                    messages.append(f"\"{a.title}\": cache ends in {fmt.duration(a.cache_left)}. "
                                    f"Coming back cold would cost about {advisor.money(a, a.cold_cost)}"
                                    + (" of your 5-hour limit." if a.ratio5 is not None else "."))
        return messages


def tooltip(state, now=None):
    now = now or time.time()
    lines = []
    for name, gauge in (("5h", state.five), ("Week", state.week)):
        line = f"{name} {fmt.pct(gauge)}"
        if gauge.resets_at:
            line += f" · resets {fmt.duration(gauge.resets_at - now)}"
        lines.append(line)
    chat = advisor.summary(state.advice)
    if chat:
        lines.append(chat)
    if state.loading:
        lines.append("Starting…")
    elif state.stale:
        lines.append("STALE: " + (state.error or "no recent official reading"))
    elif state.reading:
        age = int((now - state.reading.fetched_at) // 60)
        lines.append("Official just now" if age < 1 else f"Official {age}m ago")
    return "\n".join(lines)[:127]


class App:
    def __init__(self):
        self.cfg = config.load()
        self.events = queue.Queue()
        self.alerts = Alerts(self.cfg["alert_thresholds"])
        self.context_alerts = ContextAlerts()
        self.root = tk.Tk()
        self.root.withdraw()
        self.tray = tray.Tray([WEEK, FIVE], lambda: self.events.put("toggle"), self.menu)
        self.engine = Engine(self.cfg, self.publish)
        self.mirror = mirror.Mirror(self.cfg, self.engine)
        scale = self.root.winfo_fpixels("1i") / 96
        self.dashboard = Dashboard(self.root, self.engine, scale)
        self.drawn = {}

    # Runs on the engine thread. Shell_NotifyIcon is safe to call from there.
    def publish(self, state):
        size = max(16, tray.icon_size())
        tip = tooltip(state)
        # Added in this order so that 5-hour sits to the left of weekly.
        for icon_id, gauge, filled in ((WEEK, state.week, False), (FIVE, state.five, True)):
            value = None if gauge.pct is None else int(gauge.pct + 0.5)
            key = (value, gauge.estimated, state.stale, size)
            if self.drawn.get(icon_id, (None,))[0] != key:
                image = icons.render(value, filled, gauge.estimated, state.stale, size)
                self.drawn[icon_id] = (key, icons.png(image))
            self.tray.update(icon_id, self.drawn[icon_id][1], tip)
        self.mirror.offer(state)
        if self.cfg["alerts"] and not state.stale:
            for gauge in (state.five, state.week):
                message = self.alerts.check(gauge)
                if message:
                    self.tray.notify("Claude usage", message)
        if self.cfg["context_alerts"]:
            for message in self.context_alerts.check(state.advice):
                self.tray.notify("Claude context", message)

    def toggle_setting(self, name):
        self.cfg[name] = not self.cfg[name]
        config.save(self.cfg)
        self.engine.wake.set()

    def menu(self):
        startup = starts_with_windows()
        return [
            ("Open dashboard", lambda: self.events.put("show"), False),
            ("Refresh now", self.engine.refresh_now, False),
            None,
            ("Estimate between checks", lambda: self.toggle_setting("estimates"), self.cfg["estimates"]),
            ("Usage alerts", lambda: self.toggle_setting("alerts"), self.cfg["alerts"]),
            ("Context alerts", lambda: self.toggle_setting("context_alerts"), self.cfg["context_alerts"]),
            ("Start with Windows", lambda: set_startup(not startup), startup),
            None,
            ("Quit", lambda: self.events.put("quit"), False),
        ]

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event == "quit":
                    self.root.quit()
                    return
                getattr(self.dashboard, event)()
        except queue.Empty:
            pass
        try:
            self.dashboard.refresh()
        except Exception:
            logging.exception("dashboard refresh failed")
        visible = self.dashboard.window and self.dashboard.window.state() == "normal"
        self.root.after(500 if visible else 250, self.poll)

    def run(self, open_dashboard=False):
        self.tray.start()
        self.publish(self.engine.state)
        self.engine.start()
        if open_dashboard:
            self.events.put("show")
        self.root.after(100, self.poll)
        try:
            self.root.mainloop()
        finally:
            self.engine.stop()
            self.tray.stop()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "ClaudeUsageTraySingleton")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        ctypes.windll.user32.MessageBoxW(None, "Claude Usage is already running. Look next to the "
                                         "clock, or under the ^ arrow.", "Claude Usage", 0x40)
        return
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        config.DATA_DIR / "app.log", maxBytes=200_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.info("starting: data=%s claude=%s python=%s", config.DATA_DIR, config.CLAUDE_DIR,
                 sys.executable)
    try:
        App().run("--dashboard" in sys.argv)
    except Exception:
        logging.exception("fatal error")
        raise
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(mutex))
