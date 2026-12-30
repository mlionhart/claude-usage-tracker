# Claude Usage Tray

Your Claude 5-hour and weekly usage, always visible next to the Windows clock, plus advice on
when to compact or clear a chat.

> Unofficial. Not affiliated with or endorsed by Anthropic. It reads an undocumented usage
> endpoint, which may change or stop working without notice. It uses your existing Claude
> Code login and never sends a prompt, so it costs no tokens.

## Start it

Double-click `ClaudeUsage.pyw`. Needs Python 3.10+ on Windows with Pillow (`pip install -r requirements.txt`).

First time only: Windows hides new tray icons. Click the `^` arrow by the clock and drag
both icons onto the taskbar.

## Reading the icons

| Icon | Meaning |
|---|---|
| Solid tile | 5-hour limit, percent used |
| Framed dark tile | Weekly limit, percent used |
| Green / amber / red | under 60 / 60 to 84 / 85 and up |
| White corner dot | Estimate, not yet confirmed by an official reading |
| Gray | No official reading for 25 minutes or more |

Hover for reset times. Left-click opens the window. Right-click for refresh, estimates, alerts,
**Start with Windows** and Quit.

## Where the numbers come from

- **Official readings** come from the usage service behind Claude Code's `/usage`, using
  the login in `~/.claude/.credentials.json`. Checked every 2 min, day and night (claude.ai
  chat use leaves no local trace, so there is no reliable "idle"), sooner if the estimate
  jumps 5 points (never more often than every 30 s). After a rate limit it eases to every
  3 min for 15 min, then backs off further if it persists.
- **Estimates** fill the gap. Local Claude Code logs are read every 2 s, and token use
  since the last official reading is converted into percentage points. An official
  reading always replaces the estimate, whether it is higher or lower.
- If the login has expired, the app runs `claude -p /usage` (no tokens used). It never
  writes your credentials itself.

## The window

A web page served to this PC only, shown in an Edge app window (your default browser if Edge is missing). It follows
Windows' light or dark setting, and the same page works on a phone. Ctrl and + or - changes the text size.

| Screen | Shows |
|---|---|
| **Now** | Week and 5-hour use with their pace, the week by day, work per 1%, your latest chats |
| **Chats** | Each chat's size, what your next prompt costs, and whether `/compact` or `/clear` is worth it. "Costly moments": what cost extra in the last 7 days and what would have been cheaper |
| **Trends** | One figure at a time per day or plan week, for everything, a project or a model |
| **Tables** | Totals per period, model, project and chat; CSV export |

- `/compact` or `/clear` is suggested only when it cuts at least a fifth of a prompt's cost.
- The black line on a bar is how much of the week or the 5 hours has passed.
- "≈" is an estimate, not yet confirmed by an official reading.
- The logs cannot show your intent, so treat costly moments as something to think about, not a verdict.

Alerts fire at 75, 90 and 100 percent, when a limit resets, when a chat passes the compact line, and when its cache is
about to end. The thresholds are rules of thumb: change `compact_at`, `watch_at` or `cache_ttl_seconds` in `config.json`.

**How the window is kept private:** the server listens on 127.0.0.1 only, on a new port and with a new key at each
start. Without the key it gives out an empty page and no data, and it refuses requests that other websites send. The
page can ask for a check, add or remove a mark, and export; it never gets your login. Its Edge profile is separate
(`window` in the settings folder), so your extensions and browsing history stay out of it.

## Limits of what it shows

- The usage service is undocumented and may change.
- Token, cost and session figures cover Claude Code on this PC only. claude.ai chat and
  other devices show up in the official percentages, not in those figures.
- Cost is the API list-price equivalent, not a charge on your subscription. Prices are in
  `claude_usage/pricing.py` and need updating when new models ship. A model that is not listed there has no
  price: the window says so, and its cost counts as nothing. Once a day the app reads Anthropic's public price page
  (no login, nothing about you is sent) and says when a price changed or a model is new; it never changes a price
  itself. Turn it off with `"price_check": false` in `config.json`.
- The logs hold no line for what a compaction itself costs, so totals are a little low.
- Estimates are rough, particularly just after a window resets.

## Settings and data

`%LOCALAPPDATA%\ClaudeUsageTray` holds `config.json` (created when you change a menu
setting; you can add `poll_active_seconds`, `poll_idle_seconds`, `alert_thresholds`,
`history_days`), `usage.db`, `history.jsonl` (the last two weeks of readings) and `app.log`.

To remove it: turn off **Start with Windows**, Quit, then delete this folder and that one.

## Trends

Claude Code deletes its logs after a while, so totals per hour, project and model are kept in `usage.db`: counts,
sizes and list-price cost, each change of the official percentages, compactions, and events you mark. No message
text, chat titles or file paths. The first start fills it from the logs that are still there.

Set `backup_dir` in `config.json` to a folder your own backup covers: the app keeps a whole, checked copy of `usage.db`
there, at most an hour old while it runs. To restore: Quit, copy that file over `usage.db`, start again.

```
python -m claude_usage.trends --days 30
python -m claude_usage.trends --weeks --project my-project
python -m claude_usage.trends --mark 2027-01-03T17:00 "New plan"
```

"$ per 1%" is the list-price value of the work done for each percent of the weekly limit. A blank means there is
not enough data. "Test steps" is a guess from the text of the commands. Marks can also be added under "Marks and figures".

## Phone view (optional, off by default)

Set `mirror_url` and `mirror_secret` in `config.json` and the app POSTs a JSON snapshot
(both percentages, reset times, chat advice with titles, trends with project and model names, and totals; never your
login or any message text) to `<mirror_url>/push` every
30 seconds, with the secret in an `X-Push-Secret` header. You supply the receiver, for example a tiny
server behind a login that stores it as `snapshot.json` next to `claude_usage/page/index.html`. Failures are logged and ignored.

If the address is a Tailscale one (100.64.0.0/10 or `*.ts.net`), nothing is sent unless Tailscale is running and one
of your machines has that address. Set `mirror_tailscale_name` to your server's full Tailscale name (for example
`myserver.tail1234.ts.net`) to allow that one machine only; set it too if `mirror_url` uses a short name. Without
Tailscale, use an `https://` address: over plain `http://` the secret can be read on the way. `mirror_url` has to be
the final address, since redirects are not followed.

## Tests

```
python -m unittest discover -s tests -t .
```

## License

MIT, see `LICENSE`.
