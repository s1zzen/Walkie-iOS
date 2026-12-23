import random
import uuid

from walkie_core.catalog.interests import Interest
from walkie_core.questionnaire.answers import Answers
from walkie_core.questionnaire.definitions import Option, OptionTag, Question, profile_questionnaire
from walkie_core.questionnaire.preferences import ranked_interests

TOP_COUNT = 4
NEW_COUNT = 2


def k4_question(template: Question, profile_answers: Answers, route_id: uuid.UUID) -> Question:
    """K4 на маршрут: 4 самые весомые категории P2 и 2 случайные с тегом new, seed = route_id."""
    titles = {option.id: option.title for option in _p2().options}
    ranked = ranked_interests(profile_answers)
    top = ranked[:TOP_COUNT]
    rest = sorted(set(Interest) - set(top), key=list(Interest).index)
    extra = random.Random(route_id.int).sample(rest, NEW_COUNT)
    options = [Option(id=i.value, title=titles[i.value]) for i in top]
    options += [Option(id=i.value, title=titles[i.value], tag=OptionTag.NEW) for i in extra]
    return template.model_copy(update={"options": tuple(options)})


def _p2() -> Question:
    question = profile_questionnaire().question("P2")
    assert question is not None
    return question
