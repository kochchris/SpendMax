"""Who may do what: this Mac, and your phone through Tailscale.

SpendMax listens only on 127.0.0.1. `tailscale serve` runs on this Mac, takes
your phone's HTTPS requests, removes any identity headers the sender made up,
adds the real ones and passes the request on. So a request that shows any sign
of a proxy gets the phone's rules, and anything not listed there is refused:
- it must come from your private address and your Tailscale login
- it may look at everything, but change only what PHONE_CHANGES lists
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

LOCAL_HOSTS = ("127.0.0.1", "localhost")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
PROXY_PREFIXES = ("tailscale-", "x-forwarded-", "forwarded", "x-real-ip", "via")

# Linking and unlinking banks is deliberately absent, as is everything new until added here.
PHONE_CHANGES = [(method, re.compile(path)) for method, path in (
    ("PUT", r"/api/transactions/\d+/category"),
    ("POST", r"/api/categories"),
    ("PATCH", r"/api/categories/\d+"),
    ("POST", r"/api/bills"),
    ("PUT", r"/api/bills/\d+"),
    ("DELETE", r"/api/bills/\d+"),
    ("PUT", r"/api/bills/\d+/paid/\d{4}-\d\d-\d\d"),
    ("DELETE", r"/api/bills/\d+/paid/\d{4}-\d\d-\d\d"),
    ("PUT", r"/api/targets/[a-z_]+"),
    ("POST", r"/api/sync"),
)]


@dataclass(frozen=True)
class Phone:
    host: str                       # e.g. home-mac.tailnet-name.ts.net
    login: str = field(repr=False)  # the Tailscale account allowed in


def _host(headers) -> str:
    return urlparse(f"//{headers.get('host', '')}").hostname or ""


def is_remote(headers) -> bool:
    return _host(headers) not in LOCAL_HOSTS or any(k.lower().startswith(PROXY_PREFIXES) for k in headers.keys())


def refusal(headers, method: str, path: str, phone: Phone | None) -> str | None:
    """Why this request is refused, or None if it's fine."""
    remote = is_remote(headers)
    if remote:
        if phone is None or "tailscale-funnel-request" in headers or _host(headers) != phone.host:
            return "not allowed from here"
        logins = headers.getlist("tailscale-user-login")
        if len(logins) != 1 or logins[0].strip().lower() != phone.login.lower():
            return "not allowed from here"
    if method in SAFE_METHODS:
        return None
    origin = headers.get("origin")
    if origin is not None:
        o = urlparse(origin)
        if not ((o.scheme, o.hostname) == ("https", phone.host) if remote else o.hostname in LOCAL_HOSTS):
            return "cross-origin request refused"
    if headers.get("sec-fetch-site") == "cross-site":
        return "cross-site request refused"
    if remote and not any(method == m and p.fullmatch(path) for m, p in PHONE_CHANGES):
        return "This can only be changed on your Mac"
    return None
