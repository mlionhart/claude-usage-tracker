"""The phone page push: sent only when Tailscale vouches for the address. Tailscale is a stand-in here."""
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from claude_usage import engine, mirror, tailnet

NAME = "server.tail0000.ts.net"
AT = "100.64.0.7"


def status(state="Running", name=NAME, ips=(AT,)):
    return json.dumps({"BackendState": state, "Peer": {"k": {"DNSName": name + ".", "TailscaleIPs": list(ips)}}})


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.says, self.asked = Path(folder.name) / "status.json", Path(folder.name) / "asked"
        fake = Path(folder.name) / "tailscale.py"
        fake.write_text("import pathlib\nhere = pathlib.Path(__file__).parent\n"
                        "open(here / 'asked', 'a').write('x')\nprint((here / 'status.json').read_text())\n")
        self.patch(tailnet, "TAILSCALE", [sys.executable, str(fake)])
        self.says.write_text(status())

    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def times_asked(self):
        return len(self.asked.read_text()) if self.asked.exists() else 0


class RefusalTests(Base):
    def test_answers(self):
        url = f"http://{AT}:8041"
        for answer, name, ok in [
                (status(), NAME, True), (status(), NAME.upper() + ".", True), (status(), "", True),
                (status("Stopped"), NAME, False), (status("Stopped"), "", False), (status("NeedsLogin"), NAME, False),
                (status(name="other.tail0000.ts.net"), NAME, False), (status(ips=("100.64.0.9",)), NAME, False),
                (status(ips=("100.64.0.9",)), "", False), (status(ips=()), "", False),
                ('{"BackendState": "Running"}', "", False), ("[]", "", False), ("not json", NAME, False), ("", "", False)]:
            with self.subTest(answer=answer, name=name):
                self.says.write_text(answer)
                self.assertEqual(tailnet.refusal(url, name) == "", ok)

    def test_no_tailscale_installed(self):
        self.patch(tailnet, "TAILSCALE", [str(self.says.parent / "missing.exe")])
        self.assertTrue(tailnet.refusal(f"http://{AT}:8041"))
        self.assertEqual(tailnet.refusal("https://example.com"), "")

    def test_a_name_must_resolve_to_that_machine(self):
        for found, ok in ((AT, True), ("192.0.2.5", False)):
            with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", (found, 0))]):
                self.assertEqual(tailnet.refusal("http://server:8041", NAME) == "", ok)
                self.assertEqual(tailnet.refusal(f"http://{NAME}:8041") == "", ok)
        with mock.patch("socket.getaddrinfo", side_effect=OSError):
            self.assertTrue(tailnet.refusal("http://server:8041", NAME))

    def test_other_addresses_do_not_ask_tailscale(self):
        for url in ("https://example.com", "http://192.168.1.5:8041", "http://127.0.0.1:8041", "http://localhost"):
            self.assertEqual(tailnet.refusal(url), "")
        self.assertEqual(self.times_asked(), 0)

    def test_not_a_web_address(self):
        for url in ("ftp://example.com", "example.com", "http://", "http://[::1"):
            self.assertTrue(tailnet.refusal(url), url)

    def test_never_opens_a_window(self):
        with mock.patch("subprocess.run", side_effect=OSError) as run:
            tailnet.refusal(f"http://{AT}")
        self.assertEqual(run.call_args.kwargs["creationflags"], 0x08000000 if sys.platform == "win32" else 0)


class PushTests(Base):
    def setUp(self):
        super().setUp()
        self.got, self.reply = [], (200, {})
        test = self

        class Page(http.server.BaseHTTPRequestHandler):
            def answer(self):
                test.got.append((self.command, self.path, self.headers["X-Push-Secret"]))
                self.rfile.read(int(self.headers["Content-Length"] or 0))
                self.send_response(test.reply[0])
                for k, v in test.reply[1].items():
                    self.send_header(k, v)
                self.end_headers()
            do_GET = do_POST = answer

            def log_message(self, *args):
                pass
        # 127.0.0.2 stands for the server; loopback is let through unasked, so is_local is narrowed for these tests.
        with mock.patch("socket.getfqdn", return_value="server"):       # a slow name lookup nobody needs
            self.site = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Page)
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.patch(tailnet, "is_local", lambda url: False)
        self.patch(mirror, "snapshot", lambda *a, **k: {"five": None})
        self.url = f"http://127.0.0.2:{self.site.server_port}"

    def push(self, name=NAME, times=1):
        m = mirror.Mirror({"mirror_url": self.url, "mirror_secret": "made-up", "mirror_tailscale_name": name}, mock.MagicMock())
        for _ in range(times):
            m.busy.acquire()
            m._send(engine.State())
            self.assertFalse(m.busy.locked())
        return m

    def test_sent_when_tailscale_vouches_and_asked_once_per_push(self):
        self.says.write_text(status(ips=("127.0.0.2",)))
        self.push(times=2)
        self.assertEqual(self.got, [("POST", "/push", "made-up")] * 2)
        self.assertEqual(self.times_asked(), 2)

    def test_nothing_leaves_with_tailscale_off_and_it_is_logged_once(self):
        self.says.write_text(status("Stopped", ips=("127.0.0.2",)))
        with self.assertLogs(level="WARNING") as log:
            self.push(times=3)
        self.assertEqual(self.got, [])
        self.assertEqual(len(log.output), 1)
        self.assertIn("Tailscale is not running", log.output[0])

    def test_nothing_leaves_for_another_machine(self):
        self.says.write_text(status(name="other.tail0000.ts.net", ips=("127.0.0.2",)))
        with self.assertLogs(level="WARNING"):
            self.push()
        self.assertEqual(self.got, [])

    def test_without_tailscale_it_still_works_and_warns_about_plain_http(self):
        with self.assertLogs(level="WARNING") as log:
            self.push(name="", times=2)
        self.assertEqual(len(self.got), 2)
        self.assertEqual((len(log.output), self.times_asked()), (1, 0))
        self.assertIn("plain http", log.output[0])

    def test_a_redirect_does_not_get_the_secret(self):
        self.says.write_text(status(ips=("127.0.0.2",)))
        for code in (301, 302, 303, 307, 308):
            self.got.clear()
            self.reply = (code, {"Location": self.url + "/elsewhere"})
            with self.assertLogs(level="WARNING"):
                self.push()
            self.assertEqual([g[1] for g in self.got], ["/push"])

    def test_no_proxy_on_the_tailscale_road(self):
        self.says.write_text(status(ips=("127.0.0.2",)))
        with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:9", "no_proxy": ""}):
            self.push()
        self.assertEqual(len(self.got), 1)


if __name__ == "__main__":
    unittest.main()
