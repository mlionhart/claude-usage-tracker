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

Hover for reset times. Left-click for the dashboard. In the dashboard, text grows when you
stretch or maximize the window, and **Ctrl + mouse wheel** (or Ctrl + and Ctrl -, Ctrl 0 to
reset) sets your preferred size, which is remembered. Right-click for refresh, estimates,
alerts, **Start with Windows** and Quit.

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

## Dashboard

Both limits with reset countdown, burn rate, projection and pace; per-model limits when
your plan has them; weekly use by surface; extra usage credits; current window tokens,
cache hit rate and savings, context size, subagent and large-context share; 24 h history
and 14 day cost charts; totals by period, model, project and session; CSV export.
Alerts fire at 75, 90 and 100 percent and when a limit resets.

## Chats tab: what to do with each conversation

For each chat from the last 24 hours: context size against the 1M window, a marker at 150K
("getting large") and 400K (the compact line), a cache countdown (warm for about an hour
after your last message), what the next message will cost warm versus cold, and a
suggestion: keep going, `/compact` (same task, chat is large), or `/clear` / new chat
(new task, or cache cold). A short guide to the commands is at the bottom of the tab. The
tray tooltip shows the newest chat's size and cache time. Toast alerts fire when a chat
passes the compact line or its cache is about to end (right-click: Context alerts).

Use the range menu (24 hours to 30 days), the filter box and **Group by project** to browse
every chat. Recent chats get a full card, older ones a compact row.

## Review tab: what you could have done better

A look back over the last day to 30 days, measured from your own logs: cold-cache resumes
(coming back to a big chat after the cache ended), unexpected cache misses, and messages
sent above the compact line, each with the extra API-equivalent cost and a suggestion. It
also shows how often your messages were served from a warm cache. The logs cannot show your
intent, so treat the items as prompts to think about, not verdicts.

The thresholds are rules of thumb. Change `compact_at`, `watch_at` or
`cache_ttl_seconds` in `config.json` (the app detects the real cache lifetime from each
chat's own cache writes, and falls back to `cache_ttl_seconds`).

## Limits of what it shows

- The usage service is undocumented and may change.
- Token, cost and session figures cover Claude Code on this PC only. claude.ai chat and
  other devices show up in the official percentages, not in those figures.
- Cost is the API list-price equivalent, not a charge on your subscription. Prices are in
  `claude_usage/pricing.py` and need updating when new models ship. A model that is not listed there has no
  price: the window says so, and its cost counts as nothing.
- The logs hold no line for what a compaction itself costs, so totals are a little low.
- Estimates are rough, particularly just after a window resets.

## Settings and data

`%LOCALAPPDATA%\ClaudeUsageTray` holds `config.json` (created when you change a menu
setting; you can add `poll_active_seconds`, `poll_idle_seconds`, `alert_thresholds`,
`history_days`), `usage.db`, `history.jsonl` (the last two weeks of readings) and `app.log`.

To remove it: turn off **Start with Windows**, Quit, then delete this folder and that one.

## Trends (no screen yet)

Claude Code deletes its logs after a while, so totals per hour, project and model are kept in `usage.db`: counts,
sizes and list-price cost, each change of the official percentages, compactions, and events you mark. No message
text, chat titles or file paths. The first start fills it from the logs that are still there. Back this file up.

```
python -m claude_usage.trends --days 30
python -m claude_usage.trends --weeks --project my-project
python -m claude_usage.trends --mark 2027-01-03T17:00 "New plan"
```

"$ per 1%" is the list-price value of the work done for each percent of the weekly limit. A blank means there is
not enough data. "Test steps" is a guess from the text of the commands.

## Phone view (optional, off by default)

Set `mirror_url` and `mirror_secret` in `config.json` and the app POSTs a small JSON snapshot
(both percentages, reset times, chat advice; never your login) to `<mirror_url>/push` every
30 seconds, with the secret in an `X-Push-Secret` header. You supply the receiver, for example a tiny
page on your own server behind a login. Failures are logged and ignored.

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
