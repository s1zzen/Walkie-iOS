import typing as t
import uuid

from fastapi import APIRouter, Path, Response

from walkie_api.routers.routes import Providers
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    CheckpointBatch,
    RatingInput,
    RerouteRequest,
    ReturnPath,
    RouteVersion,
    TrackBatch,
    Walk,
    WalkFinish,
    WalkFinishResult,
    WalkPosition,
    WalkStart,
)
from walkie_api.security import CurrentUser, DbSession
from walkie_api.services import walks

router = APIRouter(tags=["walks"], route_class=ContractRoute)

WalkId = t.Annotated[uuid.UUID, Path(alias="walkId")]


@router.post("/v1/walks", status_code=201, response_model=Walk, response_model_exclude_none=True)
async def start_walk(request: WalkStart, user: CurrentUser, db: DbSession, response: Response) -> Walk:
    walk, created = await walks.start(db, user, request)
    if not created:
        response.status_code = 200
    return walk


@router.get("/v1/walks/{walkId}", response_model=Walk, response_model_exclude_none=True)
async def get_walk(walk_id: WalkId, user: CurrentUser, db: DbSession) -> Walk:
    return await walks.get(db, user, walk_id)


@router.post("/v1/walks/{walkId}/checkpoints", response_model=Walk, response_model_exclude_none=True)
async def sync_walk_checkpoints(walk_id: WalkId, batch: CheckpointBatch, user: CurrentUser, db: DbSession) -> Walk:
    return await walks.sync_checkpoints(db, user, walk_id, batch)


@router.post("/v1/walks/{walkId}/track", status_code=204)
async def upload_walk_track(walk_id: WalkId, batch: TrackBatch, user: CurrentUser, db: DbSession) -> Response:
    await walks.upload_track(db, user, walk_id, batch)
    return Response(status_code=204)


@router.post("/v1/walks/{walkId}/return-path", response_model=ReturnPath, response_model_exclude_none=True)
async def get_return_path(
    walk_id: WalkId, position: WalkPosition, user: CurrentUser, db: DbSession, providers: Providers
) -> ReturnPath:
    return await walks.return_path(db, user, walk_id, position, providers)


@router.post(
    "/v1/walks/{walkId}/reroutes", status_code=201, response_model=RouteVersion, response_model_exclude_none=True
)
async def reroute_walk(
    walk_id: WalkId, request: RerouteRequest, user: CurrentUser, db: DbSession, providers: Providers, response: Response
) -> RouteVersion:
    version, created = await walks.reroute(db, user, walk_id, request, providers)
    if not created:
        response.status_code = 200
    return version


@router.post("/v1/walks/{walkId}/finish", response_model=WalkFinishResult, response_model_exclude_none=True)
async def finish_walk(walk_id: WalkId, request: WalkFinish, user: CurrentUser, db: DbSession) -> WalkFinishResult:
    return await walks.finish(db, user, walk_id, request)


@router.put("/v1/walks/{walkId}/rating", response_model=Walk, response_model_exclude_none=True)
async def rate_walk(walk_id: WalkId, body: RatingInput, user: CurrentUser, db: DbSession) -> Walk:
    return await walks.rate(db, user, walk_id, body)
