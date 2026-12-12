"""OAuth + multi-account token management for google-workspace-mcp.

Refresh tokens live in one of two backends (see _token_file): the OS keyring
(default — service name "google-workspace-mcp" / KEYRING_SERVICE, encrypted at
rest — Keychain on macOS, Credential Manager on Windows, Secret Service on
Linux), or an owner-only JSON file when GWS_TOKEN_FILE is set or tokens.json
exists next to this module. The file backend avoids the macOS Keychain's
per-app authorization prompts, which never persist on an ad-hoc-signed
interpreter (e.g. a uv-managed Python). Tokens are keyed by account email.
client_secret.json (the OAuth app identifier, not a user secret) sits on disk
at CLIENT_SECRET_PATH and is gitignored; tokens.json must be gitignored too.

Design: every Gmail/Calendar call takes an `account` email. We look up that
account's refresh token via the token store, rebuild Credentials, auto-refresh
if the access token expired, and hand back a googleapiclient service object.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Iterable, NoReturn

_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_mu = threading.Lock()


def _get_refresh_lock(email: str) -> threading.Lock:
    with _refresh_locks_mu:
        if email not in _refresh_locks:
            _refresh_locks[email] = threading.Lock()
        return _refresh_locks[email]


# In-process credential cache, keyed by email. Populated on first use of an
# account in this process; later calls reuse the cached Credentials and refresh
# in place when the access token expires. This keeps the keychain read to at
# most once per account per process — on macOS each keychain read can pop an
# authorization prompt, so reading per-call produced a prompt storm.
_creds_cache: dict[str, "Credentials"] = {}

import keyring
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE_DIR = Path(__file__).parent
CLIENT_SECRET_PATH = BASE_DIR / "client_secret.json"
ACCOUNTS_INDEX_PATH = BASE_DIR / "accounts_index.json"

KEYRING_SERVICE = "google-workspace-mcp"

# New consent requests. Method authorization references:
# https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send
# https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.sendAs/list
# https://developers.google.com/workspace/calendar/api/auth
# https://developers.google.com/workspace/drive/api/guides/api-specific-auth
# https://developers.google.com/workspace/docs/api/reference/rest/v1/documents/batchUpdate
# https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/batchUpdate
# gmail.modify also covers sending, drafts and send-as listing. Full Drive
# covers the Docs/Sheets methods and managing arbitrary existing files.
# drive.file covers selected/shared-with-app files, which would change the
# existing cross-file search and management surface.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/userinfo.email",
]

DEFAULT_ACCOUNT_ENV = "GWS_DEFAULT_ACCOUNT"

# The OAuth client (a Desktop app) comes from env or from client_secret.json.
# Env wins, so a client can register the connector in one command with no file on
# disk — the shape microsoft-365-mcp already uses for M365_CLIENT_ID. For a
# Desktop client the "secret" is a public-client identifier, not a user secret:
# it cannot be kept secret on an end user's machine and Google treats it that
# way. Both halves are required together; one alone is a misconfiguration, and
# falling back to the file there would silently ignore what the caller asked for.
CLIENT_ID_ENV = "GWS_CLIENT_ID"
CLIENT_SECRET_ENV = "GWS_CLIENT_SECRET"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"


class AccountError(Exception):
    """Raised when an account is missing, unauthorized, or can't be refreshed."""


