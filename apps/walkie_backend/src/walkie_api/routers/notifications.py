import typing as t
import uuid

from fastapi import APIRouter, Depends, Path, Query, Response

from walkie_api.clock import utcnow
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import DeviceRegistration, MarkReadRequest, NotificationList, UnreadCount
from walkie_api.security import CurrentUser, DbSession, require_social
from walkie_api.services import notifications

router = APIRouter(tags=["notifications"], route_class=ContractRoute, dependencies=[Depends(require_social)])

DeviceId = t.Annotated[uuid.UUID, Path(alias="deviceId")]


@router.put("/v1/me/devices/{deviceId}", status_code=204)
async def register_device(
    device_id: DeviceId, registration: DeviceRegistration, user: CurrentUser, db: DbSession
) -> Response:
    await notifications.register_device(db, user, device_id, registration, utcnow())
    return Response(status_code=204)


@router.delete("/v1/me/devices/{deviceId}", status_code=204)
async def unregister_device(device_id: DeviceId, user: CurrentUser, db: DbSession) -> Response:
    await notifications.unregister_device(db, user, device_id)
    return Response(status_code=204)


@router.get("/v1/notifications", response_model=NotificationList, response_model_exclude_none=True)
async def list_notifications(
    user: CurrentUser,
    db: DbSession,
    cursor: str | None = None,
    limit: t.Annotated[int, Query(ge=1, le=100)] = 20,
) -> NotificationList:
    return await notifications.list_notifications(db, user, cursor, limit)


@router.get("/v1/notifications/unread-count", response_model=UnreadCount)
async def get_unread_count(user: CurrentUser, db: DbSession) -> UnreadCount:
    return await notifications.unread_count(db, user)


@router.post("/v1/notifications/read", response_model=UnreadCount)
async def mark_notifications_read(request: MarkReadRequest, user: CurrentUser, db: DbSession) -> UnreadCount:
    return await notifications.mark_read(db, user, request, utcnow())
