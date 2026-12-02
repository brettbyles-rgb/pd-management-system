"""Form sign-in for the hosted proof of concept.

Replaces the browser's HTTP basic-auth pop-up with a sign-in page and a
signed, expiring session cookie. The cookie carries no server-side state, so
it survives restarts and works across replicas. Changing the administrator
password (or PD_MANAGEMENT_SESSION_SECRET) signs every session out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

COOKIE = "pd_poc_session"
SESSION_SECONDS = 8 * 3600
LOGIN_PATHS = frozenset({"/login", "/api/login", "/logout"})
_TEMPLATE = Path(__file__).with_name("templates") / "admin_login.html"


def _key(settings, secret: str | None) -> bytes:
    material = secret or f"{settings.admin_username}\x00{settings.admin_password}"
    return hashlib.sha256(b"pd-poc-session\x00" + material.encode("utf-8")).digest()


def _sign(key: bytes, payload: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(key, payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")


def issue_token(settings, secret: str | None = None, now: float | None = None) -> str:
    expires = int((now or time.time()) + SESSION_SECONDS)
    user = base64.urlsafe_b64encode(str(settings.admin_username).encode()).decode().rstrip("=")
    payload = f"{user}.{expires}"
    return f"{payload}.{_sign(_key(settings, secret), payload)}"


def session_user(request: Request, settings, secret: str | None = None) -> str | None:
    token = request.cookies.get(COOKIE, "")
    try:
        user, expires, signature = token.split(".")
        if int(expires) < time.time():
            return None
    except ValueError:
        return None
    if not hmac.compare_digest(signature, _sign(_key(settings, secret), f"{user}.{expires}")):
        return None
    name = base64.urlsafe_b64decode(user + "=" * (-len(user) % 4)).decode("utf-8", "replace")
    return name if hmac.compare_digest(name, str(settings.admin_username)) else None


def safe_next(value: str | None) -> str:
    """Only same-site absolute paths; anything else returns home."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.path in LOGIN_PATHS:
        return "/"
    return value


def login_redirect(request: Request) -> RedirectResponse:
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(safe_next(target), safe='/')}", status_code=303)


def install_hosted_login(app, settings, secret: str | None = None) -> None:
    attempts: dict[str, list[float]] = {}

    @app.get("/login")
    def login_page(request: Request):
        if session_user(request, settings, secret):
            return RedirectResponse(safe_next(request.query_params.get("next")), status_code=303)
        html = _TEMPLATE.read_text(encoding="utf-8").replace("__SETUP__", "false")
        return HTMLResponse(html)

    @app.post("/api/login")
    async def login(request: Request):
        address = request.client.host if request.client else ""
        recent = [t for t in attempts.get(address, []) if t > time.time() - 60]
        if len(recent) >= 5:
            attempts[address] = recent
            return JSONResponse({"error": "Too many attempts. Try again in a minute."}, 429)
        recent.append(time.time())
        attempts[address] = recent
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Enter your username and password."}, 400)
        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        if len(username) > 100 or len(password) > 1024:
            return JSONResponse({"error": "Enter your username and password."}, 400)
        valid = bool(settings.admin_username and settings.admin_password) and (
            hmac.compare_digest(username, settings.admin_username)
            & hmac.compare_digest(password, settings.admin_password)
        )
        if not valid:
            return JSONResponse({"error": "That username or password isn't right. Check both and try again."}, 401)
        attempts.pop(address, None)
        response = JSONResponse({"ok": True, "next": safe_next(str(payload.get("next") or "/"))})
        response.set_cookie(
            COOKIE, issue_token(settings, secret), max_age=SESSION_SECONDS, httponly=True,
            samesite="strict", secure=request.url.scheme == "https", path="/",
        )
        return response

    @app.post("/logout")
    def logout():
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response
