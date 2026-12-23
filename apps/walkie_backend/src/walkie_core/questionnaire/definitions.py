import enum
import functools
import importlib.resources

import yaml
from pydantic import Field, StrictBool, StrictInt, StrictStr

from walkie_core.base import CoreModel


class QuestionType(enum.StrEnum):
    SINGLE = "single"
    MULTI = "multi"


class OptionTag(enum.StrEnum):
    NEW = "new"


class Option(CoreModel):
    id: StrictStr
    title: StrictStr
    tag: OptionTag | None = None
    exclusive: StrictBool = False


class Question(CoreModel):
    id: StrictStr
    type: QuestionType
    title: StrictStr
    required: StrictBool
    min_choices: StrictInt | None = None
    max_choices: StrictInt | None = None
    options: tuple[Option, ...]

    def option(self, option_id: str) -> Option | None:
        return next((option for option in self.options if option.id == option_id), None)


class Intro(CoreModel):
    title: StrictStr
    text: StrictStr
    estimated_seconds: StrictInt = Field(gt=0)


class Questionnaire(CoreModel):
    kind: StrictStr
    version: StrictStr
    intro: Intro | None = None
    questions: tuple[Question, ...]

    def question(self, question_id: str) -> Question | None:
        return next((question for question in self.questions if question.id == question_id), None)


@functools.cache
def profile_questionnaire() -> Questionnaire:
    return _load("profile_v2.yaml")


@functools.cache
def context_questionnaire() -> Questionnaire:
    return _load("context_v2.yaml")


def _load(name: str) -> Questionnaire:
    text = importlib.resources.files("walkie_core.questionnaire").joinpath("data", name).read_text("utf-8")
    # Enum-поля в YAML – строки, поэтому разбор нестрогий; дальше модель неизменяема.
    return Questionnaire.model_validate(yaml.safe_load(text), strict=False)
