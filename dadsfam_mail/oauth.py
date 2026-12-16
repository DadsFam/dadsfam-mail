"""Browser sign-in (OAuth 2.0 with PKCE) for Microsoft and Google mail.

The app opens the normal sign-in page in your browser, catches the answer on
a one-time local address, and keeps only the long-lived token in the keyring.
It uses your own app registration (client ID), so no third party is involved.
"""
import base64
import hashlib
import http.server
import json
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request

from . import keyring

MICROSOFT = {
    "auth": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
    "scope": "https://outlook.office.com/IMAP.AccessAsUser.All "
             "https://outlook.office.com/SMTP.Send offline_access",
    "redirect_host": "localhost",
}
GOOGLE = {
    "auth": "https://accounts.google.com/o/oauth2/v2/auth",
    "token": "https://oauth2.googleapis.com/token",
    "scope": "https://mail.google.com/",
    "redirect_host": "127.0.0.1",
}

DONE_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>DadsFam Mail</title>
<style>body{margin:0;height:100vh;display:grid;place-items:center;font-family:Cantarell,Inter,sans-serif;
background:linear-gradient(135deg,#1c71d8,#9141ac);color:#fff}div{text-align:center}
h1{font-size:2.2em;margin:0 0 .3em}</style></head><body><div><h1>%s</h1><p>%s</p></div></body></html>"""


class OAuthError(Exception):
    pass


class OAuthStopped(OAuthError):
    pass


class OAuthOffline(OAuthError):
    """The sign-in server couldn't be reached. Nothing is wrong with the sign-in itself."""


def _provider(kind):
    return MICROSOFT if kind == "oauth-microsoft" else GOOGLE


def _client(kind, config):
    if kind == "oauth-microsoft":
        cid = (config.get("microsoft_client_id") or "").strip()
        if not cid:
            raise OAuthError("Microsoft sign-in isn't set up yet. Add your Microsoft app ID in "
                             "Preferences → Sign-in apps.")
        return cid, None
    cid = (config.get("google_client_id") or "").strip()
    sec = google_secret(config)
    if not cid:
        raise OAuthError("Google sign-in isn't set up yet. Add your Google client ID in "
                         "Preferences → Sign-in apps, or use an app password instead.")
    return cid, sec or None


def google_secret(config):
    """The Google client secret lives in the keyring. Older versions kept it in the settings file:
    move it over the first time."""
    old = (config.get("google_client_secret") or "").strip()
    if old:
        try:
            keyring.store("app", "google-client-secret", old, "DadsFam Mail: Google sign-in app")
            config.set("google_client_secret", "")
        except keyring.KeyringError:
            return old
        return old
    try:
        return (keyring.lookup("app", "google-client-secret") or "").strip()
    except keyring.KeyringError:
        return ""


def set_google_app(config, client_id, secret):
    config.set("google_client_id", (client_id or "").strip())
    secret = (secret or "").strip()
    if secret:
        keyring.store("app", "google-client-secret", secret, "DadsFam Mail: Google sign-in app")
        config.set("google_client_secret", "")


def _post(url, fields):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code >= 500 or e.code == 429:
            raise OAuthOffline(f"The sign-in server is busy right now ({e.code}).") from e
        try:
            body = json.loads(e.read())
            msg = body.get("error_description") or body.get("error") or str(e)
        except Exception:
            msg = str(e)
        raise OAuthError(msg.split("\r\n")[0]) from e
    except OSError as e:
        raise OAuthOffline(f"Couldn't reach the sign-in server: {e}") from e


def interactive_sign_in(kind, config, login_hint, open_uri, timeout=300, stop=None):
    """Runs in a worker thread. open_uri(url) must open the browser. stop: an Event that ends the waiting.
    Returns (refresh_token, access_token, expires_at)."""
    prov = _provider(kind)
    client_id, client_secret = _client(kind, config)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    result = {}
    got = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [None])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            if "code" in q:
                result["code"] = q["code"][0]
                page = DONE_PAGE % ("You're signed in", "You can close this tab and go back to DadsFam Mail.")
            else:
                result["error"] = (q.get("error_description") or q.get("error") or ["Sign-in was cancelled"])[0]
                page = DONE_PAGE % ("Sign-in didn't finish", "Go back to DadsFam Mail and try again.")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode())
            got.set()

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    servers = [server]
    if prov["redirect_host"] == "localhost":
        # Browsers may try ::1 first for "localhost"; listen there too.
        try:
            class V6(http.server.HTTPServer):
                address_family = socket.AF_INET6
            servers.append(V6(("::1", port), Handler))
        except OSError:
            pass
    for s in servers:
        s.timeout = 1
        threading.Thread(target=lambda s=s: _serve_until(s, got, timeout), daemon=True).start()
    redirect = f"http://{prov['redirect_host']}:{port}"
    params = {"client_id": client_id, "response_type": "code", "redirect_uri": redirect,
              "scope": prov["scope"], "state": state, "code_challenge": challenge,
              "code_challenge_method": "S256"}
    if login_hint:
        params["login_hint"] = login_hint
    if kind == "oauth-google":
        params.update(access_type="offline", prompt="consent")
    else:
        params["prompt"] = "select_account"
    open_uri(prov["auth"] + "?" + urllib.parse.urlencode(params))
    end = time.time() + timeout
    while not got.wait(0.25) and time.time() < end and not (stop is not None and stop.is_set()):
        pass
    got.set()
    for s in servers:
        s.server_close()
    if stop is not None and stop.is_set():
        raise OAuthStopped("You stopped the sign-in.")
    if "error" in result:
        raise OAuthError(result["error"])
    if "code" not in result:
        raise OAuthError("Sign-in timed out. Please try again.")
    fields = {"client_id": client_id, "grant_type": "authorization_code", "code": result["code"],
              "redirect_uri": redirect, "code_verifier": verifier}
    if client_secret:
        fields["client_secret"] = client_secret
    tok = _post(prov["token"], fields)
    if "refresh_token" not in tok:
        raise OAuthError("The sign-in didn't give a lasting token. Please try again.")
    return tok["refresh_token"], tok["access_token"], time.time() + int(tok.get("expires_in", 3600)) - 60


