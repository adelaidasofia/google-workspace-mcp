"""The browser callback page, shown before the connection result is known.

google-auth-oauthlib serves `success_message` as text/plain, so a bare HTML
string would show up as source. install() swaps the content type to HTML (and
adds a locked-down CSP) once, for this process. If the library's private
callback class ever moves, install() does nothing and the caller's neutral
plain message is shown. The originating app reports the connection result.
"""

from __future__ import annotations

import base64
import threading
from pathlib import Path

_ASSETS = Path(__file__).resolve().parent / "assets"
_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
_lock = threading.Lock()


def success_page() -> str:
    """Self-contained HTML (Myko inlined, no script, no network request)."""
    template = (_ASSETS / "oauth-success.html").read_text(encoding="utf-8")
    myko = base64.b64encode((_ASSETS / "myko-callback.jpg").read_bytes()).decode("ascii")
    return template.replace("{myko}", myko)


def install() -> bool:
    """Make the library serve its success message as HTML. True when applied."""
    try:
        from google_auth_oauthlib import flow
    except ImportError:
        return False
    base = getattr(flow, "_RedirectWSGIApp", None)
    if base is None:
        return False
    with _lock:
        if getattr(base, "_myko_html", False):
            return True
        _wrap(base)
    return True


def success_message() -> str | None:
    """The HTML for success_message, or None for the caller's neutral fallback.
    Never raises: a missing asset or a moved library class must not stop a
    sign-in."""
    try:
        page = success_page()  # build first: a missing asset must not patch the class
        return page if install() else None
    except Exception:
        return None


def _wrap(base) -> None:
    original_call = base.__call__

    def __call__(self, environ, start_response):
        def start(status, headers, *args):
            if status.startswith("200"):
                headers = [h for h in headers if h[0].lower() != "content-type"] + [
                    ("Content-Type", "text/html; charset=utf-8"),
                    ("Content-Security-Policy", _CSP),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Cache-Control", "no-store"),
                    ("Referrer-Policy", "no-referrer"),
                ]
            return start_response(status, headers, *args)

        return original_call(self, environ, start)

    base.__call__ = __call__
    base._myko_html = True
