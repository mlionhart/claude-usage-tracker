"""The permanent totals, the figures drawn from them, and what the log reader feeds them. All data is made up."""
import json
import logging
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from claude_usage import advisor, config, engine, estimate, logs, official, pricecheck, pricing, store, trends
from claude_usage.logs import Compaction, LogReader, Record

DAY = datetime(2027, 1, 13).timestamp()
MODEL = "claude-opus-5-6"


def rec(ts, project="alpha", cost=1.0, session="s", context=1000, read=0, sub=False, model=MODEL, tools=1, tests=False):
    return Record(ts, model, session, project, sub, context - read, 100, 0, read, 0, 0, 0, False, cost, tools, tests)


def reading(ts, week, resets, five=None):
    return official.Reading(ts, official.Limit("5-hour", five, ts + 9000, 18000) if five is not None else None,
                            official.Limit("Weekly", week, resets, 604800))


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db = store.Store(self.folder / "usage.db")
        for patch in (mock.patch.object(config, "DATA_DIR", self.folder),):
            patch.start()
            self.addCleanup(patch.stop)


class StoreTests(Folder):
    def test_survives_a_restart_and_logs_that_were_deleted(self):
        records = [rec(DAY + 60), rec(DAY + 120), rec(DAY + 7200)]
        self.db.save(records, {}, DAY + 9000, full=True)
        again = store.Store(self.folder / "usage.db")
        self.assertFalse(again.needs_backfill(DAY + 9000))
        again.save(records[:1], {}, DAY + 9100)                     # one log is gone: the hour stays as it was
        self.assertEqual([r["steps"] for r in again.rows()["hourly"]], [2, 1])
        again.save(records + [rec(DAY + 180)], {}, DAY + 9200)      # more found: counted again, not added on top
        self.assertEqual([r["steps"] for r in again.rows()["hourly"]], [3, 1])

    def test_half_read_first_hour_is_left_alone(self):
        self.db.save([rec(DAY + 60), rec(DAY + 3700)], {}, DAY + 9000, since=DAY + 30)
        self.assertEqual([r["hour"] for r in self.db.rows()["hourly"]], [DAY + 3600])

    def test_nothing_is_written_when_nothing_changed(self):
        self.db.save([rec(DAY + 60)], {}, DAY + 100)
        with mock.patch.object(store, "_same", wraps=store._same) as same:
            self.db.save([rec(DAY + 60)], {}, DAY + 200)
        self.assertTrue(same.called and store._same({("a",): [1]}, {("a",): [1]}))

    def test_a_long_pause_reads_every_log_again(self):
        self.assertTrue(self.db.needs_backfill(DAY))
        self.db.save([], {}, DAY, full=True)
        self.assertTrue(self.db.needs_backfill(DAY + 21 * 86400))

    def test_readings_keep_changes_and_a_sign_of_life(self):
        self.db.add_readings([reading(DAY + i * 120, 5 + (i > 20), DAY + 90000) for i in range(41)])
        rows = [r for r in self.db.rows()["readings"]]
        self.assertEqual([r[2] for r in rows], [5, 5, 6, 6][:len(rows)])
        self.assertLess(len(rows), 6)

    def test_marks(self):
        self.db.mark(DAY, " 2x starts ")
        self.db.mark(DAY, "2x starts")
        [(number, ts, text)] = self.db.rows()["marks"]
        self.assertEqual((ts, text), (DAY, "2x starts"))
        self.db.unmark(number)
        self.assertEqual(self.db.rows()["marks"], [])

    def test_the_copy_is_whole_hourly_and_never_replaced_by_less(self):
        folder, now = self.folder / "copies", time.time()
        self.db.save([rec(DAY), rec(DAY + 60)], {}, now)
        self.db.mark(DAY, "a mark")
        self.assertIsNone(self.db.copy_to(folder, now))
        copy = store.Store(folder / "usage.db")
        self.assertEqual(copy.rows(), self.db.rows())
        self.db.save([rec(DAY + 7200)], {}, now)
        self.assertIsNone(self.db.copy_to(folder, now + 60))            # not an hour yet
        self.assertEqual(len(copy.rows()["hourly"]), 1)
        self.assertIsNone(self.db.copy_to(folder, now + 4000))
        self.assertEqual(copy.rows(), self.db.rows())
        empty = store.Store(self.folder / "started-again.db")
        self.assertIn("less than its copy", empty.copy_to(folder, now + 9000))
        self.assertEqual(copy.rows(), self.db.rows())
        self.assertEqual([p.name for p in folder.iterdir()], ["usage.db"])
        (self.folder / "a-file").write_text("x")
        with self.assertLogs(level=logging.ERROR):
            self.assertTrue(self.db.copy_to(self.folder / "a-file" / "sub", now))

    def test_only_counts_and_names_are_stored(self):
        columns = set("hour project model subagent".split()) | set(store.COLUMNS)
        self.db.save([rec(DAY, session="secret-session")], {}, DAY + 1)
        self.assertEqual(set(self.db.rows()["hourly"][0]), columns)
        self.assertNotIn(b"secret-session", (self.folder / "usage.db").read_bytes())


