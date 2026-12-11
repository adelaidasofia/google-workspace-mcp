# Setup — Google Workspace MCP

Two ways in:

- **Your own client (solo)** — you create your own Google Cloud project and OAuth app. **This is the path for anyone using this MCP on their own — no one needs to hand you anything.** Follow §0–§8 below. ~45–60 minutes once; every account you add after takes ~90 seconds.
- **Shared client (team / cohort)** — *only* if your program or admin already created the OAuth app and handed you a `client_secret.json`. You skip Google Cloud Console entirely: jump down to [Shared-client mode](#shared-client-mode-the-2-minute-path). ~2 minutes.

## 0. What you need (solo path)

- A Google account that can create Google Cloud projects (personal gmail works fine; no Workspace required to create the project).
- macOS, Windows or Linux. Tokens go in the OS credential store: Keychain
  on macOS, Credential Manager on Windows, Secret Service on Linux.

## 1. Create a Google Cloud project

1. Open https://console.cloud.google.com/projectcreate
2. Project name: `google-workspace-mcp` (or whatever). Location: No organization.
3. Click **Create**. Wait ~30 seconds for the project to spin up.
4. Make sure the new project is selected in the top-left dropdown.

## 2. Enable the APIs

Open each link, confirm the right project is selected, click **Enable**:

- Gmail API: https://console.cloud.google.com/apis/library/gmail.googleapis.com
- Google Calendar API: https://console.cloud.google.com/apis/library/calendar-json.googleapis.com
- Google Drive API: https://console.cloud.google.com/apis/library/drive.googleapis.com
- Google Docs API: https://console.cloud.google.com/apis/library/docs.googleapis.com
- Google Sheets API: https://console.cloud.google.com/apis/library/sheets.googleapis.com

## 3. Google Auth Platform (the consent screen)

https://console.cloud.google.com/auth/overview

Google moved the consent screen into **Google Auth Platform**, which has separate **Branding**, **Audience**, **Data Access** and **Clients** pages.

1. **Get started** (shown the first time only): App name `Google Workspace MCP`, user support email = yours, Audience **External** (Internal needs a Google Workspace or Cloud Identity organization), contact email = yours, agree to the policy, **Create**.
2. **Audience** → **Publish app** and confirm, so the publishing status reads **In production**. In **Testing**, Google expires refresh tokens for external users 7 days after they are issued, which means re-running `gws_account_add` every week. Publishing needs no verification: any Google account can authorize after a one-time "Google hasn't verified this app" click-through. Verification only removes that warning and the cap of about 100 total users on unverified apps. Reversible with **Back to testing**. Once published, anyone who has your Client ID and secret can open a sign-in screen for your app, so keep both private.
   - Want a fixed allowlist instead? Stay in Testing and add every email you plan to authorize under **Audience → Test users**. Anyone not listed gets "Access blocked", and tokens still expire weekly.
3. **Data Access** → **Add or remove scopes**. In the box for adding scopes manually, paste these lines (the full URLs, not the shortened `.../auth/...` form the picker displays), then **Add to table**, **Update** and **Save**:

   ```text
   https://www.googleapis.com/auth/gmail.modify
   https://www.googleapis.com/auth/calendar.readonly
   https://www.googleapis.com/auth/calendar.events
   https://www.googleapis.com/auth/drive
   https://www.googleapis.com/auth/userinfo.email
   ```

These are this version's new-consent scopes. Gmail modify also covers sending,
drafts and alias listing. Drive covers Docs/Sheets editing and management of
existing files. Calendar uses read access plus event editing, without calendar
administration.

For a shared Google app, coordinate declared-scope changes with its owner.
Other installations may still request the older scope list. Updating one copy
does not update those copies or revoke their existing grants.

## 4. Create an OAuth client ID

https://console.cloud.google.com/auth/clients

1. Click **Create client**.
2. Application type: **Desktop app**.
3. Name: `google-workspace-mcp-desktop`.
4. Click **Create**. A dialog shows the client ID + secret — copy **both** now, Google no longer offers a JSON download or a way to view the secret again later (if you lose it, click **Add secret** on the client's detail page to mint a new one).

## 5. Hand the client to the server

Two ways. **Env vars are the shorter path and need no file at all** — the same shape [microsoft-365-mcp](https://github.com/adelaidasofia/microsoft-365-mcp) uses for `M365_CLIENT_ID`.

**Option A — env vars (recommended).** Register the server with both values inline; nothing lands on disk:

```bash
claude mcp add google-workspace -s user \
  -e GWS_CLIENT_ID=YOUR_CLIENT_ID.apps.googleusercontent.com \
  -e GWS_CLIENT_SECRET=YOUR_CLIENT_SECRET \
  -- /path/to/google-workspace-mcp/.venv/bin/python /path/to/google-workspace-mcp/server.py
```

`GWS_CLIENT_ID` and `GWS_CLIENT_SECRET` must be set **together**. Setting one alone is a hard error rather than a silent fall-back to the file, so a typo surfaces immediately instead of authorizing against the wrong client.

**Option B — credential file.** Create `client_secret.json` next to `server.py` (env vars, when set, win over it):

```json
{
  "installed": {
    "client_id": "YOUR_CLIENT_ID.apps.googleusercontent.com",
    "client_secret": "YOUR_CLIENT_SECRET",
    "redirect_uris": ["http://localhost"],
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token"
  }
}
```

Must be named exactly `client_secret.json`. The `.gitignore` keeps it out of any repo.

For a Desktop OAuth client the `client_secret` is a public-client identifier, not a confidential user secret: it cannot be kept secret on an end user's machine and Google treats it that way. Either option carries the same exposure.

## 6. Authorize each real mailbox

In Claude Code (in this vault), run:

```
/mcp
```

Confirm `google-workspace` appears. Then, in a message:

> Call gws_account_add

A browser window opens. Sign in with the first account (e.g. `you@yourcompany.com`), grant all requested scopes, wait for the "authentication flow complete" page, come back to Claude. If Google first shows "Google hasn't verified this app", that is expected for an app you created yourself, so choose **Advanced → Go to _(app name)_ (unsafe)**, and never do that for an app you did not create.

The result keeps the legacy `scopes` field for requested scopes and adds
`requested_scopes` and `granted_scopes`. The latter contains Google's reported
grant, or `null` when a separate grant list was not reported. A partial or
unreported grant is not proof that every tool is authorized.

Repeat for each real mailbox you want connected:

```
Call gws_account_add again
```

Sign in with the next account.

**Which accounts to OAuth**: only the mailboxes where mail actually lands. Aliases do not need their own OAuth.

| Address type | OAuth it? |
|---|---|
| Real mailbox (Workspace or Gmail) | Yes |
| Alias / routing address that forwards to a real mailbox | **No** — OAuth the real mailbox instead. Use the alias as a Send-As identity in Gmail settings. |
| Shared mailbox you don't own / control | **No** — only OAuth if you have explicit full access. |

## 6b. Existing accounts and scope changes

Existing refresh tokens keep their existing grants; this version does not ask
a refresh request to acquire the new consent list. An update does not itself
narrow or revoke an old grant.

If an account needs a permission it has not granted, call `gws_account_add`
and sign in again with that same account. Refresh cannot add a permission.
If Google returns no replacement refresh token, the saved connection is kept.

Do not revoke a shared project's access as routine upgrade cleanup. Google
revocation can invalidate the user's grants for other clients in that project
too. Coordinate any such step with the app owner. See [Google's revocation
documentation](https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke).

## 7. Set a default account (optional)

The first authorized account becomes default automatically. To override,
set `GWS_DEFAULT_ACCOUNT` — in `~/.zshrc` on macOS:

```bash
export GWS_DEFAULT_ACCOUNT="you@yourcompany.com"
```

On Windows, set it for your user so every Claude Code session sees it:

```powershell
[Environment]::SetEnvironmentVariable('GWS_DEFAULT_ACCOUNT', 'you@yourcompany.com', 'User')
```

Either way it can also go on the register line as another `-e` pair, which
is the one place that works identically on every platform.

Every `gmail_*` and `cal_*` tool takes an optional `account` param that overrides this.

### Time zone

Calendar times you write without a UTC offset — `2026-08-18T09:00:00`, and the
`today` / `tomorrow` shortcuts — mean that time **where you are**. Your zone is
read from the machine — `TZ`, then `/etc/localtime` on macOS and Linux, then
`tzlocal` (which is how Windows answers, since it has no `/etc/localtime` and
names its zones `SA Western Standard Time` rather than `America/Bogota`). Most
people set nothing.

Override it when the machine is wrong, or when it will not say (some containers
and corporate images), in which case it falls back to UTC:

```bash
export GWS_TIME_ZONE="America/Caracas"
```

```powershell
[Environment]::SetEnvironmentVariable('GWS_TIME_ZONE', 'America/Caracas', 'User')
```

Use an [IANA name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones),
not an abbreviation or an offset. `cal_create_event`, `cal_update_event`,
`cal_list_events` and `cal_freebusy` each take a `time_zone` param for a
one-off. A time you write *with* an offset (`2026-08-18T09:00:00-04:00`) is
taken exactly as given and ignores all of this.

## 8. Verify

```
Call gws_account_list
```

Should return `{"accounts": ["you@yourcompany.com", "you@gmail.com"], "default": "you@yourcompany.com", "count": 2}`.

Then:

```
Call gmail_search with query "is:unread" and limit 5
```

Should return up to 5 compact message summaries.

---

## Shared-client mode (the 2-minute path)

Your team or program already created one OAuth app and will send you its `client_secret.json`. You do **not** touch Google Cloud Console. Three steps:

**What you need**

- The client ID + secret your program/admin sends you (over the private channel they specify — a group chat or DM, never a public link).
- macOS, Windows or Linux (tokens live in the OS credential store by default).

**1. Hand the client to the server**

Easiest: skip the file entirely and pass the pair on the register line (§5 Option A):

```bash
claude mcp add google-workspace -s user \
  -e GWS_CLIENT_ID=... \
  -e GWS_CLIENT_SECRET=... \
  -- /path/to/google-workspace-mcp/.venv/bin/python \
     /path/to/google-workspace-mcp/server.py
```

On Windows the venv interpreter is `.venv\Scripts\python.exe`, and this has
to be run from PowerShell rather than Git Bash — PowerShell drops a bare `--`
when it calls the `claude.ps1` shim, so the separator never reaches Claude
Code and the server command is registered wrong. `install.ps1` handles all of
that; this is the manual equivalent:

```powershell
claude.cmd mcp add google-workspace -s user `
  -e GWS_CLIENT_ID=... `
  -e GWS_CLIENT_SECRET=... `
  -- C:\path\to\google-workspace-mcp\.venv\Scripts\python.exe `
     C:\path\to\google-workspace-mcp\server.py
```

If your program sends a `client_secret.json` file instead, it must land **next to `server.py`** — that is the only place the server looks (`BASE_DIR` in `accounts.py`), whatever path the repo is checked out at:

```bash
mv ~/Downloads/client_secret*.json /path/to/google-workspace-mcp/client_secret.json
```

Must be named exactly `client_secret.json`. The `.gitignore` keeps it out of any repo.

**2. Authorize your own account**

In Claude Code, run `/mcp` and confirm `google-workspace` is listed. Then, in a message:

> Call gws_account_add

A browser opens. Sign in with **your** Google account and grant every scope.

**3. Clear the "Google hasn't verified this app" screen**

Google shows an "unverified app" warning on first sign-in because the shared app has not been through Google's verification. This is expected — it is your program's own app, not a third party.

- **Corporate Google account:** the warning disappears once your IT admin marks the app's **Client ID** as *Trusted* — that is the one pre-workshop request IT needs, and the program sends you the exact Client ID to hand them. If IT just approved it, give it ~15 minutes to propagate, then retry.
- **Personal Gmail:** click **Advanced → Go to _(app name)_ (unsafe)** and continue. "Unverified" here only means Google has not verified the app; you are authorizing your own account into your program's own app.

Done — go to [§7](#7-set-a-default-account-optional) and [§8](#8-verify) above to set a default and confirm it works. You never needed §1–§6.

> **"Access blocked: … has not completed verification"** with no Advanced link → the app is still in **Testing** mode and your email is not on its test-user list. Ask your program/admin to either add you, or move the app's publishing status to **In production** (Google Cloud Console → Google Auth Platform → Audience → **Publish app**) — that drops the test-user list entirely, works for any Google account, and removes the 7-day refresh-token expiry Testing mode carries. Confirmed working: a non-test-user account can complete consent and use every scope, including Gmail and Drive, on an unverified production app (only the "Advanced → Continue" click changes, not the outcome). Reversible via "Back to testing" if you'd rather not.

**Why sharing one `client_secret.json` is safe.** For a Desktop OAuth client the `client_secret` is a public-client identifier, not a confidential user secret — it cannot be kept secret on an end-user's machine, and Google treats it that way. Every member authorizes only their own Google account and gets their own refresh token stored locally; the shared client never grants cross-account access. Keep the file to your team's private channel regardless.

### Running the shared client for a team (admin)

One person creates the app once, then everyone else uses shared-client mode above:

1. Do §1–§4 above (create project, enable APIs, consent screen, Desktop client). At §3 step 2, publish the app, or take its allowlist option if you want Testing (next point).
2. For a small, fixed group, **Testing** mode works: keep the app in Testing and add every member's email under **Audience → Test users** (§3 step 2's allowlist option), up to 100. Test users apply only while the app is in Testing. Members who are not listed get "Access blocked".
3. For an open or growing group (a public repo, a cohort with late signups, strangers you don't want to track by email), skip the test-user list — **publish the app** instead (Google Auth Platform → Audience → **Publish app**). Any Google account can then authorize with no roster to maintain and no 100-user cap on who's authorized (Google does cap unverified apps around 100 *total* grantees — verify if you expect to exceed that). The one-time "Google hasn't verified this app" click-through is unchanged either way.
4. Distribute the credential file (see §4/§5 — Google removed client-secret download; you may need to reconstruct the JSON) to members over a private channel, and send the **Client ID** alongside it — corporate members forward that Client ID to their IT to mark *Trusted*. IT-Trust matters independent of Testing vs. production: it's what gets your app past a locked-down org's third-party-app policy, not what removes the unverified warning.

## Troubleshooting

**"No refresh token for X"** — no usable refresh token is stored for this account. Run `gws_account_add` for the same account. If Google returns no replacement, this version preserves any existing saved connection. Consult the shared app's owner before revoking access; revocation can affect its other clients too (§6b).

**"Access blocked: Google Workspace MCP has not completed verification"** — the email you're signing in with is not on the test-users list (§3 step 2). Add it and retry, or publish the app.

**"Invalid scope" on OAuth** — the scopes listed in §3 step 3 don't match what `accounts.py` requests. Re-check the consent screen scopes.

**Keychain password prompts every tool call** — macOS anchors an "Always Allow" grant to a stable code signature. On an ad-hoc-signed Python (e.g. a `uv`-managed interpreter — `codesign -dv` shows `Signature=adhoc`, no Team ID) the grant can't persist, so keychain reads re-prompt. Credential caching already cuts this to at most one prompt per account per server start (instead of one per call).

*(This whole section is macOS-only. Windows Credential Manager and Linux's Secret Service do not prompt per app, so there is nothing to work around there — stay on the default keyring backend.)*

**Definitive fix — skip the Keychain.** Set `GWS_TOKEN_FILE`, or just create `tokens.json` next to `accounts.py`, to store tokens in an owner-only JSON file instead of the OS keyring. A file has no per-app ACL or partition-list machinery, so no process ever prompts. Migrate existing tokens once:

```bash
cd /path/to/google-workspace-mcp   # the dir holding accounts.py
python3 - <<'PY'
import json, subprocess, pathlib
SVC = "google-workspace-mcp"
out = {}
for e in json.loads(pathlib.Path("accounts_index.json").read_text()):
    tok = subprocess.run(["security","find-generic-password","-s",SVC,"-a",e,"-w"],
                         capture_output=True, text=True).stdout.strip()
    if tok:
        out[e] = tok
p = pathlib.Path("tokens.json"); p.write_text(json.dumps(out, indent=2)); p.chmod(0o600)
print(f"migrated {len(out)} token(s)")
PY
# then remove the now-unused keychain items (optional, stops residual prompts)
for e in $(python3 -c 'import json;print(" ".join(json.load(open("accounts_index.json"))))'); do
  security delete-generic-password -s google-workspace-mcp -a "$e" >/dev/null 2>&1
done
```

`tokens.json` is gitignored; keep it chmod 600 (readable only by your user — same practical exposure as an allow-all keychain item, minus the prompts). On Windows `chmod` cannot express that — it only flips the read-only attribute — so the server restricts the file with an owner-only ACL (`icacls /inheritance:r`) after every write. A filesystem with no ACLs at all (a FAT stick, some network shares) cannot be restricted either way, which is a reason to leave `GWS_TOKEN_FILE` unset on Windows and stay on Credential Manager.

**Keychain-stays alternative** — re-store a token allow-all: `security add-generic-password -s google-workspace-mcp -a you@example.com -w "$TOKEN" -A`. Note `-A` sets the app ACL but *not* the partition list, so on some macOS versions an ad-hoc binary can still prompt on first access per process — the file backend avoids that entirely. The Keychain Access GUI route ("allow `python3` / `fastmcp`") only sticks for a stably-signed Python.

**Sending from an alias fails with 400** — the alias isn't configured in Gmail's "Send mail as" settings for the authenticated mailbox. Open https://mail.google.com/mail/u/0/#settings/accounts and add it, or use `gmail_sendas_list` to see what's currently allowed.
