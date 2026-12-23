import typing as t

from fastapi import APIRouter, Depends, Query, Response

from walkie_api.clock import utcnow
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import DailyStepsBatch, Leaderboard, Metric
from walkie_api.security import CurrentUser, DbSession, require_social
from walkie_api.services import leaderboard

router = APIRouter(tags=["leaderboard"], route_class=ContractRoute, dependencies=[Depends(require_social)])


@router.put("/v1/me/steps", status_code=204)
async def put_daily_steps(batch: DailyStepsBatch, user: CurrentUser, db: DbSession) -> Response:
    await leaderboard.put_steps(db, user, batch, utcnow())
    return Response(status_code=204)


@router.get("/v1/leaderboard", response_model=Leaderboard)
async def get_leaderboard(
    user: CurrentUser,
    db: DbSession,
    metric: Metric,
    week: t.Annotated[str | None, Query(pattern=r"^\d{4}-W\d{2}$")] = None,
) -> Leaderboard:
    return await leaderboard.get(db, user, metric, week, utcnow())
