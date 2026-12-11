"""Consent changes must not widen old refresh requests or erase a working login."""

from datetime import datetime
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

import accounts


EMAIL = "member@example.com"
OLD_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]
NEW_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/userinfo.email",
]


@pytest.fixture(autouse=True)
def isolated_accounts(tmp_path, monkeypatch):
    """Every storage/client value is synthetic; Keychain must never be used."""
    monkeypatch.setenv(accounts.CLIENT_ID_ENV, "test-client.apps.googleusercontent.com")
    monkeypatch.setenv(accounts.CLIENT_SECRET_ENV, "test-client-secret")
    monkeypatch.setenv(accounts.TOKEN_FILE_ENV, str(tmp_path / "tokens.json"))
    monkeypatch.setattr(accounts, "ACCOUNTS_INDEX_PATH", tmp_path / "accounts.json")
    monkeypatch.setattr(accounts, "_creds_cache", {})
    for name in ["get_password", "set_password", "delete_password"]:
        monkeypatch.setattr(
            accounts.keyring, name,
            lambda *_a, **_kw: pytest.fail("test attempted real credential storage"),
        )


def token_endpoint(monkeypatch, scopes, status=200, error=None):
    """Replace only external HTTP; run the real SDK's encoded refresh request."""
    requests = []

    def request(url, method="GET", body=None, headers=None, **kwargs):
        assert url == accounts.TOKEN_URI
        assert method == "POST"
        requests.append(parse_qs(body.decode("utf-8")))
        payload = (
            {"error": error, "error_description": "synthetic endpoint refusal"}
            if error else
            {"access_token": "test-access-token", "expires_in": 3600,
             "token_type": "Bearer", "scope": " ".join(scopes)}
        )
        return SimpleNamespace(
            status=status, data=json.dumps(payload).encode("utf-8"), headers={}
        )

    monkeypatch.setattr(accounts, "Request", lambda: request)
    return requests


@pytest.mark.parametrize("granted", [OLD_SCOPES, NEW_SCOPES, [NEW_SCOPES[0]]],
                         ids=["legacy", "reduced", "partial"])
def test_cold_refresh_uses_the_existing_grant_without_requesting_global_scopes(
    monkeypatch, granted
):
    accounts._store_set(EMAIL, "test-refresh-token")
    requests = token_endpoint(monkeypatch, granted)

    credentials = accounts._credentials_for(EMAIL)

    assert requests == [{
        "grant_type": ["refresh_token"],
        "client_id": ["test-client.apps.googleusercontent.com"],
        "client_secret": ["test-client-secret"],
        "refresh_token": ["test-refresh-token"],
    }]
    assert credentials.token == "test-access-token"
    assert credentials.scopes is None
    assert accounts._store_get(EMAIL) == "test-refresh-token"


@pytest.mark.parametrize("granted", [OLD_SCOPES, NEW_SCOPES], ids=["legacy", "reduced"])
def test_cached_expiry_refresh_also_omits_a_new_scope_request(monkeypatch, granted):
    accounts._store_set(EMAIL, "test-refresh-token")
    requests = token_endpoint(monkeypatch, granted)
    credentials = accounts._credentials_for(EMAIL)
    credentials.expiry = datetime(2000, 1, 1)

    refreshed = accounts._credentials_for(EMAIL)

    assert refreshed is credentials
    assert len(requests) == 2
    assert all("scope" not in request for request in requests)
    assert refreshed.token == "test-access-token"


@pytest.mark.parametrize("cached", [False, True], ids=["cold", "cache"])
@pytest.mark.parametrize("error,kept", [("invalid_grant", False), ("invalid_scope", True)])
def test_http_refresh_failure_keeps_the_existing_token_contract(
    monkeypatch, cached, error, kept
):
    accounts._store_set(EMAIL, "test-refresh-token")
    if cached:
        accounts._creds_cache[EMAIL] = Credentials(
            token="expired-test-access", refresh_token="test-refresh-token",
            token_uri=accounts.TOKEN_URI,
            client_id="test-client.apps.googleusercontent.com",
            client_secret="test-client-secret", expiry=datetime(2000, 1, 1),
        )
    token_endpoint(monkeypatch, OLD_SCOPES, status=400, error=error)

    with pytest.raises(accounts.AccountError, match="gws_account_add"):
        accounts._credentials_for(EMAIL)

    assert accounts._store_get(EMAIL) == ("test-refresh-token" if kept else None)
    assert EMAIL not in accounts._creds_cache


