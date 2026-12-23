"""Sign in to the *destination* Google account (the one photos are copied into).

The source account needs no sign-in: its photos come from your Takeout download.
"""

from __future__ import annotations

import json
import os
import threading

import requests
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

SCOPES = [
    "https://www.googleapis.com/auth/photoslibrary.appendonly",
    # Only used to show which account you signed in to, so you don't upload to the wrong one.
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"


class NotLoggedIn(Exception):
    pass


def login(client_secret: str, token_path: str, *, open_browser: bool = True) -> tuple[Credentials, str]:
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(client_secret, SCOPES)
    creds = flow.run_local_server(
        port=0,
        open_browser=open_browser,
        prompt="select_account consent",
        authorization_prompt_message="Open this link and sign in to the DESTINATION account:\n{url}\n",
        success_message="Signed in. You can close this tab and go back to the terminal.",
    )
    email = account_email(creds)
    _save(creds, token_path, email)
    return creds, email


def _save(creds: Credentials, token_path: str, email: str | None = None) -> None:
    data = json.loads(creds.to_json())
    if email:
        data["account_email"] = email
    elif os.path.exists(token_path):
        with open(token_path) as f:
            data["account_email"] = json.load(f).get("account_email")
    fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def load(token_path: str) -> tuple[Credentials, str | None]:
    if not os.path.exists(token_path):
        raise NotLoggedIn("Not signed in. Run: photo-transfer login --client-secret client_secret.json")
    with open(token_path) as f:
        email = json.load(f).get("account_email")
    creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if not creds.valid:
        if not creds.refresh_token:
            raise NotLoggedIn("Sign-in expired. Run login again.")
        creds.refresh(Request())
        _save(creds, token_path)
    return creds, email


def account_email(creds: Credentials) -> str:
    resp = AuthorizedSession(creds).get(USERINFO, timeout=30)
    resp.raise_for_status()
    return resp.json().get("email", "(unknown)")


def session_factory(creds: Credentials):
    """One AuthorizedSession per worker thread (requests sessions aren't meant to be shared)."""
    local = threading.local()
    lock = threading.Lock()

    class _LockedRefreshRequest(Request):
        def __call__(self, *a, **kw):
            with lock:
                return super().__call__(*a, **kw)

    def factory() -> requests.Session:
        s = getattr(local, "session", None)
        if s is None:
            s = local.session = AuthorizedSession(creds, auth_request=_LockedRefreshRequest())
        return s

    return factory
