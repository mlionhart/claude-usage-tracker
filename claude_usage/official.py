"""Official usage readings, using the login Claude Code already stores.

The access token is only ever sent to api.anthropic.com and is never logged.
This program does not refresh or rewrite credentials itself. When the token
has expired it asks the Claude Code CLI for `/usage`, which costs no tokens.
"""

import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime

from . import config

URL = "https://api.anthropic.com/api/oauth/usage"
CLI_MIN_GAP = 120
FIVE_HOURS = 5 * 3600
WEEK = 7 * 86400


class FetchError(Exception):
    pass


class RateLimited(FetchError):
    def __init__(self, retry_after=0):
        super().__init__("Rate limited by Anthropic; backing off")
        self.retry_after = retry_after


class Deferred(FetchError):
    """Too soon to ask again; not a failure."""

    def __init__(self, wait):
        super().__init__("Waiting to retry through Claude Code")
        self.wait = wait


@dataclass
class Limit:
    label: str
    pct: float
    resets_at: float | None
    length: int


@dataclass
class Reading:
    fetched_at: float
    five_hour: Limit | None
    week: Limit | None
    scoped: list = field(default_factory=list)      # per-model weekly limits
    breakdown: list = field(default_factory=list)   # [(surface, % of weekly limit)]
    credits: str = ""
    source: str = "api"

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(data):
        data = dict(data)
        for name in ("five_hour", "week"):
            data[name] = Limit(**data[name]) if data.get(name) else None
        data["scoped"] = [Limit(**item) for item in data.get("scoped", [])]
        return Reading(**data)


def _epoch(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() if text else None


def _limit(label, data, length):
    if not isinstance(data, dict) or data.get("utilization") is None:
        return None
    return Limit(label, float(data["utilization"]), _epoch(data.get("resets_at")), length)


def parse_api(data, now=None):
    reading = Reading(
        fetched_at=now or time.time(),
        five_hour=_limit("5-hour", data.get("five_hour"), FIVE_HOURS),
        week=_limit("Weekly", data.get("seven_day"), WEEK),
    )
    if not reading.five_hour and not reading.week:
        raise FetchError("Usage response had no limits (the format may have changed)")
    for item in data.get("limits") or []:
        scope = item.get("scope")
        if scope and item.get("percent") is not None:
            model = (scope.get("model") or {}) if isinstance(scope, dict) else {}
            name = model.get("display_name") or model.get("id") or "scoped"
            reading.scoped.append(Limit(f"Weekly ({name})", float(item["percent"]),
                                        _epoch(item.get("resets_at")), WEEK))
    if not reading.scoped:
        for key, name in (("seven_day_opus", "Opus"), ("seven_day_sonnet", "Sonnet"),
                          ("seven_day_cowork", "Cowork"), ("seven_day_oauth_apps", "Apps")):
            limit = _limit(f"Weekly ({name})", data.get(key), WEEK)
            if limit:
                reading.scoped.append(limit)
    for row in (data.get("seven_day_breakdown") or {}).get("rows") or []:
        reading.breakdown.append((row.get("display_name") or row.get("key"),
                                  row.get("percent_of_limit") or 0))
    extra = data.get("extra_usage") or {}
    if extra:
        scale = 10 ** (extra.get("decimal_places") or 2)
        used = (extra.get("used_credits") or 0) / scale
        cap = extra.get("monthly_limit")
        text = f"{used:.2f} {extra.get('currency') or ''}".strip()
        if cap is not None:
            text += f" of {cap / scale:.2f} monthly limit"
        reading.credits = text + ("" if extra.get("is_enabled") else " (off)")
    return reading


CLI_LINE = re.compile(
    r"Current (session|week \(([^)]*)\)):\s*([\d.]+)% used(?:[^\n]*?resets ([^(\n]+?)\s*(?:\(|$))?",
    re.MULTILINE)


def parse_cli_time(text, now):
    """Parse 'Nov 29, 2:29pm' or '2pm' (local time) from /usage output."""
    if not text:
        return None
    today = datetime.fromtimestamp(now)
    text = text.strip().replace(" at ", ", ")
    for pattern in ("%Y %b %d, %I:%M%p", "%Y %b %d, %I%p"):
        try:
            when = datetime.strptime(f"{today.year} {text}", pattern)
        except ValueError:
            continue
        if when.timestamp() < now - 180 * 86400:
            when = when.replace(year=today.year + 1)
        return when.timestamp()
    for pattern in ("%I:%M%p", "%I%p"):
        try:
            clock = datetime.strptime(text, pattern)
        except ValueError:
            continue
        when = today.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0).timestamp()
        return when if when > now else when + 86400
    return None


