import asyncio
import enum
import json
import logging
import re
import typing as t

import httpx
from pydantic import BaseModel, Field, StrictInt, StrictStr, ValidationError

from walkie_api.integrations.kinds import COMMON_WORDS, KINDS
from walkie_core.catalog.interests import Interest
from walkie_core.context.features import Energy, FoodStop, Scenario, VenueKind
from walkie_core.context.merge import ParsedPhrase

logger = logging.getLogger(__name__)


class LlmUnavailable(Exception):
    pass


class ConstraintKind(enum.StrEnum):
    EXCLUDE_INTEREST = "exclude_interest"
    ADD_INTEREST = "add_interest"
    REPLACE_PLACE = "replace_place"
    SHORTER_LEGS = "shorter_legs"
    LONGER_LEGS = "longer_legs"


class ParsedConstraint(BaseModel):
    kind: ConstraintKind
    text: StrictStr
    interest: Interest | None = None
    stop_order: StrictInt | None = Field(default=None, ge=1)


class ParsedCorrection(BaseModel):
    constraints: list[ParsedConstraint] = []
    places_count_request: StrictInt | None = None


class TextParser(t.Protocol):
    """Фраза C2 → признаки K2–K5 (UC-10); пожелание S-20 → ограничения (UC-15)."""

    async def phrase(self, text: str) -> ParsedPhrase: ...

    async def correction(self, text: str, places_count: int) -> ParsedCorrection: ...


_INTERESTS = ", ".join(interest.value for interest in Interest)
_KINDS = "; ".join(f"{tag} – {words}" for tag, words in (*COMMON_WORDS, *((kind.tag, kind.words) for kind in KINDS)))

PHRASE_PROMPT = f"""Ты разбираешь фразу пользователя о предстоящей пешей прогулке по городу.
Верни только JSON без пояснений:
{{"scenario": один из [{", ".join(s.value for s in Scenario)}] или null,
 "energy": один из [{", ".join(e.value for e in Energy)}] или null,
 "wishes": до двух категорий из [{_INTERESTS}],
 "food_stop": один из [{", ".join(f.value for f in FoodStop)}] или null; no – только если заведения явно не нужны
   ("без кафе"), а если фраза про кофе, десерты или еду – yes,
 "cuisine": названная кухня заведения одним словом словаря OpenStreetMap (italian, georgian, japanese, ...;
   "вино" – wine), иначе null,
 "venue_kind": какое заведение нужно – один из [{", ".join(v.value for v in VenueKind)}] ("ужин" – restaurant,
   "вино", "коктейль" – bar, "кофе", "десерт" – cafe) или null,
 "first": категория из [{_INTERESTS}], с которой начать, если порядок назван явно или подразумевается
   ("сначала кофе", "позавтракать и погулять" – coffee_desserts, "сначала пообедать, потом погулять" – food_markets),
   иначе null; first и last заполняются и тогда, когда есть sequence,
 "last": категория, которой закончить, если названа явно или подразумевается ("в конце ужин", "закончить ужином",
   "потом поужинать", "в конце бокал вина", "потом поесть суши", "закончить в пабе" – food_markets), иначе null;
   "потом погулять", "потом пройтись по переулкам" – это вся остальная прогулка, а не last,
 "several": категория, мест которой нужно несколько ("тур по кондитерским", "по книжным магазинам", "пару
   музеев"), иначе null,
 "categories": до шести конкретных типов мест, если названы, – теги из словаря ниже (по смыслу, не только
   по слову: "посмотреть фильм" – cinema, "попариться" – sauna, public_bath), иначе [],
 "sequence": названное по порядку фразы, если порядок есть ("поесть роллы, зайти в паб и потом в кино" –
   ["japanese", "pub", "cinema"]; "сначала кофе, потом парк" – ["coffee_desserts", "parks_nature"]); шаг – тег из
   словаря, кухня или категория из [{_INTERESTS}]; "погулять" без конкретного места – не шаг; без порядка или
   один пункт – [],
 "short_legs": true, если просят без долгих переходов (пожилые, дети, устал), иначе null,
 "indoor": true, если хотят под крышу, в тепло, спрятаться от дождя, иначе null,
 "confidence": число от 0 до 1 – насколько уверенно фраза понята}}
Признак, о котором во фразе ничего нет, – null.
Словарь типов мест (тег – как называют): {_KINDS}."""

CORRECTION_PROMPT = f"""Ты разбираешь пожелание к уже построенному пешему маршруту из {{places_count}} мест.
Верни только JSON без пояснений:
{{"constraints": [{{"kind": один из [{", ".join(k.value for k in ConstraintKind)}],
                  "text": короткая формулировка для экрана "Мы поняли так", например "Без кафе",
                  "interest": категория из [{_INTERESTS}] для exclude_interest и add_interest, иначе null,
                  "stop_order": номер места для replace_place, иначе null}}],
 "places_count_request": число мест, если пользователь просит другое число мест, иначе null}}
Если пожелание не понято, constraints – пустой массив."""


