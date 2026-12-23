import enum

from pydantic import Field, StrictBool, StrictFloat, StrictStr, ValidationInfo, field_validator

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import VENUE_INTERESTS, Interest
from walkie_core.context.features import (
    ContextFeatures,
    Energy,
    FeatureSource,
    FeatureSources,
    FoodStop,
    Scenario,
    VenueKind,
)
from walkie_core.experiment.assign import ContextBranch
from walkie_core.questionnaire.answers import Answers, chosen, chosen_one


class ParsedPhrase(CoreModel):
    """Разбор фразы C2 (LLM со строгой схемой). None – признак не извлечен."""

    scenario: Scenario | None = None
    energy: Energy | None = None
    wishes: tuple[Interest, ...] = Field(default=(), max_length=2)
    food_stop: FoodStop | None = None
    cuisine: StrictStr | None = None
    venue_kind: VenueKind | None = None
    first: Interest | None = None
    last: Interest | None = None
    several: Interest | None = None
    categories: tuple[StrictStr, ...] = ()
    sequence: tuple[StrictStr, ...] = ()
    short_legs: StrictBool | None = None
    indoor: StrictBool | None = None
    confidence: StrictFloat = Field(ge=0, le=1)

    @field_validator("wishes", mode="before")
    @classmethod
    def _wishes(cls, value: list[str] | None) -> tuple[Interest, ...]:
        """LLM пишет null вместо пустого списка и иногда называет больше двух желаний – берем первые два."""
        known = {interest.value for interest in Interest}
        return tuple(Interest(wish) for wish in (value or []) if wish in known)[:2]

    @field_validator("scenario", "energy", "food_stop", "venue_kind", "first", "last", "several", mode="before")
    @classmethod
    def _known(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Значение вне словаря (тег "books" вместо категории) теряет один признак, а не всю фразу."""
        enums: dict[str, type[enum.StrEnum]] = {
            "scenario": Scenario,
            "energy": Energy,
            "food_stop": FoodStop,
            "venue_kind": VenueKind,
        }
        return value if value in {item.value for item in enums.get(str(info.field_name), Interest)} else None

    @field_validator("categories", "sequence", mode="before")
    @classmethod
    def _tags(cls, value: list[str] | None) -> tuple[str, ...]:
        return tuple(str(item).strip().lower() for item in (value or [])[:6])


def resolve_features(
    branch: ContextBranch,
    auto: ContextFeatures,
    context_answers: Answers,
    phrase: ParsedPhrase | None,
    confidence_min: float,
) -> tuple[ContextFeatures, FeatureSources]:
    """Признаки K2–K5 по ветке: C0 – все автоматические; C1 – ответы, пропуск → авто; C2 – фраза, иначе авто."""
    if branch is ContextBranch.C1:
        return _from_answers(auto, context_answers)
    if branch is ContextBranch.C2 and phrase is not None and phrase.confidence >= confidence_min:
        return _from_phrase(auto, phrase)
    sources = FeatureSources(
        scenario=FeatureSource.AUTO,
        energy=FeatureSource.AUTO,
        wishes=FeatureSource.AUTO,
        food_stop=FeatureSource.AUTO,
    )
    return auto, sources


def _from_answers(auto: ContextFeatures, answers: Answers) -> tuple[ContextFeatures, FeatureSources]:
    k2 = chosen_one(answers, "K2")
    k3 = chosen_one(answers, "K3")
    k4 = chosen(answers, "K4")
    k5 = chosen_one(answers, "K5")
    features = ContextFeatures(
        scenario=Scenario(k2) if k2 else auto.scenario,
        energy=Energy(k3) if k3 else auto.energy,
        wishes=tuple(Interest(i) for i in k4) if k4 else auto.wishes,
        food_stop=FoodStop(k5) if k5 else auto.food_stop,
    )
    return features, FeatureSources(
        scenario=_source(k2 is not None, FeatureSource.ANSWER),
        energy=_source(k3 is not None, FeatureSource.ANSWER),
        wishes=_source(bool(k4), FeatureSource.ANSWER),
        food_stop=_source(k5 is not None, FeatureSource.ANSWER),
    )


def _from_phrase(auto: ContextFeatures, phrase: ParsedPhrase) -> tuple[ContextFeatures, FeatureSources]:
    features = ContextFeatures(
        scenario=phrase.scenario or auto.scenario,
        energy=phrase.energy or auto.energy,
        wishes=phrase.wishes or auto.wishes,
        food_stop=_food_stop(phrase) or auto.food_stop,
        cuisine=phrase.cuisine,
        venue_kind=phrase.venue_kind,
        first=phrase.first,
        last=phrase.last,
        several=phrase.several,
        categories=phrase.categories,
        sequence=phrase.sequence,
        short_legs=bool(phrase.short_legs),
        indoor=bool(phrase.indoor),
    )
    return features, FeatureSources(
        scenario=_source(phrase.scenario is not None, FeatureSource.PHRASE),
        energy=_source(phrase.energy is not None, FeatureSource.PHRASE),
        wishes=_source(bool(phrase.wishes), FeatureSource.PHRASE),
        food_stop=_source(phrase.food_stop is not None, FeatureSource.PHRASE),
    )


def _food_stop(phrase: ParsedPhrase) -> FoodStop | None:
    """Названная кухня, тип заведения или заведение в желаниях противоречат "без заведений" – заведение нужно."""
    wants_venue = phrase.cuisine or phrase.venue_kind or any(wish in VENUE_INTERESTS for wish in phrase.wishes)
    return FoodStop.YES if wants_venue and phrase.food_stop is FoodStop.NO else phrase.food_stop


def _source(given: bool, source: FeatureSource) -> FeatureSource:
    return source if given else FeatureSource.AUTO
