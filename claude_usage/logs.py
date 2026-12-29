"""Incrementally read the transcripts Claude Code writes under ~/.claude/projects."""

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from . import pricing


@dataclass(slots=True)
class Record:
    ts: float
    model: str
    session: str
    project: str
    subagent: bool
    inp: int
    out: int
    thinking: int
    cache_read: int
    write_5m: int
    write_1h: int
    web_searches: int
    fast: bool
    cost: float
    tools: int = 0          # tool calls in this response
    tests: bool = False     # a command in it looks like a test run (a guess from its text)

    @property
    def context(self):
        return self.inp + self.cache_read + self.write_5m + self.write_1h

    @property
    def tokens(self):
        return self.context + self.out


TEST_COMMAND = re.compile(r"\b(pytest|unittest|vitest|jest)\b|run_tests\.py|\b(npm|pnpm|yarn)( run)? test\b"
                          r"|\b(cargo|go|dotnet) test\b")
WORKTREE = re.compile(r"[\\/]\.claude[\\/]worktrees[\\/].*$")


def project_of(cwd):
    """The project folder's name. A Claude worktree counts as the project it was made from."""
    return os.path.basename(WORKTREE.sub("", (cwd or "").replace("\\", "/")).rstrip("/")) or "?"


def tool_calls(message):
    """{id: looks like a test run} for the tool calls on this line."""
    calls = {}
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            given = block.get("input")
            command = given.get("command") if isinstance(given, dict) else None
            calls[block.get("id")] = bool(isinstance(command, str) and TEST_COMMAND.search(command))
    return calls


INJECTED = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def typed(entry):
    """True when a person sent this message. Newer logs say so; older ones are judged by how the text starts
    (task notices, commands and interruptions are written by the program)."""
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return origin["kind"] == "human"
    content = (entry.get("message") or {}).get("content")
    if not isinstance(content, str):
        blocks = [b for b in content or [] if isinstance(b, dict)]
        if any(b.get("type") == "image" for b in blocks):
            return True
        content = " ".join(b.get("text") or "" for b in blocks)
    content = INJECTED.sub("", content).strip()
    return bool(content) and not content.startswith(("<", "[Request interrupted"))


@dataclass(slots=True)
class Compaction:
    ts: float
    session: str
    project: str
    before: int
    auto: bool


