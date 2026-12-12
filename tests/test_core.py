import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from claude_usage import advisor, app, review, config, engine, estimate, icons, metrics, official, pricing
from claude_usage.logs import LogReader, Record

NOW = 1_800_000_000.0


def record(ts, cost):
    return Record(ts, "claude-sonnet-5-5", "s", "p", False, 1, 1, 0, 0, 0, 0, 0, False, cost)


def reading(at, pct, resets=NOW + 3600):
    limit = official.Limit("5-hour", pct, resets, official.FIVE_HOURS)
    return official.Reading(at, limit, None)


def line(out, mid="m1", ts="2027-01-15T08:00:00.000Z"):
    return json.dumps({"type": "assistant", "timestamp": ts, "requestId": "r1", "sessionId": "s",
                       "cwd": "C:\\code\\proj", "message": {"id": mid, "model": "claude-sonnet-5-5",
                       "usage": {"input_tokens": 10, "output_tokens": out}}}) + "\n"


class PricingTests(unittest.TestCase):
    def test_matches_cost_reported_by_claude_code(self):
        self.assertAlmostEqual(
            pricing.cost("claude-sonnet-5", 6, 415, 65032, 0, 33651), 0.1517724, places=7)
        self.assertAlmostEqual(
            pricing.cost("claude-haiku-4-5-20251001", 900, 10, 0, 0, 0), 0.00095, places=7)

    def test_model_matching(self):
        self.assertEqual(pricing.rates("claude-opus-5-5")[0], (4, 20, 0.20))
        self.assertEqual(pricing.rates("claude-opus-5")[0], (5, 25, 0.50))
        self.assertFalse(pricing.rates("claude-opus-5-9")[1])
        self.assertEqual(pricing.rates("claude-haiku-5-5", 200_000)[0], pricing.HAIKU_55_LONG)


class ParsingTests(unittest.TestCase):
    def test_api(self):
        result = official.parse_api({
            "five_hour": {"utilization": 56.0, "resets_at": "2026-11-29T21:30:00.1+00:00"},
            "seven_day": {"utilization": 33.0, "resets_at": None},
            "limits": [{"percent": 12, "scope": {"model": {"display_name": "Opus"}}, "resets_at": None}],
            "seven_day_breakdown": {"rows": [{"display_name": "Chats", "percent_of_limit": 3}]}})
        self.assertEqual((result.five_hour.pct, result.week.pct), (56, 33))
        self.assertEqual(result.scoped[0].label, "Weekly (Opus)")
        self.assertEqual(result.breakdown, [("Chats", 3)])
        again = official.Reading.from_dict(json.loads(json.dumps(result.to_dict())))
        self.assertEqual(again.five_hour, result.five_hour)

    def test_cli_text(self):
        text = ("Current session: 56% used · resets Nov 29, 2:29pm (America/Denver)\n"
                "Current week (all models): 33% used · resets Dec 5, 1:59pm (America/Denver)\n")
        result = official.parse_cli(text, time.mktime((2026, 11, 29, 12, 0, 0, 0, 0, -1)))
        self.assertEqual((result.five_hour.pct, result.week.pct), (56, 33))
        self.assertEqual(time.localtime(result.five_hour.resets_at)[1:5], (11, 29, 14, 29))
        self.assertEqual(time.localtime(result.week.resets_at)[1:3], (12, 5))

    def test_cli_signed_out(self):
        with self.assertRaises(official.FetchError):
            official.parse_cli("Please run /login")


class LogTests(unittest.TestCase):
    def test_incremental_dedup_and_partial_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "a.jsonl")
            path.write_text(line(5), encoding="utf-8")
            reader = LogReader(folder, history_days=100000)
            reader.scan()
            partial = line(9, "m2")
            with open(path, "a", encoding="utf-8", newline="") as handle:
                handle.write(line(50) + partial[:40])
            reader.scan()
            self.assertEqual([r.out for r in reader.snapshot()], [50])
            with open(path, "a", encoding="utf-8", newline="") as handle:
                handle.write(partial[40:])
            reader.scan()
            self.assertEqual(sorted(r.out for r in reader.snapshot()), [9, 50])
            self.assertEqual(reader.snapshot()[0].project, "proj")