def _load_index() -> list[str]:
    if not ACCOUNTS_INDEX_PATH.exists():
        return []
    try:
        return json.loads(ACCOUNTS_INDEX_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []


def _save_index(emails: Iterable[str]) -> None:
    ACCOUNTS_INDEX_PATH.write_text(
        json.dumps(sorted(set(emails)), indent=2), encoding="utf-8"
    )


# --- Token storage backend ------------------------------------------------
# Default: the OS keyring (cross-platform, encrypted at rest). Opt-in: a
# JSON file ({email: refresh_token}), locked to the owner (chmod 600 on
# macOS and Linux, an owner-only ACL on Windows). File mode skips the macOS
# Keychain entirely, so there are no per-app ACL / partition-list prompts —
# the failure mode when the server runs on an ad-hoc-signed interpreter whose
# signature can't anchor a persistent "Always Allow". File mode is active when
# GWS_TOKEN_FILE is set OR tokens.json exists next to this module. Keep the
# file gitignored.
TOKEN_FILE_ENV = "GWS_TOKEN_FILE"
DEFAULT_TOKEN_FILE = BASE_DIR / "tokens.json"


def _token_file() -> "Path | None":
    env = os.environ.get(TOKEN_FILE_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    if DEFAULT_TOKEN_FILE.exists():
        return DEFAULT_TOKEN_FILE
    return None


def _file_tokens() -> dict:
    p = _token_file()
    if p is None or not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _restrict_to_owner(p: Path) -> None:
    """Make the token file readable only by the user who owns it.

    chmod is the whole story on macOS and Linux. On Windows it is close to a
    no-op: the CRT maps mode 0o600 onto the single read-only attribute and
    ignores the group and other bits entirely, so a file the comment calls
    "chmod 600" is in fact readable by every other account on the machine and
    by anything running as them. Nothing raises, which is the problem -- the
    call appears to have worked.

    So on Windows the ACL is what has to change: drop inheritance from the
    parent directory (which is where the broad grants come from) and grant
    full control to this user alone. icacls ships with Windows and is the
    supported way to do this without a pywin32 dependency.

    Best effort by design. A path on a filesystem with no ACLs (a FAT USB
    stick, some network shares) cannot be restricted, and refusing to store the
    token there would be worse than storing it; the keyring backend, which is
    the default on Windows, is the answer for anyone who needs the guarantee.
    """
    try:
        p.chmod(0o600)
    except OSError:
        pass
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME") or ""
    if not user:
        return
    domain = os.environ.get("USERDOMAIN") or ""
    account = f"{domain}\\{user}" if domain else user
    try:
        subprocess.run(
            ["icacls", str(p), "/inheritance:r", "/grant:r", f"{account}:(F)"],
            check=False,
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _file_write(tokens: dict) -> None:
    p = _token_file() or DEFAULT_TOKEN_FILE
    p.write_text(json.dumps(tokens, indent=2), encoding="utf-8")
    _restrict_to_owner(p)


def _store_get(email: str) -> "str | None":
    if _token_file() is not None:
        return _file_tokens().get(email)
    return keyring.get_password(KEYRING_SERVICE, email)


def _store_set(email: str, refresh_token: str) -> None:
    if _token_file() is not None:
        tokens = _file_tokens()
        tokens[email] = refresh_token
        _file_write(tokens)
    else:
        keyring.set_password(KEYRING_SERVICE, email, refresh_token)


def _store_delete(email: str) -> None:
    if _token_file() is not None:
        tokens = _file_tokens()
        if tokens.pop(email, None) is not None:
            _file_write(tokens)
    else:
        try:
            keyring.delete_password(KEYRING_SERVICE, email)
        except keyring.errors.PasswordDeleteError:
            pass


def list_accounts() -> list[str]:
    """Return all account emails from the on-disk index.

    The index (written by add_account / removed by remove_account) is the source
    of truth. We deliberately do NOT read each token from the keychain here:
    doing so decrypts every secret just to enumerate, which on macOS triggers a
    Keychain authorization prompt per item per process. Token presence is
    verified lazily by _credentials_for(), which fails loud if a token is gone.
    """
    return _load_index()


def default_account() -> str:
    """Return the default account: env override, else first account in index."""
    env_default = os.environ.get(DEFAULT_ACCOUNT_ENV, "").strip()
    if env_default:
        return env_default
    accounts = list_accounts()
    if not accounts:
        raise AccountError(
            "No accounts configured. Run gws_account_add first, or see SETUP.md."
        )
    return accounts[0]


def _resolve(account: str | None) -> str:
    return (account or "").strip() or default_account()


def client_config() -> dict:
    """Return the installed-app OAuth client config. Env wins over the file.

    Raises AccountError when no client is configured, or when only one half of
    the env pair is set (a typo there must fail loudly, not quietly fall back).
    """
    client_id = os.environ.get(CLIENT_ID_ENV, "").strip()
    client_secret = os.environ.get(CLIENT_SECRET_ENV, "").strip()
    if client_id and client_secret:
        return {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uris": ["http://localhost"],
                "auth_uri": AUTH_URI,
                "token_uri": TOKEN_URI,
            }
        }
    if client_id or client_secret:
        missing = CLIENT_SECRET_ENV if client_id else CLIENT_ID_ENV
        raise AccountError(
            f"{missing} is not set. {CLIENT_ID_ENV} and {CLIENT_SECRET_ENV} must "
            f"be set together, or unset both and use {CLIENT_SECRET_PATH}."
        )
    if CLIENT_SECRET_PATH.exists():
        try:
            return json.loads(CLIENT_SECRET_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise AccountError(f"{CLIENT_SECRET_PATH} is not valid JSON: {e}") from e
    raise AccountError(
        f"No OAuth client configured. Set {CLIENT_ID_ENV} and {CLIENT_SECRET_ENV}, "
        f"or create {CLIENT_SECRET_PATH}. See SETUP.md."
    )


def _check_client_secret() -> None:
    client_config()


class _DesktopFlow(InstalledAppFlow):
    def fetch_token(self, **kwargs):
        session = self.oauth2session
        requested = session.scope
        expected = set(requested)

        def check_returned_scopes(response):
            try:
                payload = response.json()
            except ValueError:
                raise AccountError("Google returned an invalid token response.") from None
            if not isinstance(payload, dict):
                raise AccountError("Google returned an invalid token response.")
            if "error" in payload or "scope" not in payload:
                # Let OAuthLib handle provider errors. An omitted scope can
                # represent unchanged access (RFC 6749 §§3.3, 5.1).
                return response
            raw_scope = payload["scope"]
            if not isinstance(raw_scope, str):
                raise AccountError("Google returned invalid permissions. No credential was saved.")
            # OAuth scope tokens are separated by one ASCII space (RFC 6749
            # §3.3). Do not normalize malformed whitespace into a valid grant.
            reported = raw_scope.split(" ")
            if not all(reported):
                raise AccountError("Google returned invalid permissions. No credential was saved.")
            actual = set(reported)
            if actual == expected:
                return response
            if (
                response.status_code == 200
                and self.client_config["token_uri"] == response.url == TOKEN_URI
                and actual == expected | {"openid"}
            ):
                # Google can return this identity scope alongside all the
                # requested scopes. Let OAuthLib parse the actual response.
                session.scope = reported
                return response
            raise AccountError("Google returned unexpected permissions. No credential was saved.")

        session.register_compliance_hook("access_token_response", check_returned_scopes)
        try:
            return super().fetch_token(**kwargs)
        finally:
            # The credentials report the original request and actual grant
            # separately. Never carry the token comparison into another call.
            session.scope = requested
            session.compliance_hook["access_token_response"].discard(check_returned_scopes)


def add_account(port: int = 0) -> dict:
    """Launch OAuth, store its refresh token, return requested and reported scopes.

    Call this once per account. Uses localhost redirect on a random port.
    """
    flow = _DesktopFlow.from_client_config(client_config(), SCOPES)
    page = "Return to your app to check the connection result. You can close this tab."
    try:
        import oauth_page

        page = oauth_page.success_message() or page
    except Exception:
        pass
    creds = flow.run_local_server(
        port=port, open_browser=True, prompt="consent", success_message=page
    )

    userinfo = build("oauth2", "v2", credentials=creds).userinfo().get().execute()
    email = userinfo.get("email", "").lower()
    if not email:
        raise AccountError("OAuth succeeded but userinfo didn't return an email.")

    if not creds.refresh_token:
        raise AccountError(
            "Google didn't return a refresh_token. Saved connections were kept. "
            "Run gws_account_add again with the same Google account."
        )
    _store_set(email, creds.refresh_token)
    _creds_cache.pop(email, None)  # drop any stale cached creds for a re-auth

    index = _load_index()
    if email not in index:
        index.append(email)
        _save_index(index)

    return {
        "email": email,
        "scopes": list(creds.scopes or []),  # Legacy requested-scope field.
        "requested_scopes": list(SCOPES),
        "granted_scopes": (
            list(creds.granted_scopes) if creds.granted_scopes is not None else None
        ),
        "status": "added",
    }


def remove_account(email: str) -> dict:
    email = email.lower().strip()
    _store_delete(email)
    index = [e for e in _load_index() if e != email]
    _save_index(index)
    _creds_cache.pop(email, None)
    return {"email": email, "status": "removed"}


def _is_invalid_grant(err: RefreshError) -> bool:
    """True when a refresh failed because the grant itself is dead: an expired
    (7-day test-mode reset) or revoked refresh token, as opposed to a
    misconfigured client or a transient transport error. google-auth passes the
    parsed OAuth error payload as a RefreshError arg; fall back to message text.
    """
    for arg in getattr(err, "args", ()):  # e.g. ("invalid_grant: ...", {"error": ...})
        if isinstance(arg, dict) and arg.get("error") == "invalid_grant":
            return True
    return "invalid_grant" in str(err)


def _refresh_failed(email: str, err: RefreshError) -> NoReturn:
    """Turn a raw RefreshError into an actionable AccountError (MYC-2602).

    A dead grant (invalid_grant) cannot be salvaged, so forget the cached and
    stored token (re-reading it just re-fails, and re-prompts the macOS
    keychain) and tell the user the one command that fixes it. Any other
    RefreshError keeps the token but still surfaces a readable message instead
    of a raw OAuth stack trace.
    """
    _creds_cache.pop(email, None)
    if _is_invalid_grant(err):
        _store_delete(email)
        raise AccountError(
            f"Your Google login for {email} expired (test-mode OAuth apps "
            f"reset the connection about weekly). Run gws_account_add to "
            f"reconnect it."
        ) from err
    raise AccountError(
        f"Couldn't refresh Google credentials for {email}: {err}. "
        f"Run gws_account_add to re-authorize it."
    ) from err


def _credentials_for(email: str) -> Credentials:
    _check_client_secret()
    with _get_refresh_lock(email):
        # Reuse cached credentials when possible to avoid a keychain read (and
        # its macOS prompt) on every call. Refresh in place on expiry — the
        # refresh uses the in-memory refresh_token, not the keychain.
        cached = _creds_cache.get(email)
        if cached is not None:
            if cached.valid:
                return cached
            if cached.expired and cached.refresh_token:
                try:
                    cached.refresh(Request())
                except RefreshError as err:
                    _refresh_failed(email, err)
                return cached

        refresh_token = _store_get(email)
        if not refresh_token:
            raise AccountError(
                f"No refresh token for {email}. Run gws_account_add to authorize it."
            )

        client_cfg = client_config()
        installed = client_cfg.get("installed") or client_cfg.get("web") or {}
        client_id = installed.get("client_id")
        client_secret = installed.get("client_secret")

        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
            # Stored tokens carry their own grants, including legacy grants.
            # Do not ask a refresh to acquire new consent scopes (RFC 6749 §6).
        )
        try:
            creds.refresh(Request())
        except RefreshError as err:
            _refresh_failed(email, err)
        _creds_cache[email] = creds
        return creds


def service(api: str, version: str, account: str | None = None):
    """Return an authenticated googleapiclient service for the given account."""
    email = _resolve(account)
    creds = _credentials_for(email)
    return build(api, version, credentials=creds, cache_discovery=False)
