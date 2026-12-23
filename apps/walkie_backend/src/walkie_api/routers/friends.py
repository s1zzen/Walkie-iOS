import typing as t
import uuid

from fastapi import APIRouter, Depends, Path, Query, Response

from walkie_api.clock import utcnow
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import FriendInvite, FriendList, FriendListItem, FriendProfile, InviteLink
from walkie_api.security import CurrentUser, DbSession, require_social
from walkie_api.services import friends

router = APIRouter(tags=["friends"], route_class=ContractRoute, dependencies=[Depends(require_social)])

LinkToken = t.Annotated[str, Path(min_length=8, max_length=64)]
UserId = t.Annotated[uuid.UUID, Path(alias="userId")]


@router.get("/v1/friends/invite-link", response_model=InviteLink)
async def get_invite_link(user: CurrentUser, db: DbSession) -> InviteLink:
    return await friends.invite_link(db, user, utcnow())


@router.post("/v1/friends/invite-link/reset", response_model=InviteLink)
async def reset_invite_link(user: CurrentUser, db: DbSession) -> InviteLink:
    return await friends.reset_invite_link(db, user, utcnow())


@router.get("/v1/friends/invites/{token}", response_model=FriendInvite)
async def get_friend_invite(token: LinkToken, user: CurrentUser, db: DbSession) -> FriendInvite:
    return await friends.invite(db, user, token, utcnow())


@router.post("/v1/friends/invites/{token}/accept", response_model=FriendListItem, response_model_exclude_none=True)
async def accept_friend_invite(token: LinkToken, user: CurrentUser, db: DbSession) -> FriendListItem:
    return await friends.accept(db, user, token, utcnow())


@router.post("/v1/friends/invites/{token}/decline", status_code=204)
async def decline_friend_invite(token: LinkToken, user: CurrentUser, db: DbSession) -> Response:
    await friends.decline(db, user, token)
    return Response(status_code=204)


@router.get("/v1/friends", response_model=FriendList, response_model_exclude_none=True)
async def list_friends(user: CurrentUser, db: DbSession) -> FriendList:
    return await friends.list_friends(db, user)


@router.get("/v1/friends/{userId:uuid}", response_model=FriendProfile, response_model_exclude_none=True)
async def get_friend_profile(
    friend_id: UserId,
    user: CurrentUser,
    db: DbSession,
    cursor: str | None = None,
    limit: t.Annotated[int, Query(ge=1, le=100)] = 20,
) -> FriendProfile:
    return await friends.profile(db, user, friend_id, cursor, limit, utcnow())


@router.delete("/v1/friends/{userId:uuid}", status_code=204)
async def remove_friend(friend_id: UserId, user: CurrentUser, db: DbSession) -> Response:
    await friends.remove(db, user, friend_id)
    return Response(status_code=204)
