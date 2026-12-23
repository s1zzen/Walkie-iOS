from walkie_api.integrations.catalog import CatalogSource
from walkie_api.integrations.router import PedestrianRouter
from walkie_api.integrations.weather import WeatherProvider


class Providers:
    """Внешние источники генерации: каталог, пешая геометрия, погода."""

    def __init__(self, catalog: CatalogSource, router: PedestrianRouter, weather: WeatherProvider) -> None:
        self.catalog = catalog
        self.router = router
        self.weather = weather
