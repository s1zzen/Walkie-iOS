from pydantic import StrictStr

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import SHORT_TITLES, Interest
from walkie_core.questionnaire.answers import Answers, chosen, chosen_one
from walkie_core.questionnaire.preferences import ranked_interests

PACE_TEXT: dict[str, str] = {"fast": "в быстром темпе", "medium": "в среднем темпе", "slow": "неспешно"}
DISTANCE_TEXT: dict[str, str] = {
    "up_to_3": "до 3 км",
    "from_3_to_5": "3–5 км",
    "from_5_to_8": "5–8 км",
    "over_8": "больше 8 км",
}
STOPS_TEXT: dict[str, str] = {
    "must_have": "Без остановки на кофе прогулка не прогулка",
    "if_on_the_way": "Кофе – если по пути",
    "rarely": "Заведения – редко",
    "no_stops": "Гуляешь без остановок",
}
AVOID_TEXT: dict[str, str] = {
    "noisy_crowded": "шумные места",
    "queues": "очереди",
    "stairs": "лестницы",
    "long_transfers": "долгие переходы",
    "tourist_spots": "туристические точки",
    "bars_alcohol": "бары",
}


class SummaryPhrase(CoreModel):
    id: StrictStr
    text: StrictStr
    interest: Interest | None = None
    question_ids: tuple[StrictStr, ...]


def build_summary(answers: Answers) -> list[SummaryPhrase]:
    """3 фразы экрана S-10 "Как мы тебя поняли" из ответов профиля."""
    top = ranked_interests(answers)[:2]
    phrases = [
        SummaryPhrase(
            id="interests",
            text=f"Любишь {SHORT_TITLES[top[0]]} и {SHORT_TITLES[top[1]]}",
            interest=top[0],
            question_ids=("P1", "P2"),
        )
    ]
    pace = chosen_one(answers, "P9")
    distance = chosen_one(answers, "P10")
    if pace or distance:
        parts = [PACE_TEXT[pace] if pace else None, DISTANCE_TEXT[distance] if distance else None]
        text = "Гуляешь " + ", ".join(part for part in parts if part)
        ids = tuple(qid for qid, value in (("P9", pace), ("P10", distance)) if value)
        phrases.append(SummaryPhrase(id="pace", text=text, question_ids=ids))
    avoid = [AVOID_TEXT[option] for option in chosen(answers, "P13") if option in AVOID_TEXT]
    stops = chosen_one(answers, "P11")
    if avoid:
        phrases.append(SummaryPhrase(id="avoid", text="Обходим стороной " + ", ".join(avoid), question_ids=("P13",)))
    elif stops:
        phrases.append(SummaryPhrase(id="stops", text=STOPS_TEXT[stops], question_ids=("P11",)))
    return phrases[:3]