def _serve_until(server, event, timeout):
    end = time.time() + timeout
    while not event.is_set() and time.time() < end:
        try:
            server.handle_request()
        except Exception:
            break


_cache = {}
_cache_lock = threading.Lock()


def remember(account_id, refresh_token, access_token, expires_at, label):
    keyring.store(account_id, "refresh-token", refresh_token, label)
    with _cache_lock:
        _cache[account_id] = (access_token, expires_at)


def access_token(account, config):
    with _cache_lock:
        cached = _cache.get(account.id)
    if cached and cached[1] > time.time():
        return cached[0]
    refresh = keyring.lookup(account.id, "refresh-token")
    if not refresh:
        raise OAuthError("This mailbox needs you to sign in again.")
    prov = _provider(account.auth)
    client_id, client_secret = _client(account.auth, config)
    fields = {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": refresh,
              "scope": prov["scope"]}
    if client_secret:
        fields["client_secret"] = client_secret
    try:
        tok = _post(prov["token"], fields)
    except OAuthError as e:
        low = str(e).lower()
        if "invalid_grant" in low or "expired" in low or "revoked" in low:
            hint = (" Google does this every 7 days while your Google sign-in app is still in Testing; "
                    "publish it in Google Cloud to stop that.") if account.auth == "oauth-google" else ""
            raise OAuthError("This mailbox needs you to sign in again. Open its settings and press Sign in." + hint) from e
        raise
    if tok.get("refresh_token") and tok["refresh_token"] != refresh:
        keyring.store(account.id, "refresh-token", tok["refresh_token"], f"DadsFam Mail: {account.email}")
    expires = time.time() + int(tok.get("expires_in", 3600)) - 60
    with _cache_lock:
        _cache[account.id] = (tok["access_token"], expires)
    return tok["access_token"]


def forget(account_id):
    with _cache_lock:
        _cache.pop(account_id, None)


def xoauth2_string(user, token):
    return f"user={user}\x01auth=Bearer {token}\x01\x01"
