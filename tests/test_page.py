"""The window's small server, and the data behind the page. All data is made up."""
import base64
import http.client
import io
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image

from claude_usage import advisor, config, engine, logs, mirror, official, pagedata, store, window

DAY = datetime(2027, 1, 13).timestamp()
MODEL = "claude-opus-5-6"


def rec(ts, session="chat-one", project="alpha", cost=1.0, context=300_000):
    return logs.Record(ts, MODEL, session, project, False, context, 100, 0, 0, 0, 0, 0, False, cost)


def reading(ts, week, resets, five=10):
    return official.Reading(ts, official.Limit("5-hour", five, ts + 9000, 18000),
                            official.Limit("Weekly", week, resets, 604800))


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patch = mock.patch.object(config, "DATA_DIR", self.folder)
        patch.start()
        self.addCleanup(patch.stop)
        self.engine = engine.Engine(dict(config.DEFAULTS), lambda s: None, object(), logs.LogReader(self.folder / "none"))
        self.engine.records = [rec(DAY + 3600), rec(DAY + 7200, "chat-two", "beta")]
        self.engine.reader.titles = {"chat-one": "A private title"}


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        self.window = window.Window(self.engine)
        self.addCleanup(self.window.stop)
        self.engine.refresh_now = mock.Mock()

    def ask(self, method, path, body=None, key=True, **headers):
        link = http.client.HTTPConnection(self.window.host, timeout=5)
        self.addCleanup(link.close)
        sent = {"X-Key": self.window.key} if key is True else {"X-Key": key} if key else {}
        sent.update({k.replace("_", "-"): v for k, v in headers.items()})
        link.request(method, path, body, sent)
        answer = link.getresponse()
        return answer.status, answer.read(), answer.headers

    def post(self, path, sent, **more):
        more.setdefault("Origin", f"http://{self.window.host}")
        return self.ask("POST", path, json.dumps(sent), **more)[0]

    def test_listens_on_this_pc_only(self):
        self.assertEqual(self.window.server.server_address[0], "127.0.0.1")

    def test_the_page_holds_no_data_and_no_key(self):
        code, body, headers = self.ask("GET", "/", key=None)
        self.assertEqual(code, 200)
        self.assertNotIn(self.window.key.encode(), body)
        self.assertIn("script-src 'sha256-", headers["Content-Security-Policy"])
        self.assertIn("img-src data:;", headers["Content-Security-Policy"])
        icons = re.findall(rb'rel="(icon|apple-touch-icon)" sizes="(\d+)x\d+" type="image/png" href="data:image/png;base64,([^"]+)"', body)
        sizes = [Image.open(io.BytesIO(base64.b64decode(data))) for _, _, data in icons]
        self.assertEqual([i.size[0] for i in sizes], [16, 32, 180])
        self.assertEqual(sizes[2].mode, "RGB")       # no clear corners: the iPhone would turn them black
        self.assertNotRegex(body.decode(), r"https?://(?!127)")     # nothing is loaded from elsewhere

    def test_data_needs_the_key_and_the_right_address(self):
        for path in ("/snapshot.json", "/export.csv"):
            for more in ({"key": None}, {"key": "wrong"}, {"Host": "evil.example"}):
                self.assertEqual(self.ask("GET", path, **more)[0], 403, (path, more))
        code, body, _ = self.ask("GET", "/snapshot.json")
        self.assertEqual((code, json.loads(body)["here"]), (200, True))
        self.assertIn(b"alpha", self.ask("GET", "/export.csv")[1])
        self.assertEqual(self.ask("GET", "/../config.json")[0], 404)

    def test_marks_come_and_go(self):
        self.assertEqual(self.post("/mark", {"when": "2027-01-13", "text": "New plan"}), 200)
        [[number, ts, text]] = json.loads(self.ask("GET", "/snapshot.json")[1])["trends"]["marks"]
        self.assertEqual((ts, text), (DAY, "New plan"))
        self.assertEqual(self.post("/unmark", {"id": number}), 200)
        self.assertEqual(self.engine.trends["marks"], [])

    def test_other_sites_and_odd_requests_change_nothing(self):
        good = {"when": "2027-01-13", "text": "x"}
        self.assertEqual(self.post("/mark", good, Origin="https://evil.example"), 403)
        self.assertEqual(self.post("/mark", good, Origin="null"), 403)
        self.assertEqual(self.post("/mark", good, key="wrong"), 403)
        for path, sent in (("/mark", {"when": "soon", "text": "x"}), ("/mark", {"when": "2027-01-13", "text": " "}),
                           ("/mark", []), ("/unmark", {"id": "1"}), ("/other", {})):
            self.assertEqual(self.post(path, sent), 400, (path, sent))
        self.assertEqual(self.post("/mark", {"when": "2027-01-13", "text": "x" * 3000}), 413)
        self.assertEqual(self.engine.store.rows()["marks"], [])

    def test_check_now(self):
        self.assertEqual(self.post("/check", {}), 200)
        self.engine.refresh_now.assert_called_once()


class DataTests(Base):
    def test_the_table_of_chats_stays_on_this_pc(self):
        state = self.engine.compute(DAY + 8000)
        here, sent = (mirror.view(state, self.engine, DAY + 8000, private=p) for p in (True, False))
        self.assertEqual([t["name"] for t in here["tables"]], ["Periods", "Models", "Projects", "Chats"])
        self.assertEqual([t["name"] for t in sent["tables"]], ["Periods", "Models", "Projects"])
        json.dumps(sent)

    def test_week_by_day(self):
        start = DAY + 14 * 3600
        resets = start + 7 * 86400
        rows = [reading(start - 600, 90, start), reading(start + 600, 1, resets), reading(start + 7200, 5, resets),
                reading(start + 30 * 3600, 20, resets), reading(start + 31 * 3600, 22, resets)]
        db = store.Store(self.folder / "other.db")
        db.add_readings(rows)
        days = pagedata.week_days(db.rows()["readings"], start, start + 32 * 3600)
        self.assertEqual([d for d, _ in days][::7], ["2027-01-13", "2027-01-20"])
        self.assertEqual([v for _, v in days][:3], [5, 2, None])        # the gap overnight is left out, not guessed

    def test_trends_line_up(self):
        db = store.Store(self.folder / "other.db")
        db.save([rec(DAY + 60), rec(DAY + 86460, project="beta", cost=4)], {}, DAY + 90000)
        found = pagedata.build_trends(db, DAY + 90000)
        self.assertEqual(found["days"], ["2027-01-13", "2027-01-14"])
        cost = found["figures"].index("cost")
        self.assertEqual({s["name"]: [d[cost] for d in s["days"]] for s in found["series"]},
                         {"Everything": [1, 4], "beta": [0, 4], "alpha": [1, 0], MODEL: [1, 4]})
        self.assertEqual(pagedata.build_trends(store.Store(self.folder / "new.db"), DAY)["weeks"], [])

    def test_small_savings_are_not_suggested(self):
        cfg, now = config.DEFAULTS, DAY
        sizes = advisor.Sizes(compact_to=100_000, clear_to=80_000)
        best = lambda size: next(o["name"] for o in advisor.options(advisor.assess(
            [rec(now - 60, context=size)], {}, now, cfg, sizes=sizes)[0]) if o["best"])
        self.assertEqual((best(122_000), best(800_000)), ("Continue", "/compact"))


if __name__ == "__main__":
    unittest.main()
