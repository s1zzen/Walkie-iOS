import functools
import pathlib

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from walkie_core.experiment.protocol import Protocol, load_protocol


class Settings(BaseSettings):
    # Значения приходят из env строками, поэтому типы нестрогие: pydantic-settings приводит их сам.

    model_config = SettingsConfigDict(env_prefix="WALKIE_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://walkie:walkie@localhost:5432/walkie"
    jwt_secret: SecretStr = SecretStr("dev-secret-change-me-in-production-32b")
    access_ttl_s: int = 900
    refresh_ttl_s: int = 60 * 24 * 3600
    protocol_path: pathlib.Path = pathlib.Path("protocol.yaml")
    openapi_path: pathlib.Path = pathlib.Path("openapi.yml")
    social_enabled: bool = False
    # Внешние сервисы на fake-реализациях: разработка и e2e без ключей.
    # В fake-режиме код из письма всегда fake_email_code, письма пишутся в лог.
    fakes: bool = True
    fake_email_code: str = "123456"
    # Отдельные fake-интеграции при fakes=false, пока нет ключей: apple, mail, geo, weather, catalog, router, llm, push.
    fake_integrations: list[str] = []

    # Sign in with Apple: допустимые aud (bundle id приложения).
    apple_audiences: list[str] = ["app.walkie.ios"]
    # Универсальные ссылки: домен страниц S-44 и apple-app-site-association (appID = team id + bundle id).
    public_base_url: str = "https://walkie.app"
    apple_team_id: str = ""
    app_bundle_id: str = "app.walkie.ios"
    # Публичная ссылка TestFlight для кнопки "Установить" на S-44; пустая – кнопки нет.
    testflight_url: str = ""
    # APNs: ключ .p8 из Apple Developer (Keys), team id – общий с apple_team_id, topic – app_bundle_id.
    apns_key_id: str = ""
    apns_private_key: SecretStr = SecretStr("")

    # Почта: Gmail SMTP с паролем приложения.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    mail_from: str = ""

    # Яндекс: Геосаджест и Геокодер для S-13 и S-14.
    yandex_geosuggest_key: SecretStr = SecretStr("")
    yandex_geocoder_key: SecretStr = SecretStr("")
    # Свой OSRM: пешая геометрия отрезков.
    osrm_url: str = "http://osrm:5000"

    # LLM через OpenRouter: разбор фразы C2 и корректировки. Модель – идентификатор OpenRouter.
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = "anthropic/claude-haiku-5.5"
    # OpenRouter не пускает российские IP: запросы к нему – через прокси (http://user:pass@host:port или socks5://...).
    openrouter_proxy: str | None = None

    email_code_ttl_s: int = 600
    email_resend_after_s: int = 60
    email_codes_per_address: int = 3
    email_codes_window_s: int = 900
    email_codes_per_device: int = 10
    email_code_attempts: int = 5
    registration_ttl_s: int = 1800
    # Соль псевдонима user_id в журнале после удаления (UC-38).
    pseudonym_salt: SecretStr = SecretStr("dev-pseudonym-salt")

    def is_fake(self, integration: str) -> bool:
        return self.fakes or integration in self.fake_integrations


@functools.cache
def get_settings() -> Settings:
    return Settings()


@functools.cache
def get_protocol() -> Protocol:
    return load_protocol(get_settings().protocol_path)
