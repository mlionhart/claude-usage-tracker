"""Is the phone page's address really your server right now? Asked before each push, because it carries a secret.

With Tailscale off, a 100.x address is an ordinary address that goes to whatever network the PC is on.
Addresses that have nothing to do with Tailscale are left alone.
"""

import ipaddress
import json
import os
import socket
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

TAILSCALE = [str(Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "Tailscale" / "tailscale.exe")]
RANGES = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


def _ip(text):
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _host(url):
    return (urlsplit(url).hostname or "").rstrip(".")


def is_local(url):
    ip = _ip(_host(url))
    return _host(url) == "localhost" or bool(ip and ip.is_loopback)


def applies(url, name=""):
    """Whether Tailscale has to vouch for this address: a machine name is set, or the address is a Tailscale one."""
    if is_local(url):
        return False
    ip = _ip(_host(url))
    return bool(name) or _host(url).endswith(".ts.net") or any(ip in r for r in RANGES if ip)


def _addresses(host):
    ip = _ip(host)
    return {ip} if ip else {_ip(info[4][0]) for info in socket.getaddrinfo(host, None)}


def refusal(url, name=""):
    """Why nothing may be sent to url, or "" when it may. Anything unexpected is a no."""
    try:
        if urlsplit(url).scheme not in ("http", "https") or not _host(url):
            return "mirror_url must start with http:// or https://"
        if not applies(url, name):
            return ""
    except ValueError:
        return "mirror_url is not a web address"
    try:
        done = subprocess.run([*TAILSCALE, "status", "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        state = json.loads(done.stdout.decode("utf-8", "replace"))
        if state.get("BackendState") != "Running":
            return "Tailscale is not running"
        wanted = name.strip().rstrip(".").lower()
        addresses = _addresses(_host(url))
        for machine in (state.get("Peer") or {}).values():
            if wanted and (machine.get("DNSName") or "").rstrip(".").lower() != wanted:
                continue
            if addresses and addresses <= {_ip(a) for a in machine.get("TailscaleIPs") or []}:
                return ""
        return f"mirror_url is not {wanted or 'one of your machines'} on Tailscale"
    except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
        return "Tailscale could not be asked"