class HistoryFileTests(Folder):
    def start(self):
        return engine.Engine(config.load(), lambda s: None, object(), LogReader(self.folder / "none"))

    def test_old_readings_reach_the_store_before_the_file_is_cut(self):
        now = time.time()
        lines = [json.dumps(reading(now - days * 86400, 10, now + 86400).to_dict()) for days in (20, 3)]
        (self.folder / "history.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        started = self.start()
        self.assertEqual(len(started.history), 1)
        self.assertEqual(len(started.store.rows()["readings"]), 2)
        self.assertEqual(len((self.folder / "history.jsonl").read_text().splitlines()), 1)

    def test_nothing_is_cut_when_the_store_fails(self):
        old = json.dumps(reading(time.time() - 20 * 86400, 10, time.time()).to_dict()) + "\n"
        (self.folder / "history.jsonl").write_text(old, encoding="utf-8")
        with mock.patch.object(store.Store, "add_readings", return_value=False):
            self.start()
        self.assertEqual((self.folder / "history.jsonl").read_text(), old)

    def test_unreadable_settings_are_kept_and_saving_is_whole(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        (self.folder / "config.json").write_text('{"mirror_url": "http', encoding="utf-8")
        config.save(config.load())
        self.assertIn("mirror_url", (self.folder / "config.unreadable.json").read_text())
        self.assertEqual(json.loads((self.folder / "config.json").read_text())["alerts"], True)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"config.json", "config.unreadable.json"})


class TickTests(Folder):
    def test_recalculates_at_once_when_asked_and_now_and_then_otherwise(self):
        subject = engine.Engine(config.load(), lambda s: None, object(), LogReader(self.folder / "none"))
        subject.saving, subject.checking = True, True
        with mock.patch.object(subject, "compute", wraps=subject.compute) as compute:
            for woken, ago, expected in ((True, 0, 1), (False, 3, 1), (True, 3, 2), (False, 11, 3)):
                subject.last_computed -= ago
                subject.tick(woken)
                self.assertEqual(compute.call_count, expected)
            subject.grown = True
            subject.last_computed -= 6
            subject.tick(False)
            self.assertEqual(compute.call_count, 4)


