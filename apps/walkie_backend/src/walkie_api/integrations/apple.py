import time
import typing as t

import httpx
import jwt
from pydantic import BaseModel, StrictBool, StrictStr

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_KEYS_URL = "https://appleid.apple.com/auth/keys"
KEYS_TTL_S = 3600
FAKE_PREFIX = "fake-apple:"


class AppleIdentity(BaseModel):
    sub: StrictStr
    email: StrictStr | None = None
    email_verified: StrictBool = False
    private_relay: StrictBool = False


class AppleTokenInvalid(Exception):
    pass


class AppleVerifier(t.Protocol):
    async def verify(self, identity_token: str) -> AppleIdentity: ...


class JwksAppleVerifier:
    """Проверка identityToken по ключам Apple: подпись RS256, iss, aud, срок."""

    def __init__(self, audiences: list[str]) -> None:
        self._audiences = audiences
        self._keys: jwt.PyJWKSet | None = None
        self._fetched_at = 0.0

    async def verify(self, identity_token: str) -> AppleIdentity:
        try:
            kid = jwt.get_unverified_header(identity_token).get("kid")
            key = (await self._key_set())[str(kid)]
            claims = jwt.decode(
                identity_token, key.key, algorithms=["RS256"], audience=self._audiences, issuer=APPLE_ISSUER
            )
        except (jwt.PyJWTError, KeyError, httpx.HTTPError) as exc:
            raise AppleTokenInvalid(str(exc)) from exc
        return AppleIdentity(
            sub=str(claims["sub"]),
            email=claims.get("email"),
            email_verified=_flag(claims.get("email_verified")),
            private_relay=_flag(claims.get("is_private_email")),
        )

    async def _key_set(self) -> jwt.PyJWKSet:
        if self._keys is None or time.monotonic() - self._fetched_at > KEYS_TTL_S:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(APPLE_KEYS_URL)
                response.raise_for_status()
            self._keys = jwt.PyJWKSet.from_dict(response.json())
            self._fetched_at = time.monotonic()
        return self._keys


class FakeAppleVerifier:
    """Для разработки и e2e: токен "fake-apple:<sub>[:<email>[:private]]", адрес считается подтвержденным."""

    async def verify(self, identity_token: str) -> AppleIdentity:
        if not identity_token.startswith(FAKE_PREFIX):
            raise AppleTokenInvalid("not a fake token")
        parts = identity_token.removeprefix(FAKE_PREFIX).split(":")
        if not parts[0]:
            raise AppleTokenInvalid("empty sub")
        email = parts[1] if len(parts) > 1 and parts[1] else None
        return AppleIdentity(
            sub=parts[0],
            email=email,
            email_verified=email is not None,
            private_relay=len(parts) > 2 and parts[2] == "private",
        )


def _flag(value: str | bool | None) -> bool:
    # Apple отдает булевы клеймы то строкой "true", то булевым значением.
    return value is True or value == "true"
