import collections

from pydantic import StrictStr

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import SHORT_TITLES
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import PlannedRoute
from walkie_core.questionnaire.answers import Answers, chosen, chosen_one
from walkie_core.questionnaire.definitions import profile_questionnaire
from walkie_core.questionnaire.preferences import P1_GROUPS

MAX_CHIPS = 4
REASON_FALLBACK = "Удобная остановка между точками"
VENUE_STOP_ANSWERS = frozenset({"must_have", "if_on_the_way"})


class ReasonChip(CoreModel):
    text: StrictStr
    question_id: StrictStr


def place_reasons(place: Place, profile_answers: Answers) -> list[ReasonChip]:
    """ "Почему в маршруте": функция места и анкеты профиля, без ветки C и контекста (UC-13)."""
    chips: list[ReasonChip] = []
    if place.interest.value in chosen(profile_answers, "P2"):
        chips.append(ReasonChip(text=_title("P2", place.interest.value), question_id="P2"))
    p1 = chosen_one(profile_answers, "P1")
    if p1 and place.interest in P1_GROUPS[p1]:
        chips.append(ReasonChip(text=_title("P1", p1), question_id="P1"))
    p11 = chosen_one(profile_answers, "P11")
    if place.is_venue and p11 in VENUE_STOP_ANSWERS:
        chips.append(ReasonChip(text=_title("P11", p11), question_id="P11"))
    return chips[:MAX_CHIPS]


def route_title(route: PlannedRoute) -> str:
    counts = collections.Counter(stop.place.interest for stop in route.stops)
    ranked = [interest for interest, _ in counts.most_common(2)]
    words = [SHORT_TITLES[interest] for interest in ranked]
    text = " и ".join(words)
    return text[:1].upper() + text[1:]


def _title(question_id: str, option_id: str) -> str:
    question = profile_questionnaire().question(question_id)
    option = question.option(option_id) if question else None
    return option.title if option else option_id
