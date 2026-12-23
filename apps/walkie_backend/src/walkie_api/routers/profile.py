import typing as t

from fastapi import APIRouter, Path, Response

from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    AnswerInput,
    ProfileState,
    ProfileSummary,
    ProfileVersion,
    QuestionnaireDefinition,
    RequestIdBody,
    StoredAnswer,
)
from walkie_api.security import CurrentUser, DbSession
from walkie_api.services import profile

router = APIRouter(tags=["profile"], route_class=ContractRoute)

QuestionId = t.Annotated[str, Path(alias="questionId")]


@router.get("/v1/questionnaires/profile", response_model=QuestionnaireDefinition, response_model_exclude_none=True)
async def get_profile_questionnaire(user: CurrentUser) -> QuestionnaireDefinition:
    return profile.definition()


@router.get("/v1/profile", response_model=ProfileState, response_model_exclude_none=True)
async def get_profile(user: CurrentUser, db: DbSession) -> ProfileState:
    return await profile.state(db, user)


@router.put("/v1/profile/answers/{questionId}", response_model=StoredAnswer, response_model_exclude_none=True)
async def put_profile_answer(
    question_id: QuestionId, body: AnswerInput, user: CurrentUser, db: DbSession
) -> StoredAnswer:
    return await profile.put_answer(db, user, question_id, body)


@router.get("/v1/profile/summary", response_model=ProfileSummary, response_model_exclude_none=True)
async def get_profile_summary(user: CurrentUser, db: DbSession) -> ProfileSummary:
    return await profile.summary(db, user)


@router.post("/v1/profile/versions", status_code=201, response_model=ProfileVersion, response_model_exclude_none=True)
async def create_profile_version(
    request: RequestIdBody, user: CurrentUser, db: DbSession, response: Response
) -> ProfileVersion:
    version, created = await profile.confirm(db, user, request.request_id)
    if not created:
        response.status_code = 200
    return version
