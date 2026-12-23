import json
import logging
import uuid

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import CorrectionRecord, User
from walkie_api.integrations.llm import LlmUnavailable, ParsedConstraint, ParsedCorrection, TextParser
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    Correction,
    CorrectionConstraint,
    CorrectionConstraintKind,
    CorrectionRequest,
    InterestId,
    ProblemCode,
    Status1,
)
from walkie_api.services import routes
from walkie_api.services.events import server_event
from walkie_api.services.generation import WALKED

logger = logging.getLogger(__name__)


async def create(
    db: AsyncSession, user: User, route_id: uuid.UUID, request: CorrectionRequest, parser: TextParser
) -> tuple[Correction, bool]:
    """UC-15, шаги 3–6: текст → ограничения для "Мы поняли так". Возвращает корректировку и признак создания."""
    route = await routes.owned(db, user, route_id)
    existing = await db.get(CorrectionRecord, request.id)
    if existing is not None:
        if existing.route_id != route.id:
            raise ApiProblem(ProblemCode.ID_CONFLICT, 409)
        return _view(existing), False
    latest = await routes.latest_version(db, route.id)
    if latest is None:
        raise ApiProblem(ProblemCode.ROUTE_NOT_BUILT, 409)
    if route.status in WALKED:
        raise ApiProblem(ProblemCode.WALK_STARTED, 409)
    try:
        parsed = await parser.correction(request.text, latest.summary.places_count)
    except LlmUnavailable as exc:
        logger.warning("correction parse failed: %s", exc)
        parsed = ParsedCorrection()
    record = CorrectionRecord(
        id=request.id,
        route_id=route.id,
        version_id=request.version_id,
        text=request.text,
        from_chip=bool(request.from_chip),
        status=(Status1.UNDERSTOOD if parsed.constraints else Status1.NOT_UNDERSTOOD).value,
        constraints=[constraint.model_dump(mode="json") for constraint in parsed.constraints],
        places_count_request=parsed.places_count_request,
        created_at=utcnow(),
    )
    db.add(record)
    constraints: list[JsonValue] = list(record.constraints)
    server_event(
        db,
        "route_correct",
        user,
        {
            "correction_id": str(record.id),
            "text": record.text,
            "status": record.status,
            "constraints": constraints,
        },
        route_id=route.id,
        k=route.k,
    )
    if parsed.places_count_request is not None:
        server_event(
            db, "places_count_request", user, {"requested": parsed.places_count_request}, route_id=route.id, k=route.k
        )
    correction = _view(record)
    await db.commit()
    return correction, True


def _view(record: CorrectionRecord) -> Correction:
    constraints = [ParsedConstraint.model_validate_json(json.dumps(item)) for item in record.constraints]
    return Correction(
        id=record.id,
        route_id=record.route_id,
        version_id=record.version_id,
        status=Status1(record.status),
        constraints=[
            CorrectionConstraint(
                kind=CorrectionConstraintKind(constraint.kind.value),
                text=constraint.text,
                interest=InterestId(constraint.interest.value) if constraint.interest else None,
                stop_order=constraint.stop_order,
            )
            for constraint in constraints
        ],
    )
