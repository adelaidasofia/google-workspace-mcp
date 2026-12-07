"""The post-sign-in page is the Myko confirmation, served as HTML (tickets#8015)."""
from __future__ import annotations

import sys
import threading
import urllib.request
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import oauth_page  # noqa: E402


def test_page_is_self_contained_with_myko() -> None:
    page = oauth_page.success_page()
    assert "data:image/jpeg;base64,/9j/" in page
    assert "{" not in page.split("</style>")[1], "unfilled placeholder"
    assert "<script" not in page.lower()
    for external in ("http://", "https://", "src=\"//", "url("):
        assert external not in page, external


def test_library_serves_it_as_html() -> None:
    from google_auth_oauthlib import flow

    assert oauth_page.install() is True
    assert oauth_page.install() is True  # idempotent: no double wrapping
    app = flow._RedirectWSGIApp(oauth_page.success_page())

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args) -> None:
            pass

    server = make_server("127.0.0.1", 0, app, handler_class=Quiet)
    threading.Thread(target=server.handle_request, daemon=True).start()
    with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/?state=x&code=y", timeout=10) as resp:
        body = resp.read().decode("utf-8")
        headers = resp.headers
    server.server_close()
    assert headers.get_content_type() == "text/html"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "You're all set" in body and "Myko" in body


def test_missing_asset_keeps_plain_message(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(oauth_page, "_ASSETS", tmp_path)
    assert oauth_page.success_message() is None


def test_moved_library_class_keeps_plain_message(monkeypatch) -> None:
    from google_auth_oauthlib import flow

    monkeypatch.delattr(flow, "_RedirectWSGIApp")
    assert oauth_page.install() is False
    assert oauth_page.success_message() is None
