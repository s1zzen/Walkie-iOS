import enum
import logging
import time
import typing as t

import httpx
import jwt

logger = logging.getLogger(__name__)

APNS_HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
# Токен провайдера APNs живет до часа; обновляем заранее.
PROVIDER_TOKEN_TTL_S = 50 * 60
GONE_REASONS = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


class PushResult(enum.StrEnum):
    SENT = "sent"
    FAILED = "failed"
    # Токен устройства больше не действует: устройство удаляется.
    GONE = "gone"


class Pusher(t.Protocol):
    async def send(
        self, apns_token: str, environment: str, title: str, body: str | None, data: dict[str, str]
    ) -> PushResult: ...


class ApnsPusher:
    """APNs по HTTP/2 с токеном провайдера (ES256: key id, team id, ключ .p8)."""

    def __init__(self, key_id: str, team_id: str, private_key: str, topic: str) -> None:
        self._key_id = key_id
        self._team_id = team_id
        self._private_key = private_key
        self._topic = topic
        self._token = ""
        self._token_at = 0.0

    async def send(
        self, apns_token: str, environment: str, title: str, body: str | None, data: dict[str, str]
    ) -> PushResult:
        alert = {"title": title, "body": body} if body else {"title": title}
        headers = {
            "authorization": f"bearer {self._provider_token()}",
            "apns-topic": self._topic,
            "apns-push-type": "alert",
        }
        try:
            async with httpx.AsyncClient(http2=True, timeout=10) as client:
                response = await client.post(
                    f"{APNS_HOSTS[environment]}/3/device/{apns_token}",
                    json={"aps": {"alert": alert, "sound": "default"}, **data},
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            logger.warning("apns request failed: %s", exc)
            return PushResult.FAILED
        if response.status_code == 200:
            return PushResult.SENT
        reason = response.json().get("reason", "") if response.content else ""
        logger.warning("apns rejected: %s %s", response.status_code, reason)
        return PushResult.GONE if response.status_code == 410 or reason in GONE_REASONS else PushResult.FAILED

    def _provider_token(self) -> str:
        now = time.time()
        if not self._token or now - self._token_at > PROVIDER_TOKEN_TTL_S:
            self._token = jwt.encode(
                {"iss": self._team_id, "iat": int(now)},
                self._private_key,
                algorithm="ES256",
                headers={"kid": self._key_id},
            )
            self._token_at = now
        return self._token


class LogPusher:
    """Fake: push только в лог."""

    async def send(
        self, apns_token: str, environment: str, title: str, body: str | None, data: dict[str, str]
    ) -> PushResult:
        logger.info("push to=%s env=%s title=%s body=%s data=%s", apns_token, environment, title, body, data)
        return PushResult.SENT