class EstimateTests(unittest.TestCase):
    def test_estimate_adds_local_use_after_reading(self):
        records = [record(NOW - 600, 10.0), record(NOW - 10, 2.0)]
        history = [reading(NOW - 60, 20.0)]
        gauge = estimate.gauge(history, "five_hour", "5-hour", estimate.Costs(records), now=NOW)
        self.assertAlmostEqual(gauge.pct, 24.0)   # 2 points per dollar, $2 since
        self.assertTrue(gauge.estimated)

    def test_official_reading_replaces_estimate_even_when_lower(self):
        records = [record(NOW - 600, 10.0), record(NOW - 90, 5.0)]
        history = [reading(NOW - 120, 20.0), reading(NOW - 1, 21.0)]
        gauge = estimate.gauge(history, "five_hour", "5-hour", estimate.Costs(records), now=NOW)
        self.assertEqual((gauge.pct, gauge.estimated), (21.0, False))

    def test_learns_from_observed_steps(self):
        records = [record(NOW - 900, 3.0), record(NOW - 500, 4.0)]
        history = [reading(NOW - 1000, 10), reading(NOW - 800, 13), reading(NOW - 400, 17)]
        self.assertAlmostEqual(
            estimate.learn_ratio(history, "five_hour", estimate.Costs(records)), 1.0)

    def test_rollover_and_disabled(self):
        records = [record(NOW - 600, 10.0), record(NOW - 5, 1.0)]
        old = [reading(NOW - 300, 40.0, resets=NOW - 60)]
        gauge = estimate.gauge(old, "five_hour", "5-hour", estimate.Costs(records), now=NOW)
        self.assertTrue(gauge.estimated and gauge.official is None and gauge.pct < 10)
        off = estimate.gauge([reading(NOW - 60, 20.0)], "five_hour", "5-hour",
                             estimate.Costs(records), enabled=False, now=NOW)
        self.assertEqual((off.pct, off.estimated), (20.0, False))


