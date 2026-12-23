from fastapi import APIRouter, Response

from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import EventBatch
from walkie_api.security import DbSession, OptionalUser
from walkie_api.services.events import ingest_client_events

router = APIRouter(tags=["telemetry"], route_class=ContractRoute)


@router.post("/v1/events", status_code=204)
async def ingest_events(batch: EventBatch, user: OptionalUser, session: DbSession) -> Response:
    await ingest_client_events(session, user, batch.events)
    return Response(status_code=204)
