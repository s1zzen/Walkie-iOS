"""Варианты совместного маршрута (UC-31) и итог голосования (UC-33): версии маршрутов участников."""

import datetime as dt
import json
import uuid
import zoneinfo

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db import models
from walkie_api.db.models import GroupMemberRecord, GroupRecord, GroupVariantRecord, RouteVersionRecord
from walkie_api.integrations.catalog import CatalogUnavailable
from walkie_api.integrations.router import NoPath, RoutingUnavailable, plan_with_router, route_lines, shortest_path
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    FinishMode,
    Leg,
    MemberStatus,
    ProblemCode,
    RouteOrigin,
    RouteStatus,
    RouteVersion,
    SplitPath,
    VersionKind,
)
from walkie_api.services import generation, profile
from walkie_api.services.events import server_event
from walkie_api.services.providers import Providers
from walkie_api.settings import get_protocol
from walkie_core import base as core
from walkie_core.context.auto import infer_features
from walkie_core.context.merge import resolve_features
from walkie_core.experiment.assign import ContextBranch
from walkie_core.planning.joint import Member, plan_variants
from walkie_core.questionnaire.answers import Answer, AnswerKind, Answers


class NoVariants(Exception):
    pass


async def build_variants(
    db: AsyncSession,
    group: GroupRecord,
    members: list[GroupMemberRecord],
    providers: Providers,
    now: dt.datetime,
) -> int:
    """Варианты по анкетам заполнивших: до group_variants по group_variant_places мест. Возвращает их число."""
    protocol = get_protocol()
    ready = [member for member in members if member.status == MemberStatus.READY.value]
    start = _point(group.start["location"])
    try:
        places = await providers.catalog.near(db, start, protocol.radius_max_m)
    except CatalogUnavailable as exc:
        raise NoVariants("catalog_unavailable") from exc
    weather = await generation.weather_now(providers.weather, start)
    local_now = now.astimezone(zoneinfo.ZoneInfo(protocol.timezone))
    planners = []
    initiator_profile = None
    for member in ready:
        confirmed = await profile.confirmed(db, member.user_id)
        assert confirmed is not None
        if member.is_initiator:
            initiator_profile = confirmed
        features, _ = resolve_features(
            ContextBranch.C1,
            infer_features(confirmed.answers, local_now, weather),
            context_answers(member),
            None,
            protocol.phrase_confidence_min,
        )
        planners.append(Member(preferences=confirmed.preferences, features=features))
    assert initiator_profile is not None
    budget_s = group.budget_s
    try:
        results, builder = await plan_with_router(
            providers.router,
            protocol.tortuosity,
            lambda planner: plan_variants(
                planners, start, now, budget_s, places, protocol,
                planner, protocol.group_variants, protocol.group_variant_places,
            ),
        )
    except RoutingUnavailable as exc:
        raise NoVariants("routing_unavailable") from exc
    placeholder = models.Route(id=group.id)
    for number, result in enumerate(results, start=1):
        try:
            lines = await route_lines(providers.router, builder, result.route)
        except RoutingUnavailable as exc:
            raise NoVariants("routing_unavailable") from exc
        cards = await providers.catalog.cards(db, [stop.place.id for stop in result.route.stops])
        planned = generation.Plan(result=result, lines=lines, cards=cards, confirmed=initiator_profile)
        body = generation.version_body(uuid.uuid4(), placeholder, number, VersionKind.INITIAL, planned, now)
        db.add(
            GroupVariantRecord(
                group_id=group.id,
                number=number,
                body=body.model_dump(mode="json", exclude_none=True),
                places=[stop.place.model_dump(mode="json") for stop in result.route.stops],
                n_actual=result.n_actual,
                radius_m=result.radius_m,
                builder=result.route.builder,
            )
        )
    server_event(db, "group_variants_built", None, {"group_id": str(group.id), "joint": True, "count": len(results)})
    return len(results)


async def issue_routes(
    db: AsyncSession, group: GroupRecord, members: list[GroupMemberRecord], winner: GroupVariantRecord, now: dt.datetime
) -> None:
    """Итог: каждому заполнившему – свой маршрут с версией победившего варианта (joint, вне выборки)."""
    protocol = get_protocol()
    body = RouteVersion.model_validate_json(json.dumps(winner.body))
    for member in members:
        if member.status != MemberStatus.READY.value:
            continue
        route = models.Route(
            id=uuid.uuid4(),
            user_id=member.user_id,
            origin=RouteOrigin.NEW_WALK.value,
            k=protocol.group_variant_places,
            status=RouteStatus.BUILT.value,
            joint=True,
            group_id=group.id,
            start=group.start,
            finish=member.finish,
            budget_s=group.budget_s,
            alternatives_used=0,
            created_at=now,
            updated_at=now,
        )
        db.add(route)
        confirmed = await profile.confirmed(db, member.user_id)
        version_id = uuid.uuid4()
        own = body.model_copy(update={"id": version_id, "route_id": route.id, "number": 1, "created_at": now})
        db.add(
            RouteVersionRecord(
                id=version_id,
                route_id=route.id,
                number=1,
                kind=VersionKind.INITIAL.value,
                n_actual=winner.n_actual,
                radius_m=winner.radius_m,
                profile_version=confirmed.number if confirmed else 0,
                builder=winner.builder,
                protocol_version=protocol.version,
                body=own.model_dump(mode="json", exclude_none=True),
                places=list(winner.places),
                created_at=now,
            )
        )
        member.route_id = route.id


async def split(
    db: AsyncSession, member: GroupMemberRecord, version: RouteVersion, providers: Providers
) -> SplitPath | None:
    """UC-33, шаг 3: точка отделения и путь до своего финиша."""
    if not member.finish or member.finish.get("mode") != FinishMode.POINT.value:
        return None
    finish = _point(member.finish["location"])
    stops = [core.LatLon(lat=stop.place.location.lat, lon=stop.place.location.lon) for stop in version.stops]
    try:
        index, path = await shortest_path(providers.router, [(stop, finish) for stop in stops])
    except NoPath as exc:
        raise ApiProblem(ProblemCode.FINISH_UNREACHABLE, 422) from exc
    except RoutingUnavailable as exc:
        raise ApiProblem(ProblemCode.ROUTING_UNAVAILABLE, 503) from exc
    after = index + 1
    speed = get_protocol().default_speed_kmh / 3.6
    return SplitPath(
        after_order=after,
        location=generation.to_point(stops[index]),
        leg=Leg(
            from_order=after,
            to_order=after + 1,
            distance_m=round(path.distance_m),
            duration_s=round(path.distance_m / speed),
            points=[generation.to_point(point) for point in path.points],
        ),
    )


def context_answers(member: GroupMemberRecord) -> Answers:
    stored = member.context or {}
    answers = {}
    for question_id, value in stored.items():
        assert isinstance(value, dict)
        options = value.get("option_ids") or []
        assert isinstance(options, list)
        answers[question_id] = Answer(
            question_id=question_id, kind=AnswerKind(str(value["kind"])), option_ids=tuple(str(o) for o in options)
        )
    return answers


async def variants(db: AsyncSession, group_id: uuid.UUID) -> list[GroupVariantRecord]:
    return list(
        await db.scalars(
            select(GroupVariantRecord)
            .where(GroupVariantRecord.group_id == group_id)
            .order_by(GroupVariantRecord.number)
        )
    )


def _point(value: JsonValue) -> core.LatLon:
    assert isinstance(value, dict)
    lat, lon = value["lat"], value["lon"]
    assert isinstance(lat, int | float) and isinstance(lon, int | float)
    return core.LatLon(lat=float(lat), lon=float(lon))