class OpenRouterParser:
    """OpenRouter (OpenAI-совместимый chat completions), модель – из env. Предел времени – из протокола."""

    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, api_key: str, model: str, timeout_s: float, proxy: str | None = None) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout_s = timeout_s
        self._proxy = proxy

    async def phrase(self, text: str) -> ParsedPhrase:
        data = await self._complete(PHRASE_PROMPT, text)
        try:
            return ParsedPhrase.model_validate_json(data)
        except ValidationError as exc:
            raise LlmUnavailable(f"phrase reply is invalid: {exc}") from exc

    async def correction(self, text: str, places_count: int) -> ParsedCorrection:
        data = await self._complete(CORRECTION_PROMPT.replace("{places_count}", str(places_count)), text)
        try:
            return ParsedCorrection.model_validate_json(data)
        except ValidationError as exc:
            raise LlmUnavailable(f"correction reply is invalid: {exc}") from exc

    async def _complete(self, system: str, text: str) -> str:
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s, proxy=self._proxy) as client:
                response = await asyncio.wait_for(
                    client.post(self.URL, json=body, headers={"Authorization": f"Bearer {self._api_key}"}),
                    self._timeout_s,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmUnavailable(str(exc)) from exc
        if not isinstance(content, str):
            raise LlmUnavailable("empty reply")
        return _json_object(content)


class KeywordParser:
    """Fake: разбор по ключевым словам. Фраза с "сбой" – недоступность LLM."""

    WISHES: t.ClassVar[dict[str, Interest]] = {
        "парк": Interest.PARKS_NATURE,
        "набережн": Interest.WATER,
        "вод": Interest.WATER,
        "вид": Interest.VIEWPOINTS,
        "музе": Interest.MUSEUMS_EXHIBITIONS,
        "кофе": Interest.COFFEE_DESSERTS,
        "кафе": Interest.COFFEE_DESSERTS,
        "двор": Interest.QUIET_COURTYARDS,
        "архитектур": Interest.ARCHITECTURE_HISTORY,
    }

    async def phrase(self, text: str) -> ParsedPhrase:
        lowered = text.lower()
        if "сбой" in lowered:
            raise LlmUnavailable("fake failure")
        wishes = tuple(dict.fromkeys(interest for word, interest in self.WISHES.items() if word in lowered))[:2]
        scenario = Scenario.DATE if "свидан" in lowered else Scenario.SHOW_GUEST if "гост" in lowered else None
        energy = Energy.LOW if ("устал" in lowered or "спокойн" in lowered) else None
        food_stop = FoodStop.YES if ("перекус" in lowered or "кофе" in lowered) else None
        found = bool(wishes or scenario or energy or food_stop)
        return ParsedPhrase(
            scenario=scenario, energy=energy, wishes=wishes, food_stop=food_stop, confidence=0.9 if found else 0.2
        )

    async def correction(self, text: str, places_count: int) -> ParsedCorrection:
        lowered = text.lower()
        constraints: list[ParsedConstraint] = []
        for word, interest in self.WISHES.items():
            if f"без {word}" in lowered:
                constraints.append(
                    ParsedConstraint(kind=ConstraintKind.EXCLUDE_INTEREST, text=f"Без: {word}", interest=interest)
                )
            elif f"больше {word}" in lowered:
                constraints.append(
                    ParsedConstraint(kind=ConstraintKind.ADD_INTEREST, text=f"Больше: {word}", interest=interest)
                )
        if replace := re.search(r"замени (\d+)", lowered):
            order = int(replace.group(1))
            if 1 <= order <= places_count:
                constraints.append(
                    ParsedConstraint(
                        kind=ConstraintKind.REPLACE_PLACE, text=f"Заменить место {order}", stop_order=order
                    )
                )
        if "короче" in lowered or "ближе" in lowered:
            constraints.append(ParsedConstraint(kind=ConstraintKind.SHORTER_LEGS, text="Короче переходы"))
        if "длиннее" in lowered:
            constraints.append(ParsedConstraint(kind=ConstraintKind.LONGER_LEGS, text="Длиннее переходы"))
        count = re.search(r"(\d+) мест", lowered)
        return ParsedCorrection(constraints=constraints, places_count_request=int(count.group(1)) if count else None)


def _json_object(content: str) -> str:
    """Модель иногда оборачивает JSON в текст или ```: берется первый объект целиком."""
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        raise LlmUnavailable("reply has no JSON object")
    candidate = content[start : end + 1]
    try:
        json.loads(candidate)
    except ValueError as exc:
        raise LlmUnavailable("reply JSON is invalid") from exc
    return candidate
