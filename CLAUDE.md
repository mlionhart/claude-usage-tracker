<!-- hq-map-flags:start (written by hq-app/ops/project_flags_sync.py; edit the map, not this block) -->
## Open flags from the HQ project map (fix or account for these first)

From the `claude-usage-tracker` map (12/11/26; HQ: /projects/claude-usage-tracker; source: snippets/hq/projects/claude-usage-tracker.yaml). Fixing one? Delete its flag from that YAML, rerun hq-app/ops/project_flags_sync.py, and tick its line in snippets/hq/hq-tasks.md.

- **Settings and history** (warn): Not in the nightly off-PC backup: restic's sources leave out AppData, so only the weekly Hasleo system image on D: (same PC) has the history. The push secret sits in plain text here, readable by anything running as you.
- **Cloudflare** (warn): The page does not check Access's signed token, and the same page and snapshot also answer on the Tailscale port without any secret, so every device on the tailnet can read your chat titles and project names (no Tailscale access rules yet). Check the token on the tunnel side and serve only /push on 8041.
- **Cloudflare > cloudflared connector** (warn): `cloudflared:latest`, not pinned to a version.
- **usage-mirror** (warn): Not in git: code and compose live only on Server 1 (covered by its restic backup; open task to move them to a private repo). Container not read-only and keeps default capabilities.
- **Anthropic usage** (warn): Grey area: Anthropic says subscription logins are meant for Claude Code and claude.ai, and that tools should use API keys; the page says nothing about reading usage. The endpoint is undocumented and may change. The `claude -p /usage` fallback stays inside Claude Code.

<!-- hq-map-flags:end -->
