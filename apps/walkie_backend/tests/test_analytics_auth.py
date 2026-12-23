"""Локальные проверки шлюза. Вместо Apple используется тестовый ключ и подменённый ответ JWKS."""

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from walkie_api import analytics_auth as auth

CLIENT_ID = "dev.walkie.ios.analytics"
ORIGIN = {"Origin": auth.ORIGIN}


class AnalyticsLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.codes = {name: secrets.token_urlsafe(32) for name in ("sergey", "andrey")}
        self.invites = directory / "invites.json"
        self.invites.write_text(json.dumps({name: auth._digest(value) for name, value in self.codes.items()}))
        self.database = directory / "access.sqlite3"
        self.enterContext(patch.multiple(auth, DB=self.database, INVITES=self.invites))
        self.enterContext(patch.dict(os.environ, WALKIE_ANALYTICS_CLIENT_ID=CLIENT_ID))
        await self.enterAsyncContext(auth.app.router.lifespan_context(auth.app))
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=auth.app), base_url=auth.ORIGIN)
        )

    async def begin(self, code: str = "") -> dict[str, str]:
        page = await self.client.get(auth.LOGIN)
        self.assertEqual(page.status_code, 200)
        csrf = page.cookies[auth.CSRF]
        self.assertIn(csrf, page.text)
        self.assertNotIn("PLACEHOLDER_", page.text)
        result = await self.client.post("/analytics/start", data={"code": code, "csrf": csrf}, headers=ORIGIN)
        self.assertEqual(result.status_code, 303)
        self.assertIn("SameSite=none", result.headers["set-cookie"])
        target = urlsplit(result.headers["location"])
        self.assertEqual((target.scheme, target.netloc, target.path), ("https", "appleid.apple.com", "/auth/authorize"))
        query = parse_qs(target.query)
        self.assertEqual(query["client_id"], [CLIENT_ID])
        self.assertEqual(query["response_mode"], ["form_post"])
        self.assertEqual(query["response_type"], ["code id_token"])
        self.assertEqual(query["redirect_uri"], [auth.ORIGIN + "/analytics/callback"])
        if code:
            self.assertNotIn(code, target.query)
        return {"state": query["state"][0], "code": "apple-code", "id_token": "apple-id-token"}

    async def finish(self, flow: dict[str, str], sub: str) -> httpx.Response:
        with patch.object(auth, "_subject", return_value=auth._digest(sub)):
            return await self.client.post("/analytics/callback", data=flow)

    async def test_access_requires_invite_then_same_apple_identity(self) -> None:
        unauthorized = await self.client.get("/verify")
        self.assertEqual(unauthorized.status_code, 303)
        self.assertEqual(unauthorized.headers["location"], auth.LOGIN)
        self.assertEqual((await self.finish(await self.begin(), "outsider")).status_code, 403)
        linked = await self.finish(await self.begin(self.codes["sergey"]), "first-subject")
        self.assertEqual(linked.status_code, 303)
        self.assertEqual(linked.headers["location"], auth.PANEL)
        session = linked.cookies[auth.SESSION]
        self.assertIn("HttpOnly", linked.headers["set-cookie"])
        self.assertIn("Secure", linked.headers["set-cookie"])
        self.assertEqual((await self.client.get("/verify")).status_code, 204)
        self.assertEqual((await self.client.post("/analytics/logout")).status_code, 403)
        self.assertEqual((await self.client.post("/analytics/logout", headers=ORIGIN)).status_code, 303)
        self.client.cookies.set(auth.SESSION, session, domain="walkie.example.org", path="/")
        self.assertEqual((await self.client.get("/verify")).status_code, 303)
        # Перезапуск не должен освобождать использованный код.
        async with auth.app.router.lifespan_context(auth.app):
            self.assertEqual((await self.finish(await self.begin(self.codes["sergey"]), "stranger")).status_code, 403)
            self.assertEqual((await self.finish(await self.begin(), "first-subject")).status_code, 303)
        raw = self.database.read_bytes()
        for value in (self.codes["sergey"], session, "first-subject"):
            self.assertNotIn(value.encode(), raw)

    async def test_distinct_accounts_and_expired_session(self) -> None:
        for name, subject, expected in (("sergey", "one", 303), ("andrey", "one", 403), ("andrey", "two", 303)):
            result = await self.finish(await self.begin(self.codes[name]), subject)
            self.assertEqual(result.status_code, expected)
        with auth._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 2)
            db.execute("UPDATE sessions SET expires=0")
        self.assertEqual((await self.client.get("/verify")).status_code, 303)

    async def test_cross_origin_invalid_csrf_and_invalid_invite(self) -> None:
        token = (await self.client.get(auth.LOGIN)).cookies[auth.CSRF]
        for headers, csrf, code in (({}, token, ""), (ORIGIN, "wrong", ""), (ORIGIN, token, "wrong")):
            result = await self.client.post("/analytics/start", data={"csrf": csrf, "code": code}, headers=headers)
            self.assertEqual(result.status_code, 403)
            token = result.cookies[auth.CSRF]
        with auth._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pending").fetchone()[0], 0)

    async def test_browser_binding_expiry_and_apple_error_leave_invite_free(self) -> None:
        flow = await self.begin(self.codes["andrey"])
        cookie = self.client.cookies[auth.FLOW]
        self.client.cookies.set(auth.FLOW, "other-browser", domain="walkie.example.org", path="/")
        self.assertEqual((await self.finish(flow, "stranger")).status_code, 403)
        self.client.cookies.set(auth.FLOW, cookie, domain="walkie.example.org", path="/")
        with auth._db() as db:
            db.execute("UPDATE pending SET expires=0")
        self.assertEqual((await self.finish(flow, "real")).status_code, 403)
        flow = await self.begin(self.codes["andrey"])
        with patch.object(auth, "_subject", side_effect=jwt.InvalidTokenError):
            denial = await self.client.post("/analytics/callback", data=flow)
            self.assertEqual(denial.status_code, 403)
        self.assertEqual((await self.finish(flow, "real")).status_code, 403)
        self.assertEqual((await self.finish(await self.begin(self.codes["andrey"]), "real")).status_code, 303)

    async def test_failed_session_write_does_not_consume_invite(self) -> None:
        with auth._db() as db:
            db.execute("CREATE TRIGGER broken BEFORE INSERT ON sessions BEGIN SELECT RAISE(FAIL,'unavailable'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            auth._open_session("subject", auth._digest(self.codes["sergey"]))
        with auth._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM members").fetchone()[0], 0)

    def test_simultaneous_first_logins_cannot_share_an_invite(self) -> None:
        invite = auth._digest(self.codes["sergey"])

        def claim(number: int) -> str | None:
            return auth._open_session(auth._digest(str(number)), invite)

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(bool(value) for value in pool.map(claim, range(12))), 1)

    async def test_missing_service_id_blocks_existing_sessions(self) -> None:
        await self.finish(await self.begin(self.codes["andrey"]), "test")
        with patch.dict(os.environ, WALKIE_ANALYTICS_CLIENT_ID=""):
            async with auth.app.router.lifespan_context(auth.app):
                self.assertEqual((await self.client.get("/healthz")).status_code, 503)
                self.assertEqual((await self.client.get(auth.LOGIN)).status_code, 503)
                self.assertEqual((await self.client.get("/verify")).status_code, 303)

    async def test_signed_hybrid_response_requires_apple_issuer_nonce_subject_code_and_audience(self) -> None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        public.update({"alg": "RS256", "kid": "test-key", "use": "sig"})
        reply = httpx.Response(
            200, json={"keys": [public]}, request=httpx.Request("GET", "https://appleid.apple.com/auth/keys")
        )
        self.enterContext(patch.object(httpx.AsyncClient, "get", return_value=reply))
        code = "one-time-authorization-code"
        code_hash = base64.urlsafe_b64encode(hashlib.sha256(code.encode()).digest()[:16]).rstrip(b"=").decode()
        now = int(time.time())
        claims = {
            "iss": auth.APPLE, "aud": CLIENT_ID, "sub": "subject", "exp": now + 90,
            "iat": now, "nonce": "request", "c_hash": code_hash,
        }

        def signed(overrides: dict[str, object]) -> str:
            return jwt.encode({**claims, **overrides}, key, algorithm="RS256", headers={"kid": "test-key"})

        subject = await auth._subject(signed({}), code, auth._digest("request"), CLIENT_ID)
        self.assertEqual(subject, auth._digest("subject"))
        for field, value in (
            ("nonce", "another"), ("c_hash", "wrong"), ("iss", "https://example.com"),
            ("aud", "dev.walkie.ios"), ("sub", ""), ("iat", None), ("exp", now - 60),
        ):
            with self.subTest(field=field), self.assertRaises((ValueError, jwt.PyJWTError)):
                await auth._subject(signed({field: value}), code, auth._digest("request"), CLIENT_ID)