class FakeClient:
    def __init__(self, *results):
        self.results = list(results)

    def fetch(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.original = config.DATA_DIR
        config.DATA_DIR = Path(self.folder.name)

    def tearDown(self):
        config.DATA_DIR = self.original
        self.folder.cleanup()

    def test_rate_limit_backs_off_then_recovers(self):
        good = reading(time.time(), 10, time.time() + 3600)
        client = FakeClient(official.RateLimited(0), official.RateLimited(1000), good)
        subject = engine.Engine(config.load(), lambda s: None, client,
                                LogReader(os.path.join(self.folder.name, "none")))
        subject.check()
        self.assertFalse(subject.due(time.time() + 60))
        subject.force = True
        self.assertFalse(subject.due(time.time() + 60))  # manual refresh respects it too
        subject.check()
        self.assertGreater(subject.blocked_until - time.time(), 900)
        subject.check()
        self.assertEqual((subject.failures, subject.error), (0, ""))
        self.assertEqual(subject.compute().five.pct, 10)
        reloaded = engine.Engine(config.load(), lambda s: None, client, subject.reader)
        self.assertEqual(len(reloaded.history), 1)


    def test_idle_polling_matches_active_but_eases_off_after_rate_limit(self):
        subject = engine.Engine(config.load(), lambda s: None, FakeClient(),
                                LogReader(os.path.join(self.folder.name, "none")))
        now = time.time()
        self.assertEqual(subject.interval(now), 120)          # idle, no log activity
        subject.last_rate_limit = now - 60
        self.assertEqual(subject.interval(now), 180)
        subject.last_rate_limit = now - 2000
        self.assertEqual(subject.interval(now), 120)


def chat(context, idle, now=NOW, session="s1", model="claude-opus-5-5", n=6, write="h"):
    """n messages ending `idle` seconds ago, growing up to `context` tokens."""
    items = []
    for i in range(n):
        size = context - (n - 1 - i) * 5000
        items.append(Record(now - idle - (n - 1 - i) * 60, model, session, "proj", False, 10, 50, 0,
                            size - 1000, 0 if write == "h" else 1000, 1000 if write == "h" else 0,
                            0, False, 0.1))
    return items


class AdvisorTests(unittest.TestCase):
    cfg = {"compact_at": 400_000, "watch_at": 150_000, "cache_ttl_seconds": 3600}

    def advise(self, records, now=NOW):
        return advisor.assess(sorted(records, key=lambda r: r.ts), {"s1": "My chat"}, now, self.cfg)

    def test_small_warm_chat_is_fine(self):
        [a] = self.advise(chat(60_000, 120))
        self.assertEqual((a.kind, a.level), ("ok", advisor.OK))
        self.assertAlmostEqual(a.warm_cost, 60_010 * 0.20 / 1e6 * 1, places=3)
        self.assertGreater(a.cache_left, 3000)

    def test_dollars_translate_to_limit_percentages(self):
        records = sorted(chat(300_000, 2 * 3600 - 600), key=lambda r: r.ts)
        [a] = advisor.assess(records, {}, NOW, self.cfg, ratio5=2.5, ratio_week=0.35)
        self.assertAlmostEqual(a.points5(a.cold_cost), a.cold_cost * 2.5)
        self.assertIn("of your 5-hour limit", a.detail)
        [plain] = advisor.assess(records, {}, NOW, self.cfg)
        self.assertNotIn("5-hour limit", plain.detail)
        self.assertEqual((advisor.points_text(0.02), advisor.points_text(2.14), advisor.points_text(31.2)),
                         ("under 0.1%", "2.1%", "31%"))

    def test_large_chat_over_the_line(self):
        [a] = self.advise(chat(450_000, 60))
        self.assertEqual((a.kind, a.level), ("cap", advisor.ACT))
        self.assertIn("/compact", a.detail)
        self.assertIn("/clear", a.detail)

    def test_getting_large_estimates_messages_left(self):
        [a] = self.advise(chat(250_000, 60))
        self.assertEqual(a.kind, "large")
        self.assertIn("more reach", a.detail)

    def test_cold_cache_warns_with_both_prices(self):
        [a] = self.advise(chat(300_000, 2 * 3600 - 600))   # 110 minutes since the last message
        self.assertEqual(a.kind, "cold")
        self.assertAlmostEqual(a.cold_cost / a.warm_cost, 40.0, places=0)   # $8 vs $0.20 per million

    def test_expiring_cache(self):
        [a] = self.advise(chat(300_000, 3600 - 300))
        self.assertEqual(a.kind, "expiring")
        self.assertLess(a.cache_left, 600)

    def test_old_chats_are_not_nagged_and_short_cache_is_detected(self):
        [old] = self.advise(chat(450_000, 8 * 3600))
        self.assertEqual((old.kind, old.level), ("idle", advisor.OK))
        [short] = self.advise(chat(200_000, 400, write="5"))
        self.assertEqual(short.ttl, 300)
        self.assertEqual(short.kind, "cold")

    def test_subagents_ignored_and_reset_found(self):
        records = chat(300_000, 600)
        side = chat(900_000, 30, session="s1")
        for r in side:
            r.subagent = True
        self.assertEqual(self.advise(records + side)[0].context, records[-1].context)
        shrink = chat(300_000, 600)
        shrink.append(Record(NOW - 100, "claude-opus-5-5", "s1", "p", False, 10, 5, 0, 70_000, 0, 5000, 0, False, .1))
        [a] = self.advise(shrink)
        self.assertEqual(a.last_reset, NOW - 100)

    def test_alerts_once(self):
        alerts = app.ContextAlerts()
        [big] = self.advise(chat(450_000, 60))
        self.assertEqual(len(alerts.check([big])), 1)
        self.assertEqual(alerts.check([big]), [])
        [fine] = self.advise(chat(80_000, 60))
        alerts.check([fine])
        self.assertEqual(len(alerts.check([big])), 1)           # fires again after a compaction
        [old] = self.advise(chat(450_000, 8 * 3600), now=NOW)
        self.assertEqual(alerts.check([old]), [])
        self.assertIn("COMPACT", advisor.summary([big]))


def message(ts, context, read, session="s1", model="claude-opus-5-5"):
    uncached = context - read
    return Record(ts, model, session, "proj", False, 0, 50, 0, read, 0, uncached, 0, False, 0.1)


class ReviewTests(unittest.TestCase):
    cfg = {"compact_at": 400_000, "watch_at": 150_000, "cache_ttl_seconds": 3600}

    def run_review(self, records):
        return review.analyze(sorted(records, key=lambda r: r.ts), {"s1": "My chat"}, NOW, self.cfg)

    def test_cold_resume_costs_the_rewrite_minus_a_warm_read(self):
        records = [message(NOW - 9000, 200_000, 190_000), message(NOW - 8900, 200_000, 199_000),
                   message(NOW - 100, 205_000, 0)]          # back after about 2.5 hours, nothing cached
        r = self.run_review(records)
        [e] = [x for x in r.events if x.kind == "cold"]
        self.assertAlmostEqual(e.extra, 205_000 * (8 - 0.2) / 1e6, places=2)   # $8 vs $0.20 per million
        self.assertEqual((r.cold_count, r.miss_count), (1, 0))
        self.assertIn("/clear", e.tip)

    def test_just_missed_is_called_out(self):
        records = [message(NOW - 4000, 300_000, 299_000), message(NOW - 100, 300_000, 0)]   # 65 min gap
        [e] = self.run_review(records).events
        self.assertTrue(e.headline.startswith("Just missed"))

    def test_miss_inside_the_hour_is_unexpected(self):
        records = [message(NOW - 1000, 200_000, 199_000), message(NOW - 100, 200_000, 0)]
        r = self.run_review(records)
        self.assertEqual((r.cold_count, r.miss_count), (0, 1))

    def test_compaction_and_small_chats_are_not_penalised(self):
        records = [message(NOW - 9000, 300_000, 299_000), message(NOW - 100, 80_000, 0),
                   message(NOW - 8000, 30_000, 0, session="s2"), message(NOW - 50, 30_000, 0, session="s2")]
        r = self.run_review(records)
        self.assertEqual(r.events, [])

    def test_large_messages_are_aggregated_and_warm_share_counts(self):
        records = [message(NOW - 300 + i * 60, 450_000, 449_000) for i in range(4)]
        r = self.run_review(records)
        [e] = r.events
        self.assertEqual((e.kind, r.big_messages), ("big", 4))
        self.assertAlmostEqual(r.big_extra, 4 * 50_000 * 0.2 / 1e6, places=4)
        self.assertEqual(r.warm_share, 1.0)


class UiTests(unittest.TestCase):
    def test_alerts_fire_once_and_ignore_estimates(self):
        alerts = app.Alerts([75, 90])
        gauge = lambda pct, est=False: estimate.Gauge("5-hour", pct, pct, est)
        self.assertIsNone(alerts.check(gauge(50)))
        self.assertIsNone(alerts.check(gauge(80, True)))
        self.assertIn("80%", alerts.check(gauge(80)))
        self.assertIsNone(alerts.check(gauge(81)))
        self.assertIn("92%", alerts.check(gauge(92)))
        self.assertIn("reset", alerts.check(gauge(0)))

    def test_icons_and_projection(self):
        for value in (None, 0, 7, 56, 100):
            self.assertEqual(icons.render(value, True, True, False, 20).size, (20, 20))
        gauge = estimate.Gauge("5-hour", 50, 50, False, NOW + 7200)
        at_reset, full_at = metrics.projection(gauge, 50, NOW)
        self.assertEqual((at_reset, full_at), (150, NOW + 3600))



class PromptTests(unittest.TestCase):
    def test_exact_prompt_boundaries_beat_the_gap_guess(self):
        from types import SimpleNamespace
        # Four prompts, each with 3 requests only 10 s apart, and prompts 20 s apart: a gap rule would merge them.
        items, starts, t = [], [], 1000.0
        for _ in range(4):
            starts.append(t)
            for _ in range(3):
                t += 10
                items.append(SimpleNamespace(ts=t, cost=1.0))
            t += 20
        cost, requests, heavy = advisor.prompts(items, starts)
        self.assertEqual((cost, requests), (3.0, 3))
        self.assertEqual(heavy, 3.0)


class BrokenInstallTests(unittest.TestCase):
    def test_placeholder_claude_exe_is_detected_without_running_it(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            bin_dir = os.path.join(folder, "node_modules", "@anthropic-ai", "claude-code", "bin")
            os.makedirs(bin_dir)
            with open(os.path.join(bin_dir, "claude.exe"), "wb") as f:
                f.write(b'echo "Error: not installed"')
            self.assertIn("placeholder", official.broken_install(os.path.join(folder, "claude.CMD")))
            with open(os.path.join(bin_dir, "claude.exe"), "wb") as f:
                f.write(b"MZ\x90\x00")
            self.assertEqual(official.broken_install(os.path.join(folder, "claude.CMD")), "")

class TitleTests(unittest.TestCase):
    def test_your_name_beats_the_automatic_one(self):
        reader = LogReader(".")
        reader._take(b'{"type":"ai-title","aiTitle":"Auto","sessionId":"a"}\n', 0)
        self.assertEqual(reader.titles["a"], "Auto")
        reader._take(b'{"type":"custom-title","customTitle":"Mine","sessionId":"a"}\n', 0)
        reader._take(b'{"type":"ai-title","aiTitle":"Auto again","sessionId":"a"}\n', 0)
        self.assertEqual(reader.titles["a"], "Mine")


if __name__ == "__main__":
    unittest.main()


class MirrorTests(unittest.TestCase):
    def test_snapshot_has_expected_parts_and_no_credentials(self):
        from claude_usage import config, engine, mirror
        state = engine.State()
        state.five.pct, state.five.resets_at, state.five.length = 42.4, time.time() + 3600, 18000
        data = mirror.snapshot(state, [], {}, config.DEFAULTS)
        self.assertEqual(data["five"]["pct"], 42.4)
        self.assertIsNone(data["week"])
        self.assertEqual(data["chats"], [])
        self.assertIn("rows", data["review"])
        self.assertNotIn("token", json.dumps(data).lower())

    def test_off_without_secret(self):
        from claude_usage import engine, mirror
        m = mirror.Mirror({"mirror_url": "http://x", "mirror_secret": ""})
        self.assertFalse(m.enabled)
        m.offer(engine.State())   # must do nothing, not raise
