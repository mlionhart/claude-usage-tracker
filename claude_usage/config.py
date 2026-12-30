import json
import logging
import os
import tempfile
from pathlib import Path



def known_folder(folder_id, fallback):
    """Ask Windows for a user folder, so a launch with a bare environment still finds the right one."""
    try:
        import ctypes
        from ctypes import wintypes as w
        guid = ctypes.c_byte * 16
        ident = (w.BYTE * 16).from_buffer_copy(__import__("uuid").UUID(folder_id).bytes_le)
        path = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32
        if shell32.SHGetKnownFolderPath(ctypes.byref(ident), 0, None, ctypes.byref(path)) == 0:
            value = path.value
            ctypes.windll.ole32.CoTaskMemFree(path)
            return Path(value)
    except Exception:
        pass
    return Path(fallback)


LOCAL_APP_DATA = known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
                              os.environ.get("LOCALAPPDATA") or Path.home())
PROFILE = known_folder("5E6C858F-0E22-4760-9AFE-EA3317B67173", Path.home())
DATA_DIR = LOCAL_APP_DATA / "ClaudeUsageTray"
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or PROFILE / ".claude")

DEFAULTS = {
    "poll_active_seconds": 120,  # official checks while Claude Code is working (Anthropic throttles faster polling)
    "poll_idle_seconds": 120,   # claude.ai chat use leaves no local trace, so idle still checks
    "estimates": True,           # move the numbers between official checks
    "alerts": True,
    "alert_thresholds": [75, 90, 100],
    "history_days": 30,          # how far back local logs are read
    "context_alerts": True,
    "compact_at": 400_000,       # context size where the advisor says to compact or clear
    "watch_at": 150_000,         # context size where it starts to say "getting large"
    "cache_ttl_seconds": 3600,   # used until a chat's own cache writes show the real one
    "ratio_since": 0,            # epoch seconds: learn dollars-to-percent only from readings after this (set on a plan change)
    "price_check": True,         # once a day, compare the price list with Anthropic's public price page
    "backup_dir": "",            # optional: keep a safe copy of usage.db in this folder, for your own backup to pick up
    "mirror_url": "",            # optional phone page: your server's push address, e.g. http://100.x.x.x:8041
    "mirror_secret": "",         # shared secret the server expects with each push
    "mirror_tailscale_name": "", # the server's full Tailscale name, e.g. myserver.tail1234.ts.net: push only to that machine
}


def load():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads((DATA_DIR / "config.json").read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        logging.warning("config.json is unreadable, using defaults")
        try:        # keep it: the next saved setting would otherwise overwrite what is in there
            os.replace(DATA_DIR / "config.json", DATA_DIR / "config.unreadable.json")
        except OSError:
            pass
    # Guard against settings that would get the account rate limited.
    cfg["poll_active_seconds"] = max(30, cfg["poll_active_seconds"])
    cfg["poll_idle_seconds"] = max(cfg["poll_active_seconds"], cfg["poll_idle_seconds"])
    return cfg


def save(cfg):
    write_whole(DATA_DIR / "config.json", json.dumps(cfg, indent=2))


def write_whole(path, text):
    """Replace a file in one step, so a crash or power cut leaves the old one or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
