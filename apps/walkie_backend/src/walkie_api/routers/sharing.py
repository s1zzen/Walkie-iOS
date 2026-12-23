import typing as t
import uuid

from fastapi import APIRouter, Path

from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import PublicInvite, PublicSharedRoute, SharedRoute, ShareLink
from walkie_api.security import CurrentUser, DbSession
from walkie_api.services import sharing

router = APIRouter(tags=["sharing"], route_class=ContractRoute)
public = APIRouter(tags=["public"], route_class=ContractRoute)

RouteId = t.Annotated[uuid.UUID, Path(alias="routeId")]
LinkToken = t.Annotated[str, Path(min_length=8, max_length=64)]


@router.post("/v1/routes/{routeId}/share-links", response_model=ShareLink)
async def create_route_share_link(route_id: RouteId, user: CurrentUser, db: DbSession) -> ShareLink:
    return await sharing.create_route_link(db, user, route_id)


@router.get("/v1/shared-routes/{token}", response_model=SharedRoute, response_model_exclude_none=True)
async def open_shared_route(token: LinkToken, user: CurrentUser, db: DbSession) -> SharedRoute:
    return await sharing.open_route(db, user, token)


@public.get("/v1/public/invites/{token}", response_model=PublicInvite, response_model_exclude_none=True)
async def get_public_invite(token: LinkToken, db: DbSession) -> PublicInvite:
    return await sharing.public_invite(db, token)


@public.get("/v1/public/route-links/{token}", response_model=PublicSharedRoute, response_model_exclude_none=True)
async def get_public_shared_route(token: LinkToken, db: DbSession) -> PublicSharedRoute:
    return await sharing.public_route(db, token)