def fake_consent(monkeypatch, refresh_token="replacement-refresh", granted=None, email=EMAIL):
    """Stop at the local browser boundary, keeping the real consent URL builder."""
    observed = {}

    def run_local_server(flow, **kwargs):
        url, _ = flow.authorization_url(prompt=kwargs["prompt"])
        observed.update(parse_qs(urlsplit(url).query))
        return Credentials(
            token="test-access-token", refresh_token=refresh_token,
            token_uri=accounts.TOKEN_URI,
            client_id="test-client.apps.googleusercontent.com",
            client_secret="test-client-secret",
            scopes=flow.oauth2session.scope, granted_scopes=granted,
        )

    monkeypatch.setattr(InstalledAppFlow, "run_local_server", run_local_server)
    userinfo = SimpleNamespace(execute=lambda: {"email": email})
    monkeypatch.setattr(
        accounts, "build", lambda *_a, **_kw:
        SimpleNamespace(userinfo=lambda: SimpleNamespace(get=lambda: userinfo)),
    )
    return observed


def test_new_consent_requests_only_the_supported_reduced_permissions(monkeypatch):
    observed = fake_consent(monkeypatch, granted=NEW_SCOPES)

    accounts.add_account()

    assert set(observed["scope"][0].split()) == set(NEW_SCOPES)
    assert observed["client_id"] == ["test-client.apps.googleusercontent.com"]
    assert observed["prompt"] == ["consent"]


@pytest.mark.parametrize("granted", [NEW_SCOPES, [NEW_SCOPES[0]], [], None],
                         ids=["complete", "partial", "empty", "unreported"])
def test_add_account_distinguishes_requested_scopes_from_reported_grants(
    monkeypatch, granted
):
    accounts._store_set(EMAIL, "previous-refresh")
    accounts._save_index([EMAIL])
    accounts._creds_cache[EMAIL] = object()
    fake_consent(monkeypatch, granted=granted)

    result = accounts.add_account()

    assert result["email"] == EMAIL
    assert result["status"] == "added"
    assert result["requested_scopes"] == NEW_SCOPES
    assert result["granted_scopes"] == granted
    assert result["scopes"] == NEW_SCOPES  # Existing field retains its semantics.
    assert accounts._store_get(EMAIL) == "replacement-refresh"
    assert accounts.list_accounts() == [EMAIL]
    assert EMAIL not in accounts._creds_cache


def test_missing_replacement_refresh_token_preserves_saved_login_cache_and_index(
    monkeypatch
):
    accounts._store_set(EMAIL, "working-refresh-token")
    accounts._save_index([EMAIL])
    cached = object()
    accounts._creds_cache[EMAIL] = cached
    fake_consent(monkeypatch, refresh_token=None, granted=NEW_SCOPES)

    with pytest.raises(accounts.AccountError, match="refresh_token"):
        accounts.add_account()

    assert accounts._store_get(EMAIL) == "working-refresh-token"
    assert accounts._creds_cache[EMAIL] is cached
    assert accounts.list_accounts() == [EMAIL]


def test_unidentified_reauthorization_preserves_a_working_account(monkeypatch):
    accounts._store_set(EMAIL, "working-refresh-token")
    accounts._save_index([EMAIL])
    cached = object()
    accounts._creds_cache[EMAIL] = cached
    fake_consent(monkeypatch, granted=NEW_SCOPES, email="")

    with pytest.raises(accounts.AccountError, match="email"):
        accounts.add_account()

    assert accounts._store_get(EMAIL) == "working-refresh-token"
    assert accounts._creds_cache[EMAIL] is cached
    assert accounts.list_accounts() == [EMAIL]
