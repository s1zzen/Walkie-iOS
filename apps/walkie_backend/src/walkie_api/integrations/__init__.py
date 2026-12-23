import functools

from walkie_api.integrations.apple import AppleVerifier, FakeAppleVerifier, JwksAppleVerifier
from walkie_api.integrations.catalog import CatalogSource, DbCatalog, FakeCatalog
from walkie_api.integrations.geo import FakeGeo, GeoProvider, YandexGeo
from walkie_api.integrations.llm import KeywordParser, OpenRouterParser, TextParser
from walkie_api.integrations.mail import LogMailSender, MailSender, SmtpMailSender
from walkie_api.integrations.push import ApnsPusher, LogPusher, Pusher
from walkie_api.integrations.router import OsrmRouter, PedestrianRouter, StraightRouter
from walkie_api.integrations.weather import FakeWeather, OpenMeteoWeather, WeatherProvider
from walkie_api.settings import get_protocol, get_settings


@functools.cache
def get_apple_verifier() -> AppleVerifier:
    settings = get_settings()
    return FakeAppleVerifier() if settings.is_fake("apple") else JwksAppleVerifier(settings.apple_audiences)


@functools.cache
def get_mail_sender() -> MailSender:
    settings = get_settings()
    if settings.is_fake("mail"):
        return LogMailSender()
    return SmtpMailSender(
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_user,
        settings.smtp_password.get_secret_value(),
        settings.mail_from,
    )


@functools.cache
def get_geo() -> GeoProvider:
    settings = get_settings()
    if settings.is_fake("geo"):
        return FakeGeo()
    return YandexGeo(settings.yandex_geosuggest_key.get_secret_value(), settings.yandex_geocoder_key.get_secret_value())


@functools.cache
def get_weather() -> WeatherProvider:
    return FakeWeather() if get_settings().is_fake("weather") else OpenMeteoWeather()


@functools.cache
def get_catalog() -> CatalogSource:
    return FakeCatalog() if get_settings().is_fake("catalog") else DbCatalog()


@functools.cache
def get_router() -> PedestrianRouter:
    settings = get_settings()
    return StraightRouter() if settings.is_fake("router") else OsrmRouter(settings.osrm_url)


@functools.cache
def get_text_parser() -> TextParser:
    settings = get_settings()
    if settings.is_fake("llm"):
        return KeywordParser()
    return OpenRouterParser(
        settings.openrouter_api_key.get_secret_value(),
        settings.openrouter_model,
        get_protocol().phrase_parse_timeout_s,
        settings.openrouter_proxy,
    )


@functools.cache
def get_pusher() -> Pusher:
    settings = get_settings()
    if settings.is_fake("push"):
        return LogPusher()
    return ApnsPusher(
        settings.apns_key_id,
        settings.apple_team_id,
        settings.apns_private_key.get_secret_value(),
        settings.app_bundle_id,
    )
