import typing as t
import uuid

from fastapi import APIRouter, Depends, Path, Response

from walkie_api.clock import utcnow
from walkie_api.routers.routes import Providers
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    Group,
    GroupCreate,
    GroupParticipation,
    GroupResult,
    GroupVariants,
    QuestionnaireDefinition,
    VoteInput,
)
from walkie_api.security import CurrentUser, DbSession, require_social
from walkie_api.services import groups

router = APIRouter(tags=["groups"], route_class=ContractRoute, dependencies=[Depends(require_social)])

GroupId = t.Annotated[uuid.UUID, Path(alias="groupId")]


@router.post("/v1/groups", status_code=201, response_model=Group, response_model_exclude_none=True)
async def create_group(request: GroupCreate, user: CurrentUser, db: DbSession, response: Response) -> Group:
    group, created = await groups.create(db, user, request, utcnow())
    if not created:
        response.status_code = 200
    return group


@router.get(
    "/v1/groups/context-questionnaire", response_model=QuestionnaireDefinition, response_model_exclude_none=True
)
async def get_group_context_questionnaire(
    user: CurrentUser, db: DbSession, group_id: uuid.UUID | None = None
) -> QuestionnaireDefinition:
    return await groups.questionnaire_definition(db, user, group_id)


@router.get("/v1/groups/{groupId}", response_model=Group, response_model_exclude_none=True)
async def get_group(group_id: GroupId, user: CurrentUser, db: DbSession) -> Group:
    return await groups.get(db, user, group_id)


@router.put("/v1/groups/{groupId}/participation", response_model=Group, response_model_exclude_none=True)
async def join_group(
    group_id: GroupId, participation: GroupParticipation, user: CurrentUser, db: DbSession, providers: Providers
) -> Group:
    return await groups.participate(db, user, group_id, participation, providers, utcnow())


@router.post("/v1/groups/{groupId}/decline", response_model=Group, response_model_exclude_none=True)
async def decline_group(group_id: GroupId, user: CurrentUser, db: DbSession, providers: Providers) -> Group:
    return await groups.decline(db, user, group_id, providers, utcnow())


@router.post("/v1/groups/{groupId}/leave", response_model=Group, response_model_exclude_none=True)
async def leave_group(group_id: GroupId, user: CurrentUser, db: DbSession, providers: Providers) -> Group:
    return await groups.leave(db, user, group_id, providers, utcnow())


@router.post("/v1/groups/{groupId}/cancel", response_model=Group, response_model_exclude_none=True)
async def cancel_group(group_id: GroupId, user: CurrentUser, db: DbSession) -> Group:
    return await groups.cancel(db, user, group_id, utcnow())


@router.post("/v1/groups/{groupId}/start", response_model=Group, response_model_exclude_none=True)
async def start_group_without_others(
    group_id: GroupId, user: CurrentUser, db: DbSession, providers: Providers
) -> Group:
    return await groups.start_without_others(db, user, group_id, providers, utcnow())


@router.get("/v1/groups/{groupId}/variants", response_model=GroupVariants, response_model_exclude_none=True)
async def get_group_variants(group_id: GroupId, user: CurrentUser, db: DbSession) -> GroupVariants:
    return await groups.get_variants(db, user, group_id)


@router.put("/v1/groups/{groupId}/vote", response_model=GroupVariants, response_model_exclude_none=True)
async def vote_group_variant(group_id: GroupId, body: VoteInput, user: CurrentUser, db: DbSession) -> GroupVariants:
    return await groups.vote(db, user, group_id, body, utcnow())


@router.get("/v1/groups/{groupId}/result", response_model=GroupResult, response_model_exclude_none=True)
async def get_group_result(group_id: GroupId, user: CurrentUser, db: DbSession, providers: Providers) -> GroupResult:
    return await groups.result(db, user, group_id, providers)