def parse_line(line):
    """Return (key, Record, its tool calls) for a line carrying token usage, otherwise None."""
    try:
        entry = json.loads(line)
        message = entry["message"]
        usage = message["usage"]
        model = message.get("model") or ""
        if entry.get("type") != "assistant" or not model.startswith("claude"):
            return None
        ts = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
        writes = usage.get("cache_creation") or {}
        write_5m = writes.get("ephemeral_5m_input_tokens") or 0
        write_1h = writes.get("ephemeral_1h_input_tokens") or 0
        if not writes:
            write_5m = usage.get("cache_creation_input_tokens") or 0
        inp = usage.get("input_tokens") or 0
        out = usage.get("output_tokens") or 0
        read = usage.get("cache_read_input_tokens") or 0
        searches = (usage.get("server_tool_use") or {}).get("web_search_requests") or 0
        fast = usage.get("speed") == "fast"
        record = Record(
            ts=ts, model=model,
            session=entry.get("sessionId") or "?",
            project=project_of(entry.get("cwd")),
            subagent=bool(entry.get("isSidechain")),
            inp=inp, out=out,
            thinking=(usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0,
            cache_read=read, write_5m=write_5m, write_1h=write_1h,
            web_searches=searches, fast=fast,
            cost=pricing.cost(model, inp, out, read, write_5m, write_1h, searches, fast),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    # One response spans several lines (and can be copied into forked
    # sessions), so records are keyed by response and counted once.
    key = (message.get("id"), entry.get("requestId"))
    if key == (None, None):
        key = (entry.get("uuid"), None)
    return key, record, tool_calls(message)


WALK_BUSY, WALK_IDLE = 5, 10     # seconds between full looks for new log files


class LogReader:
    def __init__(self, root, history_days=30):
        self.root = str(root)
        self.history = history_days * 86400
        self.offsets = {}
        self.records = {}
        self.titles = {}
        self.renamed = set()    # sessions you named yourself, which beat the automatic name
        self.starts = {}        # session -> set of times you sent a prompt
        self.calls = {}         # response key -> {tool call id: is a test run}; one response spans several lines
        self.compactions = {}   # id -> Compaction
        self.known = []         # log files found by the last full walk
        self.walked = 0.0
        self.last_activity = 0.0
        self.lock = threading.Lock()

    def _files(self, folder):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        yield from self._files(entry.path)
                    elif entry.name.endswith(".jsonl"):
                        yield entry.path
        except OSError:
            return

    def scan(self):
        """Read whatever was appended since the last scan. Returns True if anything changed."""
        now = time.time()
        cutoff = now - self.history
        changed = False
        # Looking through every folder is the slow part, so do it less often while nothing happens.
        if now - self.walked >= (WALK_BUSY if now - self.last_activity < 60 else WALK_IDLE):
            self.known, self.walked = list(self._files(self.root)), now
        for path in self.known:
            try:
                # os.stat, not DirEntry.stat: the latter can be stale on Windows
                # while another process still has the file open.
                stat = os.stat(path)
                offset = self.offsets.get(path, 0)
                if stat.st_size == offset or stat.st_mtime < cutoff:
                    continue
                if stat.st_size < offset:
                    offset = 0
                self.last_activity = max(self.last_activity, stat.st_mtime)
                with open(path, "rb") as handle:
                    handle.seek(offset)
                    for raw in handle:
                        if not raw.endswith(b"\n"):
                            break  # still being written; pick it up next time
                        offset += len(raw)
                        changed |= self._take(raw, cutoff)
                self.offsets[path] = offset
            except OSError:
                continue
        return changed

    def _take(self, raw, cutoff):
        if b'"custom-title"' in raw[:80]:
            try:
                entry = json.loads(raw)
                self.titles[entry["sessionId"]] = str(entry["customTitle"])
                self.renamed.add(entry["sessionId"])
            except (ValueError, KeyError, TypeError):
                pass
            return False
        if b'"ai-title"' in raw[:80]:
            try:
                entry = json.loads(raw)
                if entry["sessionId"] not in self.renamed:
                    self.titles[entry["sessionId"]] = str(entry["aiTitle"])
            except (ValueError, KeyError, TypeError):
                pass
            return False
        if b'"subtype":"compact_boundary"' in raw:
            return self._compaction(raw, cutoff)
        if b'"usage"' not in raw:
            if b'"type":"user"' in raw and b'"tool_result"' not in raw:
                self._prompt(raw, cutoff)
            return False
        parsed = parse_line(raw)
        if not parsed or parsed[1].ts < cutoff:
            return False
        key, record, found = parsed
        with self.lock:
            old = self.records.get(key)
            if found:
                self.calls.setdefault(key, {}).update(found)
            calls = self.calls.get(key, {})
            kept = old if old and old.out > record.out else record
            if old:
                kept.ts = min(old.ts, record.ts)
            kept.tools, kept.tests = len(calls), any(calls.values())
            self.records[key] = kept
        return True

    def _compaction(self, raw, cutoff):
        try:
            entry = json.loads(raw)
            if entry.get("subtype") != "compact_boundary":
                return False
            about = entry.get("compactMetadata") or {}
            ts = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
            if ts < cutoff:
                return False
            with self.lock:
                self.compactions.setdefault(entry["uuid"], Compaction(
                    ts, entry.get("sessionId") or "?", project_of(entry.get("cwd")),
                    int(about.get("preTokens") or 0), about.get("trigger") != "manual"))
            return True
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def compacted(self):
        with self.lock:
            return dict(self.compactions)

    def _prompt(self, raw, cutoff):
        """Note when you sent a prompt (a user line that is not a tool result or injected context)."""
        try:
            entry = json.loads(raw)
            if (entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain")
                    or entry.get("isCompactSummary") or "toolUseResult" in entry or not typed(entry)):
                return
            ts = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
            if ts >= cutoff:
                with self.lock:
                    self.starts.setdefault(entry["sessionId"], set()).add(ts)
        except (ValueError, KeyError, TypeError, AttributeError):
            pass

    def prompt_starts(self):
        with self.lock:
            return {k: list(v) for k, v in self.starts.items()}

    def snapshot(self):
        with self.lock:
            return sorted(self.records.values(), key=lambda r: r.ts)
