"""Permanent totals, kept in one SQLite file next to config.json.

Claude Code deletes its logs after a while, so per-hour totals are saved here and stay. While the logs still
cover an hour it is counted again on each save; once they no longer do, the saved figures are left alone.

Only counts are kept: no message text, no file paths, no chat titles.
"""

import logging
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

from . import pricing

VERSION = 1
COPY_EVERY = 3600
READING_GAP = 1800          # an unchanged percentage is noted again after this long, so real gaps can be told apart
BACKFILL_AFTER = 20 * 86400  # not run for this long: read every log again, not just the recent ones

SCHEMA = """
create table if not exists meta (key text primary key, value text);
create table if not exists hourly (
    hour integer, project text, model text, subagent integer,
    steps integer, output integer, thinking integer, input integer, cache_read integer, write_5m integer,
    write_1h integer, web_searches integer, cost real, priced integer, tools integer, test_steps integer,
    context_sum integer, context_max integer,
    primary key (hour, project, model, subagent)) without rowid;
create table if not exists compactions (id text primary key, ts real, project text, before integer, auto integer);
create table if not exists readings (
    name text, ts real, pct real, resets_at real, primary key (name, ts)) without rowid;
create table if not exists marks (id integer primary key, ts real, text text, unique (ts, text));
"""
COLUMNS = ("steps", "output", "thinking", "input", "cache_read", "write_5m", "write_1h", "web_searches", "cost",
           "priced", "tools", "test_steps", "context_sum", "context_max")


def hour_of(ts):
    return int(ts // 3600) * 3600


def tally(records):
    """{hour: {(project, model, subagent): [COLUMNS]}}"""
    hours = {}
    for r in records:
        key = (r.project, r.model, int(r.subagent))
        row = hours.setdefault(hour_of(r.ts), {}).setdefault(key, [0] * len(COLUMNS))
        for i, value in enumerate((1, r.out, r.thinking, r.inp, r.cache_read, r.write_5m, r.write_1h,
                                   r.web_searches, r.cost)):
            row[i] += value
        row[9] = int(pricing.rates(r.model)[1])
        row[10] += r.tools
        row[11] += int(r.tests)
        row[12] += r.context
        row[13] = max(row[13], r.context)
    return hours


def _same(old, new):
    return old.keys() == new.keys() and all(
        all(abs(a - b) < 1e-9 for a, b in zip(old[key], new[key])) for key in new)


def _steps(db):
    return db.execute("select coalesce(sum(steps), 0) from hourly").fetchone()[0]


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.last = {}          # name -> (ts, pct, resets_at) last written

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.executescript(SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    def _meta(self, db, key):
        row = db.execute("select value from meta where key = ?", (key,)).fetchone()
        return row[0] if row else None

    def needs_backfill(self, now):
        with self.lock, closing(self._open()) as db:
            done, last = self._meta(db, "backfill"), self._meta(db, "saved")
        return done != str(VERSION) or not last or now - float(last) > BACKFILL_AFTER

    def save(self, records, compactions, now, since=0, full=False):
        """Write the hours that changed. An hour is replaced only when at least as many steps are found as before,
        so a log that has been deleted never empties it."""
        hours = tally(records)
        with self.lock, closing(self._open()) as db, db:
            before = {}
            for hour, project, model, sub, *row in db.execute("select * from hourly where hour >= ?", (since,)):
                before.setdefault(hour, {})[(project, model, sub)] = row
            for hour, rows in hours.items():
                if hour < since:            # only part of this hour was read
                    continue
                old = before.get(hour, {})
                if sum(row[0] for row in rows.values()) < sum(row[0] for row in old.values()) or _same(old, rows):
                    continue
                db.execute("delete from hourly where hour = ?", (hour,))
                db.executemany(f"insert into hourly values (?, ?, ?, ?{', ?' * len(COLUMNS)})",
                               [(hour, *key, *row) for key, row in rows.items()])
            db.executemany("insert or ignore into compactions values (?, ?, ?, ?, ?)",
                           [(key, c.ts, c.project, c.before, int(c.auto)) for key, c in compactions.items()])
            db.execute("insert or replace into meta values ('saved', ?)", (str(now),))
            if full:
                db.execute("insert or replace into meta values ('backfill', ?)", (str(VERSION),))

    def copy_to(self, folder, now):
        """Keep a whole, checked copy of the file in `folder`, at most once an hour. Returns what went wrong, or None.

        A plain file copy taken while the app is writing can be broken; SQLite's own backup cannot.
        """
        target, temp = Path(folder) / "usage.db", Path(folder) / "usage.db.new"
        try:
            if target.exists() and 0 <= now - target.stat().st_mtime < COPY_EVERY:
                return None
            target.parent.mkdir(parents=True, exist_ok=True)
            temp.unlink(missing_ok=True)
            with closing(sqlite3.connect(temp)) as copy:
                with self.lock, closing(self._open()) as db:
                    db.backup(copy)
                if copy.execute("pragma integrity_check").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("the copy is damaged")
                steps = _steps(copy)
            if target.exists():
                with closing(sqlite3.connect(target)) as old:
                    if steps < _steps(old):     # steps only ever grow, so this history has lost something
                        temp.unlink()
                        return "the history holds less than its copy, so the copy was kept"
            os.replace(temp, target)
            return None
        except (OSError, sqlite3.Error) as error:
            logging.exception("could not copy the history")
            return f"{type(error).__name__}"

    def add_readings(self, readings):
        """Note each official percentage that changed. Returns False when it could not be saved."""
        try:
            with self.lock, closing(self._open()) as db, db:
                for reading in readings:
                    for name in ("five_hour", "week"):
                        limit = getattr(reading, name)
                        if limit:
                            self._reading(db, name, reading.fetched_at, limit.pct, limit.resets_at)
            return True
        except sqlite3.Error:
            logging.exception("could not save readings")
            self.last = {}
            return False

    def _reading(self, db, name, ts, pct, resets_at):
        last = self.last.get(name)
        if last is None or ts < last[0]:
            last = db.execute("select ts, pct, resets_at from readings where name = ? and ts <= ? "
                              "order by ts desc limit 1", (name, ts)).fetchone()
        same = last and last[1] == pct and abs((last[2] or 0) - (resets_at or 0)) < 180
        if same and ts - last[0] < READING_GAP:
            return
        db.execute("insert or ignore into readings values (?, ?, ?, ?)", (name, ts, pct, resets_at))
        self.last[name] = (ts, pct, resets_at)

    def mark(self, ts, text):
        with self.lock, closing(self._open()) as db, db:
            db.execute("insert or ignore into marks (ts, text) values (?, ?)", (ts, text.strip()[:80]))

    def unmark(self, mark_id):
        with self.lock, closing(self._open()) as db, db:
            db.execute("delete from marks where id = ?", (mark_id,))

    def rows(self, start=0, end=9e12):
        """Everything in a time range: hourly totals as dicts, compactions, readings and marks."""
        with self.lock, closing(self._open()) as db:
            names = ("hour", "project", "model", "subagent") + COLUMNS
            hourly = [dict(zip(names, row)) for row in
                      db.execute("select * from hourly where hour >= ? and hour < ? order by hour", (start, end))]
            pick = lambda sql: db.execute(sql, (start, end)).fetchall()
            return {"hourly": hourly,
                    "compactions": pick("select ts, project, before, auto from compactions where ts >= ? and ts < ? order by ts"),
                    "readings": pick("select name, ts, pct, resets_at from readings where ts >= ? and ts < ? order by ts"),
                    "marks": pick("select id, ts, text from marks where ts >= ? and ts < ? order by ts")}