class TrendTests(Folder):
    def data(self, records, readings, packed=()):
        self.db.save(records, dict(enumerate(packed)), DAY + 99999)
        self.db.add_readings(readings)
        return self.db.rows()

    def test_a_day(self):
        resets = DAY + 3 * 86400
        records = [rec(DAY + 3600 * h + 60, cost=10, context=2000 * h, tests=h == 9) for h in (8, 9, 10)] \
            + [rec(DAY + 3600 * 9 + 90, "beta", cost=5, sub=True, tools=3)]
        climb = [reading(DAY + 3600 * 8 + 120 * i, 10 + i // 15, resets) for i in range(91)]
        data = self.data(records, climb, [Compaction(DAY + 40000, "s", "alpha", 300_000, True)])
        [(_, f)] = trends.by_day(data, date(2027, 1, 13), date(2027, 1, 13))
        self.assertEqual((f["used"], f["steps"], f["cost"], f["compactions"], f["size_before"]), (6, 4, 35, 1, 300_000))
        self.assertAlmostEqual(f["work_per_point"], 35 / 6, delta=0.02)
        self.assertEqual((f["tools_per_step"], f["test_share"], f["chat_size"]), (1.5, 0.25, 18_000))
        [(_, only)] = trends.by_day(data, date(2027, 1, 13), date(2027, 1, 13), project="beta")
        self.assertEqual((only["steps"], only["used"], only["chat_size"]), (1, None, None))

    def test_blank_rather_than_guessed(self):
        resets = DAY + 3 * 86400
        data = self.data([rec(DAY + 40000, cost=50)], [reading(DAY + 3600, 10, resets), reading(DAY + 50000, 30, resets)])
        days = trends.by_day(data, date(2027, 1, 12), date(2027, 1, 13))
        self.assertEqual((days[0][1]["steps"], days[0][1]["cost_per_step"], days[0][1]["used"]), (0, None, None))
        self.assertIsNone(days[1][1]["used"])                       # 13 hours without a reading in between
        few = self.data([], [reading(DAY + 90000, 30, resets), reading(DAY + 90120, 32, resets)])
        [(_, f)] = trends.by_day(few, date(2027, 1, 14), date(2027, 1, 14))
        self.assertEqual((f["used"], f["work_per_point"]), (2, None))

    def test_no_work_per_point_when_a_model_has_no_price(self):
        resets = DAY + 3 * 86400
        data = self.data([rec(DAY + 60, model="claude-opus-9")],
                         [reading(DAY + i * 600, 10 + i, resets) for i in range(6)])
        [(_, f)] = trends.by_day(data, date(2027, 1, 13), date(2027, 1, 13))
        self.assertEqual((f["used"], f["work_per_point"], f["unpriced"]), (5, None, ["claude-opus-9"]))

    def test_plan_weeks_follow_the_resets(self):
        first, week = DAY, 7 * 86400
        early = [reading(first - 1000, 50, first), reading(first + 1000, 1, first + week),
                 reading(first + 200_000, 40, first + week), reading(first + 260_000, 0, first + week)]   # reset early
        self.assertEqual(trends.plan_weeks(self.data([], early)["readings"]),
                         [(first - week, first), (first, first + 260_000), (first + 260_000, first + week)])


    def test_a_week_shows_the_official_percentage_or_nothing(self):
        first, week = DAY, 7 * 86400
        data = self.data([], [reading(first + 1000, 20, first + week), reading(first + week - 1000, 60, first + week),
                              reading(first + week + 1000, 5, first + 2 * week)])
        weeks = trends.by_week(data, now=first + week + 90_000)
        self.assertEqual([f["used"] for _, f in weeks], [60, None])
        self.assertEqual(weeks[1][1]["last_known"], (5, first + week + 1000))
        self.assertEqual([f["used"] for _, f in trends.by_week(data, now=first + week + 2000)], [60, 5])


def log(**more):
    return {"timestamp": "2027-01-13T08:00:00.000Z", "sessionId": "s", "cwd": "C:\\code\\alpha", **more}


class ReaderTests(Folder):
    def read(self, *entries):
        (self.folder / "a.jsonl").write_text(
            "".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries), encoding="utf-8")
        reader = LogReader(self.folder, history_days=100000)
        reader.scan()
        return reader

    def answer(self, block, out=5, mid="m"):
        return log(type="assistant", requestId="r", message={"id": mid, "model": MODEL, "content": [block],
                   "usage": {"input_tokens": 1, "output_tokens": out}})

    def tool(self, number, command):
        return {"type": "tool_use", "id": number, "name": "Bash", "input": {"command": command}}

    def test_tool_calls_add_up_over_the_lines_of_one_answer(self):
        reader = self.read(self.answer(self.tool("1", "python -m pytest -q")), self.answer(self.tool("2", "ls"), 9),
                           self.answer(self.tool("2", "ls"), 9), self.answer({"type": "text", "text": "pytest"}, 9, "n"))
        found = sorted((r.tools, r.tests) for r in reader.snapshot())
        self.assertEqual(found, [(0, False), (2, True)])

    def test_worktrees_belong_to_their_project(self):
        for path in ("C:\\code\\alpha", "C:\\code\\alpha\\.claude\\worktrees\\side-job", "/code/alpha/.claude/worktrees/x/sub", "/code/alpha/"):
            self.assertEqual(logs.project_of(path), "alpha")
        self.assertEqual(logs.project_of(None), "?")

    def test_compactions_come_from_their_own_line(self):
        entry = log(type="system", subtype="compact_boundary", uuid="u",
                    compactMetadata={"trigger": "auto", "preTokens": 350_000})
        [found] = self.read(entry, entry).compacted().values()
        self.assertEqual((found.before, found.auto, found.project), (350_000, True, "alpha"))

    def test_only_what_a_person_sent_starts_a_prompt(self):
        said = lambda text, **more: log(type="user", message={"content": text}, **more)
        yes = [said("hello", origin={"kind": "human"}), said("older log"), said("<b>pasted</b>", origin={"kind": "human"}),
               said([{"type": "text", "text": "<system-reminder>x</system-reminder>"}, {"type": "text", "text": "hi"}])]
        no = [said("done", origin={"kind": "task-notification"}), said("<command-name>/clear</command-name>"),
              said("[Request interrupted by user]"), said("<system-reminder>x</system-reminder>")]
        self.assertEqual([logs.typed(e) for e in yes + no], [True] * 4 + [False] * 4)


class LearnTests(unittest.TestCase):
    def test_a_doubled_plan_is_picked_up(self):
        records, readings, resets = [], [], DAY + 9e5
        for i in range(200):                    # $1 a point, then $2 a point for the last 50
            records.append(rec(DAY + i * 600 + 60, cost=2 if i >= 150 else 1))
            readings.append(official.Reading(DAY + i * 600 + 120, official.Limit("5-hour", i, resets, 18000), None))
        ratio = estimate.learn_ratio(readings, "five_hour", estimate.Costs(records))
        self.assertAlmostEqual(ratio, 0.5, places=3)


class SizeTests(unittest.TestCase):
    def test_measured_sizes_and_what_they_do_to_the_advice(self):
        now, records, packed = DAY, [], []
        for i in range(6):
            t = now - 50000 + i * 5000
            records += [rec(t, session=f"c{i}", context=80_000, read=40_000), rec(t + 60, session=f"c{i}", context=300_000),
                        rec(t + 180, session=f"c{i}", context=90_000)]
            packed.append(Compaction(t + 120, f"c{i}", "alpha", 300_000, True))
        sizes = advisor.measure_sizes(records, packed, now)
        self.assertEqual((sizes.compact_to, sizes.clear_to, sizes.fresh_cold), (90_000, 80_000, 0.5))
        self.assertEqual(advisor.measure_sizes(records[:3], packed[:1], now), advisor.Sizes())
        cfg = {"compact_at": 400_000, "watch_at": 150_000, "cache_ttl_seconds": 3600}
        ask = lambda size: advisor.assess([rec(now - 60, context=size)], {}, now, cfg, sizes=sizes)[0]
        self.assertEqual([o["name"] for o in advisor.options(ask(95_000))], ["Continue"])      # nothing to gain
        big = ask(300_000)
        self.assertEqual([o["name"] for o in advisor.options(big)], ["Continue", "/compact", "/clear"])
        go, compact, clear = advisor.options(big)               # what coming back cold costs after each choice
        self.assertAlmostEqual(go["cold"][1] - go["now"][1], big.cold_cost - big.warm_cost, 3)
        self.assertLess(compact["cold"][1], go["cold"][1])
        self.assertEqual(clear["cold"], clear["now"])
        self.assertAlmostEqual(advisor.fresh_cost(big), 80_000 * (0.5 * 0.2 + 0.5 * big.cold_cost / 0.3) / 1e6)


class PriceTests(unittest.TestCase):
    def test_new_models_are_listed_and_unknown_ones_have_no_price(self):
        self.assertEqual(pricing.rates("claude-opus-5-6"), ((4, 20, 0.20), True))
        self.assertEqual(pricing.rates("claude-sonnet-5-6"), ((2, 10, 0.10), True))
        self.assertEqual(pricing.rates("claude-haiku-9"), ((0, 0, 0), False))
        self.assertEqual(pricing.cost("claude-haiku-9", 1e6, 1e6, 0, 0, 0), 0)


class PriceCheckTests(Folder):
    HEAD = ("| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |\n"
            "| :---- | :---- | :---- | :---- | :---- | :---- |\n")

    @staticmethod
    def row(name, base, five, hour, read, out):
        return f"| Claude {name} | ${base} / MTok | ${five} / MTok | ${hour} / MTok | ${read} / MTok<sup>2</sup> | ${out} / MTok |\n"

    def page(self, opus=4, extra=""):
        return (self.HEAD + self.row("Opus 5.6", opus, 5, 8, "0.20", 20) + self.row("Sonnet 5.6", 2, "2.50", 4, "0.10", 10) +
                self.row("Haiku 5.5 (for prompts up to 100,000 tokens)", "0.10", "0.125", "0.20", "0.01", "0.50") +
                self.row("Haiku 5.5 (for prompts over 100,000 tokens)", "0.50", "0.625", 1, "0.05", "2.50") +
                self.row("Opus 4.1 ([retired](https://x))", 15, "18.75", 30, "1.50", 75) + extra)

    def test_only_a_real_difference_is_told_and_nothing_strange_gets_through(self):
        said = lambda text: pricecheck.differences(pricecheck.parse(text))
        self.assertEqual(said(self.page()), [])
        self.assertIn("price changed: Opus 5.6", said(self.page(opus=6))[0])
        self.assertIn("without a price here: Opus 6", said(self.page(extra=self.row("Opus 6 <img src=x onerror=y>", 1, 2, 3, 4, 5)))[0])
        self.assertNotIn("<", str(said(self.page(extra=self.row("Opus 6 <img src=x onerror=y>", 1, 2, 3, 4, 5)))))
        for bad in ("", "<html>", self.page().replace("Base input tokens", "Input"), self.page().replace("$4 /", "from $4 /"),
                    self.HEAD + self.row("Opus 5.6", 4, 5, 8, "0.20", 20)):
            with self.assertRaises(pricecheck.Unreadable):
                pricecheck.parse(bad)

    def test_asks_once_a_day_and_keeps_the_last_answer_when_the_page_fails(self):
        pages = [self.page(opus=6), "gone", self.page()]
        check = pricecheck.PriceCheck(get=lambda: pages.pop(0))
        run = lambda c, now: (c.busy.acquire(), c.check(now))
        with mock.patch.object(pricecheck.threading, "Thread") as thread:
            run(check, DAY)
            check.offer(DAY + 3600)
            self.assertFalse(thread.called)
            check.offer(DAY + 90_000)
            self.assertTrue(thread.called)
            check.busy.release()
        with self.assertLogs(level="WARNING"):
            run(check, DAY + 90_000)
        again = pricecheck.PriceCheck()                         # after a restart
        self.assertIn("Opus 5.6", again.lines(DAY + 90_000)[0])
        self.assertIn("last checked 8 days ago", again.lines(DAY + 8 * 86400)[-1])
        run(check, DAY + 200_000)
        self.assertEqual(check.lines(DAY + 200_000), [])


class RedirectTests(unittest.TestCase):
    def test_the_login_is_not_carried_along(self):
        import http.server
        import threading
        seen = []

        class Away(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Away)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with mock.patch.object(official, "URL", f"http://127.0.0.1:{server.server_port}/usage"):
            with self.assertRaises(official.FetchError):
                official.Client()._get("made-up")
        self.assertEqual(seen, ["/usage"])


if __name__ == "__main__":
    unittest.main()