def parse_cli(text, now=None):
    now = now or time.time()
    reading = Reading(fetched_at=now, five_hour=None, week=None, source="cli")
    for kind, scope, pct, resets in CLI_LINE.findall(text):
        when = parse_cli_time(resets, now)
        if kind == "session":
            reading.five_hour = Limit("5-hour", float(pct), when, FIVE_HOURS)
        elif scope == "all models":
            reading.week = Limit("Weekly", float(pct), when, WEEK)
        else:
            reading.scoped.append(Limit(f"Weekly ({scope})", float(pct), when, WEEK))
    if not reading.five_hour and not reading.week:
        raise FetchError("Claude Code is not signed in. Run `claude` in a terminal, then /login")
    return reading


def broken_install(exe):
    """Why `exe` cannot run, or "". An interrupted npm install leaves a text placeholder named claude.exe,
    and starting it makes Windows show an 'Unsupported 16-Bit Application' dialog."""
    folder = os.path.dirname(exe)
    for candidate in (exe, os.path.join(folder, "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")):
        if candidate.lower().endswith(".exe") and os.path.isfile(candidate):
            with open(candidate, "rb") as handle:
                if handle.read(2) != b"MZ":
                    return "Claude Code is not installed properly (claude.exe is a placeholder). Reinstall it with npm and allow its install script"
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would carry the login along to wherever a redirect points."""
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self):
        self.last_cli = 0.0

    def _token(self):
        try:
            data = json.loads((config.CLAUDE_DIR / ".credentials.json").read_text(encoding="utf-8"))
            oauth = data["claudeAiOauth"]
            if oauth["expiresAt"] / 1000 < time.time() + 30:
                return None
            return oauth["accessToken"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _get(self, token):
        request = urllib.request.Request(URL, headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "claude-usage-tray/1.0",
        })
        try:
            with OPENER.open(request, timeout=20) as response:
                return parse_api(json.load(response))
        except urllib.error.HTTPError as error:
            if error.code == 429:
                retry = error.headers.get("retry-after") or "0"
                raise RateLimited(int(retry) if retry.isdigit() else 0) from None
            if error.code in (401, 403):
                return None
            raise FetchError(f"Usage service returned HTTP {error.code}") from None
        except (OSError, ValueError) as error:
            raise FetchError(f"Could not reach the usage service ({type(error).__name__})") from None

    def _cli(self):
        exe = shutil.which("claude")
        if not exe:
            raise FetchError("Login expired and the `claude` command was not found")
        problem = broken_install(exe)
        if problem:
            raise FetchError(problem)
        wait = CLI_MIN_GAP - (time.time() - self.last_cli)
        if wait > 0:
            raise Deferred(wait)
        self.last_cli = time.time()
        env = {k: v for k, v in os.environ.items()
               if k == "CLAUDE_CONFIG_DIR" or not k.startswith(("CLAUDE", "ANTHROPIC"))}
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            ctypes.windll.kernel32.SetErrorMode(0x8003)    # no error dialogs from a child that fails to start
        try:
            result = subprocess.run(
                [exe, "-p", "/usage"], cwd=config.DATA_DIR, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as error:
            raise FetchError(f"Claude Code did not answer ({type(error).__name__})") from None
        logging.info("asked Claude Code for /usage (exit %s)", result.returncode)
        return result.stdout or ""

    def fetch(self):
        token = self._token()
        if token:
            reading = self._get(token)
            if reading:
                return reading
        text = self._cli()
        fresh = self._token()
        if fresh and fresh != token:
            reading = self._get(fresh)
            if reading:
                return reading
        return parse_cli(text)
