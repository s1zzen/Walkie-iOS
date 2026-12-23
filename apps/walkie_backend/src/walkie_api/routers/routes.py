import typing as t
import uuid

from fastapi import APIRouter, Depends, Path, Query, Response

from walkie_api.integrations import get_catalog, get_router, get_text_parser, get_weather
from walkie_api.integrations.catalog import CatalogSource
from walkie_api.integrations.llm import TextParser
from walkie_api.integrations.router import PedestrianRouter
from walkie_api.integrations.weather import WeatherProvider
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import (
    AnswerInput,
    Correction,
    CorrectionRequest,
    Generation,
    GenerationRequest,
    PhraseInput,
    Route,
    RouteContextState,
    RouteCreate,
    RouteList,
    RouteParamsPatch,
    RouteVersion,
)
from walkie_api.security import CurrentUser, DbSession
from walkie_api.services import context, corrections, generation, providers, routes

router = APIRouter(tags=["routes"], route_class=ContractRoute)

RouteId = t.Annotated[uuid.UUID, Path(alias="routeId")]
RequestId = t.Annotated[uuid.UUID, Path(alias="requestId")]
VersionId = t.Annotated[uuid.UUID, Path(alias="versionId")]
QuestionId = t.Annotated[str, Path(alias="questionId")]
Parser = t.Annotated[TextParser, Depends(get_text_parser)]


def get_providers(
    catalog: t.Annotated[CatalogSource, Depends(get_catalog)],
    router: t.Annotated[PedestrianRouter, Depends(get_router)],
    weather: t.Annotated[WeatherProvider, Depends(get_weather)],
) -> providers.Providers:
    return providers.Providers(catalog, router, weather)


Providers = t.Annotated[providers.Providers, Depends(get_providers)]


@router.post("/v1/routes", status_code=201, response_model=Route, response_model_exclude_none=True)
async def create_route(request: RouteCreate, user: CurrentUser, db: DbSession, response: Response) -> Route:
    route, created = await routes.create(db, user, request)
    if not created:
        response.status_code = 200
    return route


@router.get("/v1/routes", response_model=RouteList, response_model_exclude_none=True)
async def list_routes(
    user: CurrentUser,
    db: DbSession,
    filter_: t.Annotated[t.Literal["all", "completed", "built"], Query(alias="filter")] = "all",
    cursor: str | None = None,
    limit: t.Annotated[int, Query(ge=1, le=100)] = 20,
) -> RouteList:
    return await routes.list_routes(db, user, filter_, cursor, limit)


@router.get("/v1/routes/{routeId}", response_model=Route, response_model_exclude_none=True)
async def get_route(route_id: RouteId, user: CurrentUser, db: DbSession) -> Route:
    return await routes.get(db, user, route_id)


@router.patch("/v1/routes/{routeId}", response_model=Route, response_model_exclude_none=True)
async def update_route_params(route_id: RouteId, patch: RouteParamsPatch, user: CurrentUser, db: DbSession) -> Route:
    return await routes.update_params(db, user, route_id, patch)


@router.post("/v1/routes/{routeId}/abandon", response_model=Route, response_model_exclude_none=True)
async def abandon_route(route_id: RouteId, user: CurrentUser, db: DbSession) -> Route:
    return await routes.abandon(db, user, route_id)


@router.get("/v1/routes/{routeId}/context", response_model=RouteContextState, response_model_exclude_none=True)
async def get_route_context(route_id: RouteId, user: CurrentUser, db: DbSession) -> RouteContextState:
    return await context.get_state(db, user, await routes.owned(db, user, route_id))


@router.put(
    "/v1/routes/{routeId}/context/answers/{questionId}",
    response_model=RouteContextState,
    response_model_exclude_none=True,
)
async def put_context_answer(
    route_id: RouteId, question_id: QuestionId, body: AnswerInput, user: CurrentUser, db: DbSession
) -> RouteContextState:
    route = await routes.owned(db, user, route_id, for_update=True)
    return await context.put_answer(db, user, route, question_id, body)


@router.put("/v1/routes/{routeId}/context/phrase", response_model=RouteContextState, response_model_exclude_none=True)
async def put_context_phrase(
    route_id: RouteId, body: PhraseInput, user: CurrentUser, db: DbSession, parser: Parser
) -> RouteContextState:
    route = await routes.owned(db, user, route_id, for_update=True)
    return await context.put_phrase(db, user, route, body, parser)


@router.post(
    "/v1/routes/{routeId}/generations", status_code=202, response_model=Generation, response_model_exclude_none=True
)
async def start_generation(
    route_id: RouteId,
    request: GenerationRequest,
    user: CurrentUser,
    db: DbSession,
    providers: Providers,
    response: Response,
) -> Generation:
    result, created = await generation.start(db, user, route_id, request, providers)
    if not created:
        response.status_code = 200
    return result


@router.get("/v1/routes/{routeId}/generations/{requestId}", response_model=Generation, response_model_exclude_none=True)
async def get_generation(route_id: RouteId, request_id: RequestId, user: CurrentUser, db: DbSession) -> Generation:
    return await generation.get(db, user, route_id, request_id)


@router.post(
    "/v1/routes/{routeId}/generations/{requestId}/cancel", response_model=Generation, response_model_exclude_none=True
)
async def cancel_generation(route_id: RouteId, request_id: RequestId, user: CurrentUser, db: DbSession) -> Generation:
    return await generation.cancel(db, user, route_id, request_id)


@router.get("/v1/routes/{routeId}/versions/{versionId}", response_model=RouteVersion, response_model_exclude_none=True)
async def get_route_version(route_id: RouteId, version_id: VersionId, user: CurrentUser, db: DbSession) -> RouteVersion:
    return await routes.get_version(db, user, route_id, version_id)


@router.post(
    "/v1/routes/{routeId}/corrections", status_code=201, response_model=Correction, response_model_exclude_none=True
)
async def create_correction(
    route_id: RouteId, request: CorrectionRequest, user: CurrentUser, db: DbSession, parser: Parser, response: Response
) -> Correction:
    result, created = await corrections.create(db, user, route_id, request, parser)
    if not created:
        response.status_code = 200
    return result
