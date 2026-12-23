import uuid

from pydantic import JsonValue
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db.models import Event, User
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import ClientEvent, ProblemCode

CLIENT = "client"
SERVER = "server"
# События до входа, которые принимаются без токена (onboarding и экран входа).
ANONYMOUS_TYPES = frozenset({"onboarding_shown", "login_screen_shown", "login_method_selected"})


async def ingest_client_events(session: AsyncSession, user: User | None, events: list[ClientEvent]) -> None:
    """Пачка клиентских событий; повтор id игнорируется, user_id и ветку C дописывает сервер."""
    rows = []
    for event in events:
        if user is None and (event.type.value not in ANONYMOUS_TYPES or event.install_id is None):
            raise ApiProblem(ProblemCode.UNAUTHORIZED, 401, detail=f"event {event.type.value} requires a token")
        rows.append(
            {
                "id": event.id,
                "type": event.type.value,
                "source": CLIENT,
                "user_id": user.id if user else None,
                "install_id": event.install_id,
                "context_branch": user.context_branch if user else None,
                "route_id": event.route_id,
                "route_version_id": event.route_version_id,
                "walk_id": event.walk_id,
                "group_id": event.group_id,
                "screen": event.screen,
                "is_internal": user.is_internal if user else False,
                "device_ts": event.device_ts,
                "payload": event.payload,
            }
        )
    await session.execute(insert(Event).values(rows).on_conflict_do_nothing(index_elements=[Event.id]))
    await session.commit()


def server_event(
    session: AsyncSession,
    type_: str,
    user: User | None,
    payload: dict[str, JsonValue] | None = None,
    route_id: uuid.UUID | None = None,
    k: int | None = None,
) -> None:
    """Серверное событие в той же транзакции, что и изменение данных; коммит – на стороне сервиса."""
    session.add(
        Event(
            id=uuid.uuid4(),
            type=type_,
            source=SERVER,
            user_id=user.id if user else None,
            context_branch=user.context_branch if user else None,
            is_internal=user.is_internal if user else False,
            route_id=route_id,
            k=k,
            payload=payload or {},
        )
    )
