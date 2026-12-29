"""The window: a web page served to this PC only, opened in an Edge app window (or the default browser).

The page itself holds no data. Its data and the few things it can do (check now, add or remove a mark, export)
need a key that is made at each start and handed over in the address's # part, which is never sent anywhere.
"""

import base64
import ctypes
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, icons, metrics, mirror

PAGE = Path(__file__).with_name("page") / "index.html"
TITLE = "Claude usage"
MAX_BODY = 2000
FRESH = 4               # seconds an answer may be reused


def policy(page):
    """Only the page's own script runs, by its hash; it may only talk to this server."""
    scripts = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(s).digest()).decode() + "'"
                       for s in re.findall(rb"<script>(.*?)</script>", page, re.S))
    return (f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Window:
    def __init__(self, engine):
        self.engine = engine
        self.key = secrets.token_urlsafe(24)
        self.page = PAGE.read_bytes().replace(b"\r\n", b"\n")   # browsers hash scripts with plain newlines
        self.policy = policy(self.page)
        self.lock = threading.Lock()
        self.built = (0.0, None, b"")
        self.opened = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    # ----- what the page asks for ---------------------------------------
    def data(self):
        with self.lock:
            at, state, body = self.built
            now = time.time()
            if state is not self.engine.state or now - at >= FRESH:
                state = self.engine.state
                view = mirror.view(state, self.engine, now)
                view.update(updated=now, here=True, next_check=state.next_check)
                body = json.dumps(view).encode()
                self.built = (now, state, body)
            return body

    def act(self, path, sent):
        """Returns True when done, False for something unknown or unusable."""
        if path == "/check":
            self.engine.refresh_now()
        elif path == "/mark":
            text, when = str(sent.get("text") or "").strip(), str(sent.get("when") or "")
            try:
                ts = datetime.fromisoformat(when).timestamp()
            except (ValueError, OSError, OverflowError):
                return False
            if not text:
                return False
            self.engine.store.mark(ts, text)
            self.engine.build_page()
        elif path == "/unmark" and isinstance(sent.get("id"), int):
            self.engine.store.unmark(sent["id"])
            self.engine.build_page()
        else:
            return False
        self.built = (0.0, None, b"")
        return True

    def _handler(window):
        class Handler(BaseHTTPRequestHandler):
            timeout = 30

            def reply(self, code, body=b"", kind="application/json", **headers):
                self.send_response(code)
                for name, value in {"Content-Type": kind, "Content-Length": str(len(body)),
                                    "Cache-Control": "no-store", "Content-Security-Policy": window.policy,
                                    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                                    "Cross-Origin-Resource-Policy": "same-origin", **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def allowed(self, keyed=True):
                """This address by name (so no other site can point its own name here), and the key."""
                if self.headers.get("Host") != window.host:
                    self.reply(403, b'{"error":"wrong address"}')
                elif keyed and not hmac.compare_digest(self.headers.get("X-Key", "").encode(), window.key.encode()):
                    self.reply(403, b'{"error":"wrong key"}')
                else:
                    return True

            def do_GET(self):
                if self.path == "/":
                    if self.allowed(keyed=False):
                        self.reply(200, window.page, "text/html; charset=utf-8")
                elif self.path == "/icon.png":
                    if self.allowed(keyed=False):
                        self.reply(200, icons.window_icon(), "image/png")
                elif self.path == "/snapshot.json":
                    if self.allowed():
                        self.reply(200, window.data())
                elif self.path == "/export.csv":
                    if self.allowed():
                        self.reply(200, metrics.csv_text(window.engine.records).encode("utf-8-sig"),
                                   "text/csv; charset=utf-8")
                else:
                    self.reply(404, b'{"error":"not found"}')

            def do_POST(self):
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    size = -1
                # Read it before any refusal: closing on unread data drops the connection, and the answer with it.
                sent = self.rfile.read(min(size, 50 * MAX_BODY)) if size > 0 else b""
                if self.headers.get("Origin") != f"http://{window.host}":
                    return self.reply(403, b'{"error":"another site"}')
                if not self.allowed():
                    return
                if not 0 <= size <= MAX_BODY:
                    return self.reply(413, b'{"error":"too long"}')
                try:
                    sent = json.loads(sent or b"{}")
                    done = isinstance(sent, dict) and window.act(self.path, sent)
                except ValueError:
                    done = False
                self.reply(200 if done else 400, b'{"ok":true}' if done else b'{"error":"not understood"}')

            def log_message(self, *args):
                pass

        return Handler

    # ----- the window on screen -----------------------------------------
    def address(self):
        return f"http://{self.host}/#{self.key}"

    def show(self):
        """Bring the open window to the front, or open one."""
        if self.opened and bring_to_front(TITLE):
            return
        self.opened = True
        edge = find_edge()
        if not edge:
            webbrowser.open(self.address())
            return
        try:        # its own small profile: no extensions, no sign-in, nothing in your browsing history
            subprocess.Popen(
                [str(edge), f"--app={self.address()}", f"--user-data-dir={config.DATA_DIR / 'window'}",
                 "--window-size=1100,900", "--no-first-run", "--no-default-browser-check", "--disable-sync",
                 "--disable-extensions", "--disable-background-mode", "--disable-features=msEdgeSidebarV2"])
        except OSError:
            logging.exception("Edge did not start")
            webbrowser.open(self.address())


def find_edge():
    for name in ("ProgramFiles(x86)", "ProgramFiles"):
        path = Path(os.environ.get(name, "C:/")) / "Microsoft/Edge/Application/msedge.exe"
        if path.exists():
            return path
    return None


def bring_to_front(title):
    """True when a window with exactly this title was found and raised."""
    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = ctypes.c_void_p
    handle = user32.FindWindowW("Chrome_WidgetWin_1", title)
    if not handle:
        return False
    handle = ctypes.c_void_p(handle)
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, 9)
    user32.SetForegroundWindow(handle)
    return True
