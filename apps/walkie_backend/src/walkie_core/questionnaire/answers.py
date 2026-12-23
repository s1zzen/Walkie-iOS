import enum
import typing as t

from pydantic import StrictStr

from walkie_core.base import CoreModel
from walkie_core.questionnaire.definitions import Question, QuestionType


class AnswerKind(enum.StrEnum):
    CHOICE = "choice"
    SKIP = "skip"


class Answer(CoreModel):
    """Ответ на вопрос. skip сохраняется как "нет данных"."""

    question_id: StrictStr
    kind: AnswerKind
    option_ids: tuple[StrictStr, ...] = ()


class AnswerInvalid(ValueError):
    """Ответ не по определению вопроса (код answer_invalid)."""


Answers = t.Mapping[str, Answer]


def validate_answer(question: Question, answer: Answer) -> None:
    if answer.question_id != question.id:
        raise AnswerInvalid(f"answer for {answer.question_id} given to {question.id}")
    if answer.kind is AnswerKind.SKIP:
        if question.required:
            raise AnswerInvalid(f"{question.id} cannot be skipped")
        if answer.option_ids:
            raise AnswerInvalid("skip must not carry options")
        return
    ids = answer.option_ids
    if len(set(ids)) != len(ids):
        raise AnswerInvalid("duplicate options")
    options = [question.option(option_id) for option_id in ids]
    if any(option is None for option in options):
        raise AnswerInvalid(f"unknown option for {question.id}")
    lo, hi = _choice_limits(question)
    if not lo <= len(ids) <= hi:
        raise AnswerInvalid(f"{question.id} expects {lo}–{hi} options, got {len(ids)}")
    if len(ids) > 1 and any(option is not None and option.exclusive for option in options):
        raise AnswerInvalid(f"exclusive option combined with others in {question.id}")


def chosen(answers: Answers, question_id: str) -> tuple[str, ...]:
    """Выбранные варианты; пусто – нет ответа или пропуск."""
    answer = answers.get(question_id)
    if answer is None or answer.kind is AnswerKind.SKIP:
        return ()
    return answer.option_ids


def chosen_one(answers: Answers, question_id: str) -> str | None:
    ids = chosen(answers, question_id)
    return ids[0] if ids else None


def _choice_limits(question: Question) -> tuple[int, int]:
    if question.type is QuestionType.SINGLE:
        return 1, 1
    return question.min_choices or 1, question.max_choices or len(question.options)
