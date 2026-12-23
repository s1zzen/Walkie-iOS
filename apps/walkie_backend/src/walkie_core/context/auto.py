import datetime as dt

from pydantic import StrictFloat

from walkie_core.base import CoreModel
from walkie_core.context.features import ContextFeatures, Energy, FoodStop, Scenario
from walkie_core.questionnaire.answers import Answers, chosen_one

LATE_HOUR = 21
COLD_C = 0.0
WET_MM_PER_H = 0.5


class WeatherNow(CoreModel):
    temperature_c: StrictFloat
    precipitation_mm_h: StrictFloat

    @property
    def is_bad(self) -> bool:
        return self.temperature_c < COLD_C or self.precipitation_mm_h >= WET_MM_PER_H


def infer_features(profile_answers: Answers, local_start: dt.datetime, weather: WeatherNow | None) -> ContextFeatures:
    """Признаки K2–K5 без вопросов (ветка C0 и пропуски): таблица правил, черновик до заморозки."""
    weekend = local_start.weekday() >= 5
    hour = local_start.hour
    bad_weather = weather is not None and weather.is_bad
    return ContextFeatures(
        scenario=_scenario(weekend, hour),
        energy=Energy.LOW if hour >= LATE_HOUR or bad_weather else Energy.NORMAL,
        wishes=(),
        food_stop=_food_stop(chosen_one(profile_answers, "P11"), bad_weather),
    )


def _scenario(weekend: bool, hour: int) -> Scenario | None:
    if not weekend and hour >= 17:
        return Scenario.UNWIND
    if weekend and 10 <= hour < 18:
        return Scenario.DISCOVER
    return None


def _food_stop(p11: str | None, bad_weather: bool) -> FoodStop:
    if p11 == "must_have" or (bad_weather and p11 != "no_stops"):
        return FoodStop.YES
    if p11 == "no_stops":
        return FoodStop.NO
    return FoodStop.IF_ON_THE_WAY
