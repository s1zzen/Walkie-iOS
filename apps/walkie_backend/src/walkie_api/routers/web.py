"""S-44 и apple-app-site-association: отдаются по адресу универсальной ссылки, в JSON API не входят."""

import functools
import html

from fastapi import APIRouter, Path
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import AnyUrl

from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import PublicInvite, PublicSharedRoute, Status2
from walkie_api.security import DbSession
from walkie_api.services import sharing
from walkie_api.settings import get_settings
from walkie_core.questionnaire.definitions import profile_questionnaire

router = APIRouter(include_in_schema=False)

INTERESTS_QUESTION = "P2"
NOT_FOUND = "Ссылка не найдена или больше не действует."


@router.get("/.well-known/apple-app-site-association")
async def apple_app_site_association() -> JSONResponse:
    settings = get_settings()
    app_id = f"{settings.apple_team_id}.{settings.app_bundle_id}"
    paths = [f"/{sharing.ROUTE_PATH}/*", f"/{sharing.INVITE_PATH}/*"]
    return JSONResponse({"applinks": {"apps": [], "details": [{"appID": app_id, "paths": paths}]}})


@router.get(f"/{sharing.ROUTE_PATH}/{{token}}", response_class=HTMLResponse)
async def route_page(db: DbSession, token: str = Path(min_length=8, max_length=64)) -> HTMLResponse:
    try:
        route = await sharing.public_route(db, token)
    except ApiProblem:
        return HTMLResponse(_page("Walkie", f"<p>{NOT_FOUND}</p>", None), status_code=404)
    return HTMLResponse(_page(f"{route.sender_name} делится прогулкой", _route_body(route), route.testflight_url))


@router.get(f"/{sharing.INVITE_PATH}/{{token}}", response_class=HTMLResponse)
async def invite_page(db: DbSession, token: str = Path(min_length=8, max_length=64)) -> HTMLResponse:
    try:
        invite = await sharing.public_invite(db, token)
    except ApiProblem:
        return HTMLResponse(_page("Walkie", f"<p>{NOT_FOUND}</p>", None), status_code=404)
    return HTMLResponse(_page(f"{invite.inviter_name} зовёт тебя гулять", _invite_body(invite), invite.testflight_url))


def _route_body(route: PublicSharedRoute) -> str:
    titles = _interest_titles()
    minutes, km = round(route.duration_s / 60), route.distance_m / 1000
    chips = f"<p class=chips><span>{minutes} мин</span><span>{km:.1f} км</span></p>"
    items = "".join(
        f"<li><b>{html.escape(place.name)}</b><small>{html.escape(titles.get(place.interest.value, ''))}</small></li>"
        for place in route.places
    )
    title = f"<h2>{html.escape(route.title)}</h2>" if route.title else ""
    return f"{title}{chips}<ol>{items}</ol>"


def _invite_body(invite: PublicInvite) -> str:
    if invite.status is Status2.EXPIRED:
        return "<p>Ссылка-приглашение просрочена. Попроси друга прислать новую.</p>"
    steps = ("Установи Walkie", "Открой эту ссылку ещё раз", "Прими заявку в друзья")
    return "<ol>" + "".join(f"<li>{step}</li>" for step in steps) + "</ol>"


def _page(heading: str, body: str, testflight_url: AnyUrl | None) -> str:
    install = (
        f'<a class=primary href="{html.escape(str(testflight_url))}">Установить через TestFlight</a>'
        if testflight_url
        else ""
    )
    return f"""<!doctype html>
<html lang=ru><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Walkie</title><style>
body{{margin:0;font:16px/1.4 -apple-system,system-ui,sans-serif;background:#5b3df5;color:#fff}}
main{{max-width:480px;margin:0 auto;padding:32px 20px}}h1{{font-size:26px}}ol{{padding-left:22px}}
li{{margin:10px 0}}li small{{display:block;opacity:.75}}
.chips span{{background:#fff3;border-radius:12px;padding:4px 10px;margin-right:8px}}a{{color:#fff}}
.primary{{display:block;text-align:center;background:#fff;color:#5b3df5;border-radius:14px;padding:14px;
margin:24px 0 12px;text-decoration:none;font-weight:600}}
</style></head><body><main><p><b>Walkie</b></p><h1>{html.escape(heading)}</h1>{body}{install}
<p><small>Уже установлено? Открой эту ссылку ещё раз – она откроется в приложении.</small></p></main></body></html>"""


@functools.cache
def _interest_titles() -> dict[str, str]:
    question = profile_questionnaire().question(INTERESTS_QUESTION)
    assert question is not None
    return {option.id: option.title for option in question.options}
