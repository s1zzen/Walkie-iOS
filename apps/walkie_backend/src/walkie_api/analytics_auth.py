"""Доступ к аналитике для двух исследователей. Отдельный процесс, без БД и токенов мобильного API."""

import base64
import hashlib
import html
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

import httpx
import jwt
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

ORIGIN = "https://walkie.example.org"
LOGIN = "/analytics/login"
PANEL = "/analytics/"
APPLE = "https://appleid.apple.com"
DB = Path("/state/access.sqlite3")
INVITES = Path("/run/secrets/invites.json")
TEMPLATE = Path(__file__).with_name("analytics_login.html")
CSRF = "__Host-walkie-csrf"
FLOW = "__Host-walkie-apple"
SESSION = "__Host-walkie-analytics"
FLOW_TTL = 600
SESSION_TTL = 12 * 3600


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(DB)) as db, db:
        yield db


@asynccontextmanager
async def _lifespan(service: FastAPI) -> AsyncIterator[None]:
    client_id = os.environ.get("WALKIE_ANALYTICS_CLIENT_ID", "").strip()
    service.state.client_id = client_id
    if client_id:
        invites = json.loads(INVITES.read_text())
        if (
            not isinstance(invites, dict)
            or set(invites) != {"sergey", "andrey"}
            or any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in invites.values())
            or len(set(invites.values())) != 2
        ):
            raise RuntimeError("Некорректная конфигурация приглашений")
        service.state.invites = {digest: name for name, digest in invites.items()}
        with _db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS members (
                    name TEXT PRIMARY KEY, subject TEXT NOT NULL UNIQUE, invite TEXT NOT NULL UNIQUE
                );
                CREATE TABLE IF NOT EXISTS pending (
                    flow TEXT PRIMARY KEY, nonce TEXT NOT NULL, invite TEXT NOT NULL, expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, name TEXT NOT NULL, expires INTEGER NOT NULL
                );
            """)
    yield


app = FastAPI(lifespan=_lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)


def _page(error: str = "", status: int = 200) -> Response:
    csrf = secrets.token_urlsafe(32)
    markup = TEMPLATE.read_text().replace("PLACEHOLDER_ERROR", html.escape(error)).replace("PLACEHOLDER_CSRF", csrf)
    response = HTMLResponse(markup, status_code=status)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self' https://appleid.apple.com"
    )
    response.set_cookie(CSRF, csrf, secure=True, httponly=True, samesite="strict", max_age=FLOW_TTL)
    return response


async def _form(request: Request) -> dict[str, str]:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        return {}
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 16384:
            return {}
        body.extend(chunk)
    try:
        pairs = parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=12, errors="strict")
    except ValueError:
        return {}
    fields = dict(pairs)
    return fields if len(fields) == len(pairs) else {}


async def _subject(token: str, code: str, expected_nonce: str, client_id: str) -> str:
    header = jwt.get_unverified_header(token)
    if header["alg"] != "RS256" or not isinstance(header["kid"], str) or not code:
        raise ValueError
    # Для двух исследователей достаточно одного запроса к Apple на авторизацию, без кеша ключей.
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        keys = await client.get(APPLE + "/auth/keys")
        keys.raise_for_status()
    key = jwt.PyJWKSet.from_dict(keys.json())[header["kid"]]
    claims = jwt.decode(
        token,
        key.key,
        algorithms=["RS256"],
        issuer=APPLE,
        audience=client_id,
        options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce", "c_hash"], "strict_aud": True},
    )
    # OIDC Hybrid Flow, §3.3.2.10. Проверяем код именно из этого ответа Apple.
    code_hash = base64.urlsafe_b64encode(hashlib.sha256(code.encode("ascii")).digest()[:16]).rstrip(b"=")
    if (
        not isinstance(claims["sub"], str)
        or not claims["sub"]
        or not isinstance(claims["nonce"], str)
        or not secrets.compare_digest(_digest(claims["nonce"]), expected_nonce)
        or not isinstance(claims["c_hash"], str)
        or not secrets.compare_digest(claims["c_hash"].encode(), code_hash)
    ):
        raise ValueError
    return _digest(claims["sub"])


def _open_session(subject: str, invite: str) -> str | None:
    """Привязка и первая сессия сохраняются одной транзакцией. Повторный вход идёт по отпечатку sub."""
    token = secrets.token_urlsafe(32)
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT name FROM members WHERE subject=?", (subject,)).fetchone()
        if invite:
            name = app.state.invites.get(invite)
            if not name or row:
                return None
            # Имя, код и учётная запись уникальны даже при одновременных подтверждениях.
            inserted = db.execute(
                "INSERT INTO members(name,subject,invite) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                (name, subject, invite),
            )
            if not inserted.rowcount:
                return None
        elif row:
            name = row[0]
        else:
            return None
        db.execute("DELETE FROM sessions WHERE expires<=?", (int(time.time()),))
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (_digest(token), name, int(time.time()) + SESSION_TTL))
    return token


@app.get("/healthz")
def health() -> Response:
    return Response(status_code=204 if app.state.client_id else 503)


@app.get("/verify")
def verify(request: Request) -> Response:
    token = request.cookies.get(SESSION)
    if token and app.state.client_id:
        with _db() as db:
            found = db.execute(
                "SELECT 1 FROM sessions JOIN members USING(name) WHERE token=? AND expires>?",
                (_digest(token), int(time.time())),
            ).fetchone()
        if found:
            return Response(status_code=204)
    return RedirectResponse(LOGIN, status_code=303)


@app.get(LOGIN)
def login() -> Response:
    if not app.state.client_id:
        return _page("Вход через Apple пока не настроен.", 503)
    return _page()


@app.post("/analytics/start")
async def start(request: Request) -> Response:
    form = await _form(request)
    csrf = request.cookies.get(CSRF, "")
    if (
        not app.state.client_id
        or request.headers.get("origin") != ORIGIN
        or not csrf
        or not secrets.compare_digest(csrf.encode(), form.get("csrf", "").encode())
    ):
        return _page("Обновите страницу входа и повторите попытку.", 403)
    code = form.get("code", "").strip()
    invite = _digest(code) if code else ""
    if invite and invite not in app.state.invites:
        return _page("Проверьте код приглашения.", 403)
    state, nonce, browser = (secrets.token_urlsafe(32) for _ in range(3))
    now = int(time.time())
    # В URL Apple попадёт state, но не второй секрет из cookie браузера.
    # Коду приглашения не доверяем до проверки ответа Apple.
    with _db() as db:
        db.execute("DELETE FROM pending WHERE expires<=?", (now,))
        if db.execute("SELECT count(*) FROM pending").fetchone()[0] >= 512:
            return _page("Слишком много попыток. Попробуйте через несколько минут.", 429)
        db.execute(
            "INSERT INTO pending VALUES (?,?,?,?)",
            (_digest(state + ":" + browser), _digest(nonce), invite, now + FLOW_TTL),
        )
    query = urlencode({
        "client_id": app.state.client_id,
        "redirect_uri": ORIGIN + "/analytics/callback",
        "response_type": "code id_token",
        "response_mode": "form_post",
        "state": state,
        "nonce": nonce,
    })
    response = RedirectResponse(APPLE + "/auth/authorize?" + query, status_code=303)
    response.delete_cookie(CSRF, secure=True, httponly=True, samesite="strict")
    response.set_cookie(FLOW, browser, secure=True, httponly=True, samesite="none", max_age=FLOW_TTL)
    return response


@app.post("/analytics/callback")
async def callback(request: Request) -> Response:
    form = await _form(request)
    browser = request.cookies.get(FLOW, "")
    if not app.state.client_id or not browser or not form.get("state"):
        return _page("Начните вход заново.", 403)
    # Повтор того же form_post невозможен даже при двух одновременных запросах.
    # Потребляется только запрос входа, само приглашение остаётся до успешной привязки.
    with _db() as db:
        flow = db.execute(
            "DELETE FROM pending WHERE flow=? AND expires>? RETURNING nonce,invite",
            (_digest(form["state"] + ":" + browser), int(time.time())),
        ).fetchone()
    if not flow or "error" in form:
        return _page("Вход отменён или срок подтверждения истёк.", 403)
    try:
        subject = await _subject(form["id_token"], form["code"], flow[0], app.state.client_id)
    except httpx.HTTPError:
        return _page("Apple временно недоступна. Повторите вход позже.", 503)
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, OverflowError):
        return _page("Не удалось подтвердить вход через Apple.", 403)
    token = _open_session(subject, flow[1])
    if not token:
        return _page("Доступ закрыт. При первом входе нужен личный код. После привязки оставьте поле пустым.", 403)
    response = RedirectResponse(PANEL, status_code=303)
    response.delete_cookie(FLOW, secure=True, httponly=True, samesite="none")
    response.set_cookie(SESSION, token, secure=True, httponly=True, samesite="lax", max_age=SESSION_TTL)
    return response


@app.post("/analytics/logout")
def logout(request: Request) -> Response:
    if not app.state.client_id or request.headers.get("origin") != ORIGIN:
        return Response(status_code=403)
    with _db() as db:
        db.execute("DELETE FROM sessions WHERE token=?", (_digest(request.cookies.get(SESSION, "")),))
    response = RedirectResponse(LOGIN, status_code=303)
    response.delete_cookie(SESSION, secure=True, httponly=True, samesite="lax")
    return response
