"""Общее для e2e-сценариев: клиент к API в docker compose, проверки ответов, вход через fake Apple."""

import os
import uuid

import httpx
from pydantic import JsonValue

BASE_URL = os.environ.get("WALKIE_E2E_URL", "http://localhost:8000")
FAKE_EMAIL_CODE = os.environ.get("WALKIE_E2E_EMAIL_CODE", "123456")

Json = dict[str, JsonValue]


def client() -> httpx.Client:
    return httpx.Client(base_url=BASE_URL, timeout=30)


def expect(response: httpx.Response, status: int, code: str | None = None) -> Json:
    """Статус и, для ошибок, код problem+json; возвращает тело (пустой dict для 204)."""
    body: Json = response.json() if response.content else {}
    assert response.status_code == status, (
        f"{response.request.method} {response.request.url.path}: {response.status_code} {body}"
    )
    if code is not None:
        assert body.get("code") == code, f"expected code {code}, got {body}"
    return body


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_with_apple(http: httpx.Client, name: str = "Тест", acquisition: Json | None = None) -> tuple[str, Json]:
    """Новый пользователь через fake Apple, согласие и имя. Возвращает access token и сессию."""
    sub = uuid.uuid4().hex
    result = expect(
        http.post("/v1/auth/apple", json={"identity_token": f"fake-apple:{sub}", "device_id": str(uuid.uuid4())}),
        200,
    )
    assert result["status"] == "registration_required"
    session = expect(
        http.post(
            "/v1/auth/registrations",
            json={
                "registration_token": result["registration_token"],
                "consent_version": "1.0",
                "acquisition": acquisition or {"source": "unknown"},
            },
        ),
        201,
    )
    token = str(session["access_token"])
    expect(http.patch("/v1/me", json={"display_name": name}, headers=auth(token)), 200)
    return token, session


def register_with_email(http: httpx.Client) -> str:
    """Новый пользователь по почте (fake-код), без имени. Возвращает access token."""
    address = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
    device = str(uuid.uuid4())
    expect(
        http.post(
            "/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": str(uuid.uuid4())}
        ),
        202,
    )
    result = expect(
        http.post("/v1/auth/email/verify", json={"email": address, "code": FAKE_EMAIL_CODE, "device_id": device}), 200
    )
    session = expect(
        http.post(
            "/v1/auth/registrations",
            json={
                "registration_token": result["registration_token"],
                "consent_version": "1.0",
                "acquisition": {"source": "unknown"},
            },
        ),
        201,
    )
    return str(session["access_token"])


def confirm_profile(http: httpx.Client, token: str) -> None:
    """Анкета профиля: первые допустимые варианты на каждый вопрос, затем "Всё верно"."""
    headers = auth(token)
    definition = expect(http.get("/v1/questionnaires/profile", headers=headers), 200)
    questions: list[Json] = definition["questions"]  # type: ignore[assignment]
    for question in questions:
        options: list[Json] = question["options"]  # type: ignore[assignment]
        count = int(str(question.get("min_choices") or 1)) if question["type"] == "multi" else 1
        ids = [str(option["id"]) for option in options if not option.get("exclusive")][:count]
        if question["id"] == "P10":
            ids = ["from_3_to_5"]  # первый вариант "до 3 км" с 2 ч и обязательным кафе почти не оставляет вариантов
        body = {"kind": "choice", "option_ids": ids}
        expect(http.put(f"/v1/profile/answers/{question['id']}", json=body, headers=headers), 200)
    expect(http.post("/v1/profile/versions", json={"request_id": str(uuid.uuid4())}, headers=headers), 201)


def user_in_branch(http: httpx.Client, branch: str) -> str:
    """Пользователь в нужной ветке C (ветка – хеш user_id, поэтому регистрация до попадания) с анкетой."""
    for _ in range(40):
        token, _ = register_with_apple(http)
        if expect(http.get("/v1/me", headers=auth(token)), 200)["context_branch"] == branch:
            confirm_profile(http, token)
            return token
    raise AssertionError(f"no user landed in {branch}")


def draft(http: httpx.Client, token: str, start: Json | None = None, budget_s: int = 7200) -> str:
    """Черновик с параметрами: старт (по умолчанию центр fake-района) и бюджет."""
    route_id = str(uuid.uuid4())
    headers = auth(token)
    expect(http.post("/v1/routes", json={"id": route_id, "origin": "new_walk"}, headers=headers), 201)
    location = start or {"lat": 55.7652, "lon": 37.5925}
    params = {"start": {"location": location, "source": "current_location"}, "budget_s": budget_s}
    expect(http.patch(f"/v1/routes/{route_id}", json=params, headers=headers), 200)
    return route_id


def generate(http: httpx.Client, token: str, route_id: str, kind: str = "initial", **extra: str) -> Json:
    body = {"request_id": str(uuid.uuid4()), "kind": kind, **extra}
    return expect(http.post(f"/v1/routes/{route_id}/generations", json=body, headers=auth(token)), 202)


def built_route(http: httpx.Client, token: str) -> tuple[str, Json]:
    """Построенный маршрут: K1, контекст по ветке и initial. Возвращает id и версию."""
    route_id = draft(http, token)
    headers = auth(token)
    state = expect(http.get(f"/v1/routes/{route_id}/context", headers=headers), 200)
    for question in state["definition"]["questions"]:  # type: ignore[index, union-attr]
        expect(
            http.put(f"/v1/routes/{route_id}/context/answers/{question['id']}", json=_first(question), headers=headers),  # type: ignore[index, arg-type]
            200,
        )
    if state["flow"] == "phrase":
        expect(http.put(f"/v1/routes/{route_id}/context/phrase", json={"kind": "skip"}, headers=headers), 200)
    result = generate(http, token, route_id)
    assert result["status"] == "succeeded", result
    version = expect(http.get(f"/v1/routes/{route_id}/versions/{result['version_id']}", headers=headers), 200)
    return route_id, version


def _first(question: Json) -> Json:
    options: list[Json] = question["options"]  # type: ignore[assignment]
    count = int(str(question.get("min_choices") or 1)) if question["type"] == "multi" else 1
    return {"kind": "choice", "option_ids": [str(option["id"]) for option in options[:count]]}
