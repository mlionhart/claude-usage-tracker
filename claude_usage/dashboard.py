"""The detail window opened by clicking a tray icon."""

import time
import tkinter as tk
from tkinter import filedialog, ttk

from . import advisor, config, fmt, icons, metrics, pricing, review

BG, PANEL, FG, MUTED, TRACK = "#17181b", "#202226", "#e8e8ea", "#9a9ca3", "#34363c"
BLUE, VIOLET = "#5aa2ff", "#b58cff"
BASE_WIDTH = 850               # window width (before zoom) where text is at its normal size
ZOOM_MIN, ZOOM_MAX, ZOOM_DEFAULT = 0.7, 2.5, 1.15
RANGES = {"Last 24 hours": 86400, "Last 3 days": 3 * 86400, "Last 7 days": 7 * 86400,
          "Last 30 days": 30 * 86400}
MAX_CHATS = 150


def hexcolor(rgb):
    return "#%02x%02x%02x" % rgb


class Dashboard:
    def __init__(self, root, engine, scale=1.0):
        self.root = root
        self.engine = engine
        self.dpi = scale
        self.user = min(ZOOM_MAX, max(ZOOM_MIN, float(engine.cfg.get("dashboard_zoom", ZOOM_DEFAULT))))
        self.auto = 1.0            # grows when the window is stretched
        self.zoom = self.user      # text and spacing scale: auto * user
        self.resize_job = self.save_job = None
        self.captions, self.columns = [], []
        self.window = None
        self.rows = {}
        self.signature = None

    # ----- sizing -------------------------------------------------------
    def s(self, value):
        """Pixels: scales with display DPI and the current text zoom."""
        return int(value * self.dpi * self.zoom)

    def font(self, size, bold=False):
        points = max(7, round(size * self.zoom))
        return ("Segoe UI", points, "bold") if bold else ("Segoe UI", points)

    def _on_resize(self, event):
        if event.widget is self.window:
            if self.resize_job:
                self.window.after_cancel(self.resize_job)
            self.resize_job = self.window.after(150, self._apply_zoom)

    def _apply_zoom(self, force=False):
        self.resize_job = None
        width = self.window.winfo_width()
        auto = min(1.7, max(1.0, (width / (BASE_WIDTH * self.dpi * self.user)) ** 0.75))
        zoom = auto * self.user
        if not force and abs(zoom - self.zoom) < 0.03 * self.zoom:
            return
        self.auto, self.zoom = auto, zoom
        self._restyle()
        self._redraw()

    def _zoom_by(self, factor=None):
        """Ctrl+wheel and Ctrl +/- change the text size; no factor resets it."""
        self.user = ZOOM_DEFAULT if factor is None else min(ZOOM_MAX, max(ZOOM_MIN, self.user * factor))
        self.engine.cfg["dashboard_zoom"] = round(self.user, 2)
        if self.save_job:
            self.window.after_cancel(self.save_job)
        self.save_job = self.window.after(800, lambda: config.save(self.engine.cfg))
        self._apply_zoom(force=True)
        return "break"

    def _chats_changed(self):
        self.engine.cfg["chats_range"] = self.range.get()
        self.engine.cfg["chats_group"] = bool(self.group.get())
        if self.save_job:
            self.window.after_cancel(self.save_job)
        self.save_job = self.window.after(800, lambda: config.save(self.engine.cfg))
        self._redraw()

    def _review_changed(self):
        self.engine.cfg["review_range"] = self.review_range.get()
        if self.save_job:
            self.window.after_cancel(self.save_job)
        self.save_job = self.window.after(800, lambda: config.save(self.engine.cfg))
        self._redraw()

    def _scroller(self, canvas):
        def scroll(event):
            canvas.yview_scroll(-event.delta // 120, "units")
        return scroll

    def _restyle(self):
        s, style = self.s, self.style
        style.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor=TRACK,
                        lightcolor=BG, darkcolor=BG, font=self.font(9))
        style.configure("TNotebook", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(s(14), s(6)), background=PANEL, foreground=MUTED,
                        font=self.font(9))
        style.map("TNotebook.Tab", background=[("selected", BG)], foreground=[("selected", FG)])
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=s(24),
                        borderwidth=0, font=self.font(9))
        style.configure("Treeview.Heading", background=TRACK, foreground=FG, relief="flat",
                        font=self.font(9))
        style.map("Treeview.Heading", background=[("active", TRACK)])
        for bar_style in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(bar_style, background=TRACK, troughcolor=BG, arrowcolor=MUTED)
            style.map(bar_style, background=[("active", "#45484f"), ("disabled", BG)])
        style.configure("TButton", background=TRACK, padding=(s(10), s(4)), font=self.font(9))
        style.map("TButton", background=[("active", "#45484f")])
        style.configure("TCombobox", fieldbackground=PANEL, background=TRACK, foreground=FG,
                        arrowcolor=FG, selectbackground=PANEL, selectforeground=FG, font=self.font(9))
        style.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        style.configure("TEntry", fieldbackground=PANEL, foreground=FG, insertcolor=FG,
                        font=self.font(9))
        style.configure("TCheckbutton", background=BG, foreground=FG, font=self.font(9))
        style.map("TCheckbutton", background=[("active", BG)])
        self.root.option_add("*TCombobox*Listbox.background", PANEL)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.font", self.font(9))
        self.status.config(font=self.font(8))
        for label in self.captions:
            label.config(font=self.font(9))
        for tree, specs in self.columns:
            for name, width, minimum in specs:
                tree.column(name, width=s(width), minwidth=s(minimum))

    # ----- window -------------------------------------------------------
    def toggle(self):
        if self.window and self.window.state() == "normal":
            self.window.withdraw()
        else:
            self.show()

    def show(self):
        if not self.window:
            self._build()
        self.window.deiconify()
        self.window.lift()
        self.window.attributes("-topmost", True)
        self.window.after(200, lambda: self.window.attributes("-topmost", False))
        self.window.focus_force()
        self.signature = None
        self.refresh()

    def _build(self):
        s = self.s
        win = self.window = tk.Toplevel(self.root, bg=BG)
        win.title("Claude Usage")
        width, height = s(850), s(660)
        x = max(0, win.winfo_screenwidth() - width - s(24))
        y = max(0, win.winfo_screenheight() - height - s(96))
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.minsize(int(560 * self.dpi), int(420 * self.dpi))
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        win.bind("<Escape>", lambda _e: win.withdraw())
        win.bind("<Configure>", self._on_resize, add="+")
        win.bind_all("<Control-MouseWheel>", lambda e: self._zoom_by(1.1 if e.delta > 0 else 1 / 1.1))
        for key in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            win.bind(key, lambda _e: self._zoom_by(1.1))
        for key in ("<Control-minus>", "<Control-KP_Subtract>"):
            win.bind(key, lambda _e: self._zoom_by(1 / 1.1))
        win.bind("<Control-0>", lambda _e: self._zoom_by())

        self.style = ttk.Style(win)
        self.style.theme_use("clam")

        bar = tk.Frame(win, bg=BG)
        bar.pack(side="bottom", fill="x", padx=s(12), pady=s(8))
        ttk.Button(bar, text="Refresh now", command=self.engine.refresh_now).pack(side="right")
        ttk.Button(bar, text="Export CSV", command=self._export).pack(side="right", padx=s(8))
        self.status = tk.Label(bar, bg=BG, fg=MUTED, anchor="w", justify="left")
        self.status.pack(side="left", fill="x", expand=True)

        book = ttk.Notebook(win)
        book.pack(fill="both", expand=True, padx=s(8), pady=(s(8), 0))
        self.book = book

        limits = tk.Frame(book, bg=BG)
        book.add(limits, text="Limits")
        self.canvas = tk.Canvas(limits, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(limits, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<MouseWheel>", self._scroller(self.canvas))

        chats = tk.Frame(book, bg=BG)
        book.add(chats, text="Chats")
        controls = tk.Frame(chats, bg=BG)
        controls.pack(fill="x", padx=s(10), pady=(s(8), 0))
        self.open_chats, self._hits = set(), {}
        self.range = tk.StringVar(value=self.engine.cfg.get("chats_range", "Last 7 days"))
        if self.range.get() not in RANGES:
            self.range.set("Last 7 days")
        self.search = tk.StringVar()
        self.group = tk.BooleanVar(value=bool(self.engine.cfg.get("chats_group", False)))
        self.count = tk.Label(controls, bg=BG, fg=MUTED)
        picker = ttk.Combobox(controls, textvariable=self.range, values=list(RANGES), state="readonly",
                              width=14)
        picker.pack(side="left")
        ttk.Entry(controls, textvariable=self.search, width=22).pack(side="left", padx=s(8))
        tk.Label(controls, text="filter by title or project", bg=BG, fg=MUTED).pack(side="left")
        ttk.Checkbutton(controls, text="Group by project", variable=self.group).pack(side="right")
        self.count.pack(side="right", padx=s(14))
        self.captions.extend(w for w in controls.winfo_children() if isinstance(w, tk.Label))
        picker.bind("<<ComboboxSelected>>", lambda _e: self._chats_changed())
        self.search.trace_add("write", lambda *_: self._redraw())
        self.group.trace_add("write", lambda *_: self._chats_changed())
        self.chats = tk.Canvas(chats, bg=BG, highlightthickness=0)
        chat_scroll = ttk.Scrollbar(chats, command=self.chats.yview)
        self.chats.configure(yscrollcommand=chat_scroll.set)
        chat_scroll.pack(side="right", fill="y")
        self.chats.pack(fill="both", expand=True)
        self.chats.bind("<Configure>", lambda _e: self._redraw())
        self.chats.bind("<MouseWheel>", self._scroller(self.chats))
        self.chats.bind("<Button-1>", lambda e: self._toggle_chat(self.chats, e))
        self.canvas.bind("<Button-1>", lambda e: self._toggle_chat(self.canvas, e))

        looking = tk.Frame(book, bg=BG)
        book.add(looking, text="Review")
        controls2 = tk.Frame(looking, bg=BG)
        controls2.pack(fill="x", padx=s(10), pady=(s(8), 0))
        self.review_range = tk.StringVar(value=self.engine.cfg.get("review_range", "Last 7 days"))
        if self.review_range.get() not in RANGES:
            self.review_range.set("Last 7 days")
        picker2 = ttk.Combobox(controls2, textvariable=self.review_range, values=list(RANGES),
                               state="readonly", width=14)
        picker2.pack(side="left")
        note = tk.Label(controls2, text="what cost extra, and what would have been cheaper", bg=BG,
                        fg=MUTED)
        note.pack(side="left", padx=s(10))
        self.captions.append(note)
        picker2.bind("<<ComboboxSelected>>", lambda _e: self._review_changed())
        self.review_canvas = tk.Canvas(looking, bg=BG, highlightthickness=0)
        review_scroll = ttk.Scrollbar(looking, command=self.review_canvas.yview)
        self.review_canvas.configure(yscrollcommand=review_scroll.set)
        review_scroll.pack(side="right", fill="y")
        self.review_canvas.pack(fill="both", expand=True)
        self.review_canvas.bind("<Configure>", lambda _e: self._redraw())
        self.review_canvas.bind("<MouseWheel>", self._scroller(self.review_canvas))

        self.history = tk.Canvas(book, bg=BG, highlightthickness=0)
        book.add(self.history, text="History")
        self.history.bind("<Configure>", lambda _e: self._redraw())

        self.tables = {
            "periods": self._table(book, "Totals", ["Period", "Cost", "Tokens", "Input", "Output",
                                   "Cache read", "Cache write", "Requests", "Sessions"]),
            "models": self._table(book, "Models", ["Model", "Cost", "Share", "Tokens", "Output",
                                  "Thinking", "Cache hit", "Requests"]),
            "projects": self._table(book, "Projects", ["Project", "Cost", "Share", "Tokens",
                                    "Sessions", "Requests"]),
            "sessions": self._table(book, "Sessions", ["Session", "Project", "Cost", "Tokens",
                                    "Context", "Last active"]),
        }
        book.bind("<<NotebookTabChanged>>", lambda _e: self._redraw())
        hint = tk.Label(bar, text="Ctrl + scroll or Ctrl +/-: text size", bg=BG, fg=MUTED)
        hint.pack(side="right", padx=self.s(12))
        self.captions.append(hint)
        self._restyle()

    def _table(self, book, title, columns):
        frame = tk.Frame(book, bg=BG)
        book.add(frame, text=title)
        text = ("Cost is the API list-price equivalent, not a charge on your plan" if title == "Totals"
                else "Last 7 days, from this PC's Claude Code logs")
        caption = tk.Label(frame, text=text, bg=BG, fg=MUTED, anchor="w")
        caption.pack(fill="x", padx=self.s(8), pady=self.s(6))
        self.captions.append(caption)
        tree = ttk.Treeview(frame, columns=columns, show="headings")
        across = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        down = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(xscrollcommand=across.set, yscrollcommand=down.set)
        across.pack(side="bottom", fill="x")
        down.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        specs = []
        for index, name in enumerate(columns):
            tree.heading(name, text=name)
            width = 160 if index == 0 else 130 if name == "Project" else 80
            tree.column(name, anchor="w" if index == 0 or name == "Project" else "e",
                        stretch=index == 0 or name == "Project")
            specs.append((name, width, 56))
        self.columns.append((tree, specs))
        return tree

    def _export(self):
        path = filedialog.asksaveasfilename(parent=self.window, defaultextension=".csv",
                                            initialfile="claude-usage.csv",
                                            filetypes=[("CSV", "*.csv")])
        if path:
            try:
                metrics.export_csv(self.engine.records, path)
                self.status.config(text=f"Saved {path}")
            except OSError as error:
                self.status.config(text=f"Could not save: {error.strerror}")

    # ----- content ------------------------------------------------------
    def _redraw(self):
        self.signature = None
        self.refresh()

    def refresh(self):
        if not self.window or self.window.state() != "normal":
            return
        state = self.engine.state
        records = self.engine.records
        now = time.time()
        if state.reading:
            how = "usage service" if state.reading.source == "api" else "Claude Code /usage"
            text = f"Official reading {fmt.duration_precise(now - state.reading.fetched_at)} ago via {how}"
            text += f"  ·  next check in {fmt.duration_precise(state.next_check - now)}"
        else:
            text = "Reading local logs…" if state.loading else "Waiting for the first official reading"
        if state.error:
            text += f"\n{state.error}"
        self.status.config(text=text)

        # Redraw the heavier content only when something changed, or each 15 s.
        signature = (len(records), id(state.reading), state.five.pct, state.week.pct,
                     records[-1].out if records else 0, int(now // 15))
        if signature == self.signature:
            return
        self.signature = signature
        tab = self.book.tab(self.book.select(), "text")
        if tab == "Limits":
            self._draw_limits(state, records, now)
        elif tab == "Chats":
            self._draw_chats(state, now)
        elif tab == "Review":
            self._draw_review(state, now)
        elif tab == "History":
            self._draw_history(records, now)
        else:
            self._fill({"Totals": "periods", "Models": "models", "Projects": "projects",
                        "Sessions": "sessions"}[tab], records, now)

    def _text(self, canvas, x, y, text, color=FG, size=9, bold=False, anchor="nw"):
        return canvas.create_text(x, y, text=text, fill=color, font=self.font(size, bold), anchor=anchor)

    def _bar(self, canvas, x, y, width, height, value, color, marker=None):
        canvas.create_rectangle(x, y, x + width, y + height, fill=TRACK, width=0)
        if value:
            canvas.create_rectangle(x, y, x + width * min(100, value) / 100, y + height,
                                    fill=color, width=0)
        if marker is not None:
            at = x + width * min(1, marker)
            canvas.create_line(at, y - self.s(3), at, y + height + self.s(3), fill=FG, width=self.s(2))

    def _draw_limits(self, state, records, now):
        c, s = self.canvas, self.s
        c.delete("all")
        self._hits.pop(c, None)
        left, width = s(16), max(s(300), c.winfo_width() - s(32))
        y = s(12)
        tokens_minute, dollars_hour = metrics.burn(records, 30, now)

        gauges = [state.five, state.week]
        for gauge in gauges:
            self._text(c, left, y + s(8), f"{gauge.label} limit", size=12, bold=True)
            tone = hexcolor(icons.GRAY if state.stale else icons.color(gauge.pct))
            self._text(c, left + width, y, fmt.pct(gauge), tone, 24, True, "ne")
            y += s(48)
            pace, elapsed = metrics.window_pace(gauge, now)
            self._bar(c, left, y, width, s(12), gauge.pct, tone, elapsed)
            y += s(20)
            note = fmt.reset(gauge, now)
            if gauge.estimated and gauge.official is not None:
                note += f"  ·  last official {gauge.official:.0f}%"
            self._text(c, left, y, note, MUTED)
            y += s(20)
            if gauge is state.five and gauge.ratio is not None:
                rate = gauge.ratio * dollars_hour
                basis = "at the last 30 min rate"
            else:
                rate, basis = pace, "at this window's average rate"
            at_reset, full_at = metrics.projection(gauge, rate, now)
            if gauge.pct is not None and gauge.pct >= 100:
                outlook = "Limit reached"
            elif full_at:
                outlook = f"Burning {rate:.1f}%/h: 100% around {fmt.clock(full_at)}, before reset ({basis})"
            elif at_reset is not None:
                outlook = f"Burning {rate:.1f}%/h: about {at_reset:.0f}% at reset ({basis})"
            else:
                outlook = "Not enough data for a projection yet"
            self._text(c, left, y, outlook, hexcolor(icons.RED) if full_at else MUTED)
            y += s(20)
            if elapsed is not None and gauge.pct is not None:
                gap = gauge.pct - elapsed * 100
                word = "ahead of" if gap > 0 else "under"
                verdict = "on" if abs(gap) < 1 else f"{abs(gap):.0f} points {word}"
                self._text(c, left, y, f"White marker: {elapsed:.0%} of the window has passed. "
                                       f"You are {verdict} an even pace.", MUTED)
                y += s(20)
            y += s(14)

        window = state.five.resets_at - state.five.length if state.five.resets_at else None
        recent = advisor.assess(self.engine.records, self.engine.reader.titles, now, self.engine.cfg, window,
                                max_age=7 * 86400, ratio5=state.five.ratio, ratio_week=state.week.ratio,
                                starts=self.engine.reader.prompt_starts())[:3]
        size = advisor.per_50k(self.engine.records, now, state.five.ratio)
        if size:
            self._text(c, left, y, f"50K tokens ≈ {size[0]:.2f}% of your 5-hour limit, at your "
                                   f"7-day mix ({size[1]:.0%} cached). An estimate.", MUTED, 9)
            y += s(26)
        if recent:
            self._text(c, left, y, "Recent chats", bold=True)
            y += s(28)
            for a in recent:
                y = self._chat_item(c, a, left, width, y, now)
            y += s(10)

        reading = state.reading
        if reading:
            for limit in reading.scoped:
                self._text(c, left, y, limit.label, bold=True)
                self._text(c, left + width, y, f"{limit.pct:.0f}%", anchor="ne")
                self._bar(c, left, y + s(22), width, s(8), limit.pct, BLUE)
                y += s(44)
            if reading.breakdown:
                self._text(c, left, y, "Weekly limit used by surface (official)", bold=True)
                y += s(24)
                for name, share in reading.breakdown:
                    self._text(c, left, y, str(name))
                    self._bar(c, left + s(110), y + s(5), width - s(170), s(8), share, VIOLET)
                    self._text(c, left + width, y, f"{share:.0f}%", anchor="ne")
                    y += s(22)
                y += s(10)
            if reading.credits:
                self._text(c, left, y, f"Extra usage credits: {reading.credits}", MUTED)
                y += s(30)

        start = (state.five.resets_at - state.five.length) if state.five.resets_at else now - 5 * 3600
        block = metrics.totals([r for r in records if r.ts >= start])
        week = metrics.totals([r for r in records if r.ts >= now - 7 * 86400])
        context = "no activity"
        if records:
            main = next((r for r in reversed(records) if not r.subagent), records[-1])
            window = pricing.context_window(main.model)
            context = f"{fmt.count(main.context)} of {fmt.count(window)} ({main.context / window:.0%})"
        self._text(c, left, y, "This 5-hour window, on this PC", bold=True)
        y += s(26)
        pairs = [
            ("API-equivalent cost", fmt.money(block["cost"])),
            ("Burn rate (30 min)", f"{fmt.count(tokens_minute)} tok/min · {fmt.money(dollars_hour)}/h"),
            ("Requests / sessions", f"{block['requests']} / {block['sessions']}"),
            ("Input / output", f"{fmt.count(block['inp'])} / {fmt.count(block['out'])}"),
            ("Thinking tokens", fmt.count(block["thinking"])),
            ("Cache read / write", f"{fmt.count(block['cache_read'])} / {fmt.count(block['cache_write'])}"),
            ("Cache hit rate", f"{block['cache_hit']:.1%}"),
            ("Saved by caching", fmt.money(block["savings"])),
            ("Web searches", str(block["web_searches"])),
            ("Latest context size", context),
            ("7-day cost from subagents", f"{week['subagent_cost'] / week['cost']:.0%}" if week["cost"] else "0%"),
            ("7-day cost above 150K context",
             f"{week['big_context_cost'] / week['cost']:.0%}" if week["cost"] else "0%"),
        ]
        for name, value in pairs:
            self._text(c, left, y, name, MUTED)
            self._text(c, left + width, y, value, anchor="ne")
            y += s(21)
        c.configure(scrollregion=(0, 0, c.winfo_width(), y + s(10)))

    GUIDE = [
        ("Keep going", "Same task, context small, cache warm. Nothing to do."),
        ("/compact", "Same task, but the chat is large. Claude replaces the history with a summary, so "
                     "you continue with a small context. Details can be lost, so add instructions "
                     "such as /compact keep the decisions and the list of files. It reads the whole "
                     "chat once, which is cheap while the cache is warm."),
        ("/clear", "Wipes the context but stays in the same session. Free. Use when the next job "
                   "does not need the earlier conversation. CLAUDE.md and your settings still load."),
        ("New chat", "Also starts with empty context, so for cost it is the same as /clear. Choose it "
                     "when you want a separate entry in your history."),
        ("Cache", "While the cache is warm, each message costs a fraction of full price. It stays warm "
                  "for about an hour after your last message and goes cold after that."),
    ]

    def _chat_rows(self, state, now):
        """Advice for the chosen range, filtered by the search box."""
        window = state.five.resets_at - state.five.length if state.five.resets_at else None
        advice = advisor.assess(self.engine.records, self.engine.reader.titles, now, self.engine.cfg,
                                window, max_age=RANGES[self.range.get()],
                                ratio5=state.five.ratio, ratio_week=state.week.ratio,
                                starts=self.engine.reader.prompt_starts())
        term = self.search.get().strip().lower()
        if term:
            advice = [a for a in advice if term in a.title.lower() or term in a.project.lower()]
        total = len(advice)
        advice = advice[:MAX_CHATS]
        if self.group.get():
            order = {}
            for a in advice:                      # projects ordered by their most recent chat
                order.setdefault(a.project, len(order))
            advice.sort(key=lambda a: (order[a.project], -a.last_ts))
        return advice, total

    def _where(self, a):
        model = a.model.replace("claude-", "")
        return model if self.group.get() else f"{a.project} · {model}"

    def _chat_item(self, canvas, a, left, width, y, now):
        """One chat as a short card: next-message cost first, details on click. Returns the new y."""
        c, s, cfg = canvas, self.s, self.engine.cfg
        tones = {advisor.OK: hexcolor(icons.GREEN), advisor.WATCH: hexcolor(icons.AMBER),
                 advisor.ACT: hexcolor(icons.RED)}
        warm = a.cache_left > 0
        cost = advisor.next_prompt(a)
        tone = tones[advisor.cost_level(a)]
        key = (a.title, a.project, a.model)
        top = y
        c.create_rectangle(left, y, left + width, y + s(2), fill=TRACK, width=0)
        y += s(10)
        opened = key in self.open_chats
        self._text(c, left, y, ("▼ " if opened else "▶ ") + a.title[:50], size=11, bold=True)
        self._text(c, left + width, y + s(2), self._where(a), MUTED, 8, anchor="ne")
        y += s(28)
        points = a.points5(cost)
        big = f"≈ {advisor.points_text(points)}" if points is not None else f"${cost:.2f}"
        self._text(c, left, y, big, tone, 22, True)
        pill = "WARM" if warm else "COLD"
        self._text(c, left + width, y + s(8), pill, FG, 9, True, "ne")
        sub = (f"${cost:.2f} · " if points is not None else "") + (f"per prompt (about {a.prompt_requests} requests) of your 5-hour limit" if a.prompt_cost is not None else "per message of your 5-hour limit")
        self._text(c, left, y + s(40), sub, MUTED, 9)
        y += s(62)
        status = (f"Cache warm · {fmt.duration(a.cache_left)} left" if warm
                  else f"Cache cold · {fmt.duration(-a.cache_left)} ago")
        if warm and a.cold_cost >= advisor.MIN_COLD_COST:
            status += f" · going cold costs ≈ {advisor.money(a, a.cold_cost)}"
        self._text(c, left, y, status, tone, 10, True)
        y += s(22)
        idle = "" if a.idle <= advisor.RECENT else f" · idle {fmt.duration(a.idle)}"
        self._text(c, left, y, a.headline + idle, MUTED, 9)
        y += s(22)
        opts = advisor.options(a)
        best = next((o for o in opts if o["best"] and o["save"]), None)
        if best:
            self._text(c, left, y, f"★ {best['name']} saves ≈ {best['save']}", hexcolor(icons.GREEN), 12, True)
            y += s(26)
        if a.command:
            self._text(c, left, y, "→ " + a.command, BLUE, 9, True)
            y += s(22)
        if opened:
            self._bar(c, left, y, width, s(10), a.context / a.window * 100, tones[a.level])
            for mark, name in ((cfg["watch_at"], "getting large"), (cfg["compact_at"], "compact line")):
                at = left + width * mark / a.window
                c.create_line(at, y - s(3), at, y + s(13), fill=FG)
                self._text(c, at, y + s(14), f"{fmt.count(mark)} {name}", MUTED, 7, anchor="n")
            self._text(c, left, y + s(14), f"{fmt.count(a.context)} now", FG, 8)
            y += s(40)
            pairs = [("Context", f"{fmt.count(a.context)} of {fmt.count(a.window)}"),
                     ("Next message, cache warm", f"${a.warm_cost:.2f}"
                      + (f" · {advisor.points_text(a.points5(a.warm_cost))}" if a.ratio5 is not None else "")),
                     ("Next message, cache cold", f"${a.cold_cost:.2f}"
                      + (f" · {advisor.points_text(a.points5(a.cold_cost))}" if a.ratio5 is not None else ""))]
            if a.ratio_week is not None:
                pairs.append(("Weekly limit (warm / cold)", f"{advisor.points_text(a.pointsweek(a.warm_cost))} / "
                                                           f"{advisor.points_text(a.pointsweek(a.cold_cost))}"))
            if a.window_share is not None and a.cost_in_window:
                pairs.append(("Share of this 5-hour window", f"{a.window_share:.0%}"))
                pairs.append(("This window: cost / requests", f"${a.cost_in_window:.2f} / {a.requests_in_window}"))
            if a.prompt_tokens is not None:
                pairs.append(("Tokens per prompt (typical)",
                              f"{fmt.count(a.prompt_tokens)} · {a.prompt_cached:.0%} cached"))
            if a.prompt_heavy is not None:
                pairs.append(("Heavy prompt (about 1 in 5)", advisor.money(a, a.prompt_heavy + (0 if warm else a.cold_cost - a.warm_cost))))
            if a.last_reset:
                pairs.append(("Last compacted or cleared", f"{fmt.duration(now - a.last_reset)} ago"))
            for name, value in pairs:
                self._text(c, left, y, name, MUTED, 9)
                self._text(c, left + width, y, value, FG, 9, anchor="ne")
                y += s(20)
            y += s(6)
            item = c.create_text(left, y, text=a.detail, fill=FG, font=self.font(9), anchor="nw", width=width)
            y = c.bbox(item)[3] + s(8)
            for o in opts:
                text = f"{o['name']}: {o['cost']}" + (f" · saves {o['save']}" if o["save"] else "")
                self._text(c, left, y, ("★ " if o["best"] else "") + text,
                           hexcolor(icons.GREEN) if o["best"] else FG, 9, True)
                y += s(18)
                self._text(c, left, y, o["note"], MUTED, 8)
                y += s(20)
        y += s(10)
        self._hits.setdefault(canvas, []).append((top, y, key))
        return y

    def _toggle_chat(self, canvas, event):
        at = canvas.canvasy(event.y)
        for top, bottom, key in self._hits.get(canvas, []):
            if top <= at < bottom:
                self.open_chats.symmetric_difference_update({key})
                self._redraw()
                return

    def _draw_chats(self, state, now):
        c, s = self.chats, self.s
        position = c.yview()[0]
        c.delete("all")
        self._hits.pop(c, None)
        left, width = s(16), max(s(300), c.winfo_width() - s(32))
        y = s(8)
        rows, total = self._chat_rows(state, now)
        shown = f"{len(rows)} of {total} chats" if total > len(rows) else f"{total} chats"
        self.count.config(text=shown)
        if not rows:
            self._text(c, left, y + s(8), "No chats found for this range or filter.", MUTED)
            y += s(40)
        project = None
        for a in rows:
            if self.group.get() and a.project != project:
                project = a.project
                y += s(8)
                self._text(c, left, y, project, hexcolor(icons.GREEN), 10, True)
                y += s(28)
            y = self._chat_item(c, a, left, width, y, now)
        y += s(8)
        c.create_rectangle(left, y, left + width, y + s(2), fill=TRACK, width=0)
        y += s(18)
        self._text(c, left, y, "Which command?", size=12, bold=True)
        y += s(30)
        for name, text in self.GUIDE:
            self._text(c, left, y, name, hexcolor(icons.GREEN), 9, True)
            item = c.create_text(left + s(100), y, text=text, fill=FG, font=self.font(9),
                                 anchor="nw", width=width - s(100))
            y = c.bbox(item)[3] + s(10)
        self._text(c, left, y, "Rules of thumb from your logs, not Anthropic guidance. Costs are API list "
                               "prices. Percentages use the dollars-to-percent rate learned from your own "
                               "official readings, so they are estimates. Chats older than "
                               f"{self.engine.cfg['history_days']} days are not loaded.", MUTED, 8)
        y += s(30)
        c.configure(scrollregion=(0, 0, c.winfo_width(), y))
        c.yview_moveto(position)

    def _draw_review(self, state, now):
        c, s = self.review_canvas, self.s
        position = c.yview()[0]
        c.delete("all")
        left, width = s(16), max(s(300), c.winfo_width() - s(32))
        y = s(14)
        data = review.analyze(self.engine.records, self.engine.reader.titles, now, self.engine.cfg,
                              RANGES[self.review_range.get()])
        ratio = state.five.ratio
        kinds = {"cold": ("COLD CACHE", hexcolor(icons.AMBER)), "miss": ("CACHE MISS", hexcolor(icons.RED)),
                 "big": ("TOO LARGE", hexcolor(icons.AMBER))}
        share = data.extra / data.total_cost if data.total_cost else 0
        self._text(c, left, y, "Extra cost you could have avoided", size=12, bold=True)
        y += s(32)
        rows = [
            ("API-equivalent cost in this range", fmt.money(data.total_cost)),
            ("Possibly avoidable extra", f"{fmt.money(data.extra)}  ({share:.0%} of the total)"),
            ("Cold-cache resumes", f"{data.cold_count}  ·  {fmt.money(data.cold_extra)}"),
            ("Unexpected cache misses", f"{data.miss_count}  ·  {fmt.money(data.miss_extra)}"),
            (f"Messages above {fmt.count(self.engine.cfg['compact_at'])}",
             f"{data.big_messages}  ·  about {fmt.money(data.big_extra)} of re-reading"),
            ("Messages served from a warm cache",
             "no data" if data.warm_share is None else f"{data.warm_share:.0%} of {data.messages}"),
        ]
        for name, value in rows:
            self._text(c, left, y, name, MUTED)
            self._text(c, left + width, y, value, anchor="ne")
            y += s(22)
        y += s(14)
        self._text(c, left, y, "Biggest items", size=12, bold=True)
        y += s(32)
        if not data.events:
            self._text(c, left, y, "Nothing costly found in this range. Nice.", hexcolor(icons.GREEN))
            y += s(30)
        for e in data.events[:12]:
            c.create_rectangle(left, y, left + width, y + s(2), fill=TRACK, width=0)
            y += s(10)
            label, tone = kinds[e.kind]
            tag = self._text(c, left, y + s(2), label, tone, 8, True)
            x = c.bbox(tag)[2] + s(10)
            self._text(c, x, y, e.headline, FG, 10, True)
            cost = f"+${e.extra:.2f}"
            if ratio is not None:
                cost += f"  (≈ {advisor.points_text(e.extra * ratio)} of a 5-hour limit)"
            self._text(c, left + width, y + s(2), cost, tone, 9, True, "ne")
            y += s(24)
            self._text(c, left, y, f"{fmt.clock(e.ts)} · {e.title[:50]} · {e.project} · "
                                   f"{e.model.replace('claude-', '')} · {fmt.count(e.context)}", MUTED, 8)
            y += s(20)
            item = c.create_text(left, y, text=e.tip, fill=FG, font=self.font(9), anchor="nw", width=width)
            y = c.bbox(item)[3] + s(12)
        y += s(6)
        item = c.create_text(left, y, fill=MUTED, font=self.font(8), anchor="nw", width=width, text=(
            "Measured from your own logs. Extra is the API-list-price cost beyond what the same messages "
            "would have cost with a warm cache. The logs cannot show intent, so a resume may have been "
            "worth it. The percentages use the learned dollars-to-limit rate and are rough."))
        y = c.bbox(item)[3] + s(20)
        c.configure(scrollregion=(0, 0, c.winfo_width(), y))
        c.yview_moveto(position)

    def _draw_history(self, records, now):
        c, s = self.history, self.s
        c.delete("all")
        width, height = c.winfo_width(), c.winfo_height()
        left, right = s(44), width - s(16)
        half = height // 2

        self._text(c, s(16), s(10), "Official readings, last 24 hours", bold=True)
        weekly = self._text(c, right, s(10), "● Weekly", VIOLET, anchor="ne")
        self._text(c, c.bbox(weekly)[0] - s(16), s(10), "● 5-hour", BLUE, anchor="ne")
        top, bottom = s(38), half - s(26)
        for mark in (0, 50, 100):
            y = bottom - (bottom - top) * mark / 100
            c.create_line(left, y, right, y, fill=TRACK)
            self._text(c, left - s(6), y, f"{mark}%", MUTED, 8, anchor="e")
        start = now - 86400
        for name, color in (("five_hour", BLUE), ("week", VIOLET)):
            previous = None
            for reading in self.engine.history:
                limit = getattr(reading, name)
                if not limit or reading.fetched_at < start:
                    continue
                x = left + (right - left) * (reading.fetched_at - start) / 86400
                y = bottom - (bottom - top) * min(100, limit.pct) / 100
                # Do not draw a line across gaps where nothing was recorded.
                if previous and reading.fetched_at - previous[2] < 1800:
                    c.create_line(previous[0], previous[1], x, y, fill=color, width=s(2))
                else:
                    c.create_oval(x - s(2), y - s(2), x + s(2), y + s(2), fill=color, width=0)
                previous = (x, y, reading.fetched_at)
        self._text(c, left, bottom + s(6), "24h ago", MUTED, 8)
        self._text(c, right, bottom + s(6), "now", MUTED, 8, anchor="ne")

        days = metrics.daily(records, 14, now)
        peak = max((value for _, value in days), default=0) or 1
        self._text(c, s(16), half + s(6), "Daily API-equivalent cost, last 14 days", bold=True)
        top, bottom = half + s(52), height - s(28)
        slot = (right - left) / len(days)
        for index, (date, value) in enumerate(days):
            x = left + index * slot
            y = bottom - (bottom - top) * value / peak
            c.create_rectangle(x + slot * 0.15, y, x + slot * 0.85, bottom, fill=BLUE, width=0)
            if value:
                self._text(c, x + slot / 2, y - s(3), f"${value:.0f}", MUTED, 8, anchor="s")
            self._text(c, x + slot / 2, bottom + s(6), date.strftime("%d"), MUTED, 8, anchor="n")

    def _fill(self, name, records, now):
        week = [r for r in records if r.ts >= now - 7 * 86400]
        total = sum(r.cost for r in week) or 1
        if name == "periods":
            rows = [(label, fmt.money(t["cost"]), fmt.count(t["tokens"]), fmt.count(t["inp"]),
                     fmt.count(t["out"]), fmt.count(t["cache_read"]), fmt.count(t["cache_write"]),
                     t["requests"], t["sessions"]) for label, t in metrics.periods(records, now)]
        elif name == "models":
            rows = [(model, fmt.money(t["cost"]), f"{t['cost'] / total:.0%}", fmt.count(t["tokens"]),
                     fmt.count(t["out"]), fmt.count(t["thinking"]), f"{t['cache_hit']:.1%}",
                     t["requests"]) for model, t, _ in metrics.grouped(week, lambda r: r.model)]
        elif name == "projects":
            rows = [(project, fmt.money(t["cost"]), f"{t['cost'] / total:.0%}", fmt.count(t["tokens"]),
                     t["sessions"], t["requests"])
                    for project, t, _ in metrics.grouped(week, lambda r: r.project)]
        else:
            groups = metrics.grouped(week, lambda r: r.session)
            groups.sort(key=lambda g: g[2][-1].ts, reverse=True)
            rows = []
            for session, t, items in groups[:60]:
                main = next((r for r in reversed(items) if not r.subagent), items[-1])
                rows.append((self.engine.reader.titles.get(session, session[:8]), items[-1].project,
                             fmt.money(t["cost"]), fmt.count(t["tokens"]), fmt.count(main.context),
                             fmt.clock(items[-1].ts)))
        if self.rows.get(name) != rows:
            self.rows[name] = rows
            tree = self.tables[name]
            position = tree.yview()[0]
            tree.delete(*tree.get_children())
            for row in rows:
                tree.insert("", "end", values=row)
            tree.yview_moveto(position)
