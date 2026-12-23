"""Шаг 8в: совместный маршрут – набор, варианты, голосование, итог, совместная прогулка, сроки воркера.

Запуск с WALKIE_SOCIAL_ENABLED=true.
"""

import uuid

import httpx
from common import Json, auth, client, confirm_profile, expect, register_with_apple
from friends import _befriend
from sharing import _sql
from walks import _now
from worker import _tick

START = {"location": {"lat": 55.7652, "lon": 37.5925}, "source": "map_pin", "title": "Патриаршие"}
HOUR = 3600


def _person(http: httpx.Client, name: str) -> str:
    token, _ = register_with_apple(http, name)
    confirm_profile(http, token)
    return token


def _id(http: httpx.Client, token: str) -> str:
    return str(expect(http.get("/v1/me", headers=auth(token)), 200)["id"])


def _participation(http: httpx.Client, token: str, group_id: str | None = None, finish: Json | None = None) -> Json:
    params = {"group_id": group_id} if group_id else {}
    definition = expect(http.get("/v1/groups/context-questionnaire", params=params, headers=auth(token)), 200)
    questions: list[Json] = definition["questions"]  # type: ignore[assignment]
    assert [q["id"] for q in questions] == ["K2", "K3", "K4", "K5"], "K1 is not asked in groups"
    context: Json = {}
    for question in questions:
        options: list[Json] = question["options"]  # type: ignore[assignment]
        count = int(str(question.get("min_choices") or 1))
        context[str(question["id"])] = {
            "kind": "choice",
            "option_ids": [str(o["id"]) for o in options if not o.get("exclusive")][:count],
        }
    return {"context": context, "finish": finish or {"mode": "none"}}


def _group(http: httpx.Client, initiator: str, members: list[str], budget_s: int = 2 * HOUR) -> tuple[str, Json]:
    group_id = str(uuid.uuid4())
    body = {
        "id": group_id,
        "member_ids": [_id(http, m) for m in members],
        "start": START,
        "budget_s": budget_s,
        "participation": _participation(http, initiator),
    }
    group = expect(http.post("/v1/groups", json=body, headers=auth(initiator)), 201)
    assert expect(http.post("/v1/groups", json=body, headers=auth(initiator)), 200)["id"] == group_id
    return group_id, group


def vote_decide_and_walk() -> None:
    with client() as http:
        anna, boris, carl = _person(http, "Аня"), _person(http, "Боря"), _person(http, "Карл")
        _befriend(http, anna, boris)
        _befriend(http, anna, carl)
        group_id, group = _group(http, anna, [boris, carl])
        assert group["status"] == "collecting" and group["ready_count"] == 1 and len(group["members"]) == 3  # type: ignore[arg-type]
        assert group["members"][0]["is_initiator"] is True and "collect_until" in group  # type: ignore[index]
        path = f"/v1/groups/{group_id}"

        invite = expect(http.get("/v1/notifications", headers=auth(boris)), 200)["items"][0]  # type: ignore[index]
        assert invite["type"] == "group_invite" and invite["target"] == {"screen": "group", "id": group_id}  # type: ignore[index]
        seen = expect(http.get(path, headers=auth(boris)), 200)
        assert seen["can_join"] is True and seen["start"]["title"] == "Патриаршие"  # type: ignore[index]

        own_finish = {"mode": "point", "location": {"lat": 55.7600, "lon": 37.6000}}
        joined = expect(
            http.put(
                f"{path}/participation", json=_participation(http, boris, group_id, own_finish), headers=auth(boris)
            ),
            200,
        )
        assert joined["status"] == "collecting" and joined["ready_count"] == 2
        assert [m["own_finish"] for m in joined["members"] if m["user"]["display_name"] == "Боря"] == [True]  # type: ignore[union-attr, index]
        declined = expect(http.post(f"{path}/decline", headers=auth(carl)), 200)
        assert declined["status"] == "voting", declined
        status = [n["title"] for n in expect(http.get("/v1/notifications", headers=auth(anna)), 200)["items"]]  # type: ignore[index, union-attr]
        assert "Карл не пойдет" in status and "Голосование началось" in status, status
        assert expect(http.get("/v1/notifications", headers=auth(boris)), 200)["items"][-1]["is_actual"] is False  # type: ignore[index]
        expect(
            http.put(f"{path}/participation", json=_participation(http, carl, group_id), headers=auth(carl)),
            409,
            "group_closed",
        )

        variants = expect(http.get(f"{path}/variants", headers=auth(anna)), 200)
        count = len(variants["variants"])  # type: ignore[arg-type]
        assert 2 <= count <= 5 and variants["members_count"] == 2 and variants["not_voted_count"] == 2, variants
        sets = {tuple(s["place"]["id"] for s in v["version"]["stops"]) for v in variants["variants"]}  # type: ignore[index, union-attr]
        assert len(sets) == count, "variants differ"
        assert all(v["version"]["summary"]["places_count"] <= 5 for v in variants["variants"])  # type: ignore[index, union-attr]
        expect(http.get(f"{path}/variants", headers=auth(carl)), 409, "group_not_voting")
        if count < 5:
            expect(
                http.put(f"{path}/vote", json={"variant_number": count + 1}, headers=auth(anna)),
                422,
                "variant_not_found",
            )
        voted = expect(http.put(f"{path}/vote", json={"variant_number": 1}, headers=auth(anna)), 200)
        assert (
            voted["my_vote"] == 1
            and voted["not_voted_count"] == 1
            and set(voted["variants"][0]) == {"number", "version"}
        )  # type: ignore[index, arg-type]
        expect(http.get(f"{path}/result", headers=auth(anna)), 409, "group_not_decided")
        expect(http.put(f"{path}/vote", json={"variant_number": 2}, headers=auth(boris)), 200)

        # Ничья 1:1 – побеждает голос инициатора.
        mine = expect(http.get(f"{path}/result", headers=auth(boris)), 200)
        assert mine["winner_number"] == 1 and sorted(v["votes"] for v in mine["votes"])[-2:] == [1, 1], mine  # type: ignore[union-attr, index]
        split = mine["my_split"]
        assert split["after_order"] >= 1 and split["leg"]["points"][-1] == own_finish["location"], split  # type: ignore[index]
        anna_result = expect(http.get(f"{path}/result", headers=auth(anna)), 200)
        assert "my_split" not in anna_result and anna_result["route_id"] != mine["route_id"]
        assert anna_result["version"]["stops"] == mine["version"]["stops"]  # type: ignore[index]
        decided = expect(http.get(path, headers=auth(anna)), 200)
        assert decided["status"] == "decided" and decided["route_id"] == anna_result["route_id"]
        route = expect(http.get(f"/v1/routes/{mine['route_id']}", headers=auth(boris)), 200)
        assert route["joint"] is True and route["group_id"] == group_id and route["status"] == "built"

        for token, result in ((anna, anna_result), (boris, mine)):
            version: Json = result["version"]  # type: ignore[assignment]
            start = {
                "id": str(uuid.uuid4()),
                "route_id": result["route_id"],
                "version_id": version["id"],
                "kind": "regular",
                "started_at": _now(),
                "motion_permission": True,
            }
            expect(http.post("/v1/walks", json=start, headers=auth(token)), 422, "validation_error")
            expect(
                http.post("/v1/walks", json=dict(start, kind="joint", group_id=str(uuid.uuid4())), headers=auth(token)),
                404,
                "group_not_found",
            )
            walk = expect(
                http.post("/v1/walks", json=dict(start, kind="joint", group_id=group_id), headers=auth(token)), 201
            )
            assert walk["kind"] == "joint" and walk["group_id"] == group_id
            finish = {
                "method": "all_points",
                "ended_at": _now(3000),
                "stats": {"duration_s": 3000, "distance_m": 2500, "visited_share": 1.0},
            }
            expect(http.post(f"/v1/walks/{walk['id']}/finish", json=finish, headers=auth(token)), 200)
        _tick(0)
        assert expect(http.get(path, headers=auth(anna)), 200)["status"] == "finished"
        joint = _sql(
            f"select payload->>'joint' from events where type = 'walk_start' and payload->>'walk_id' = '{walk['id']}'"
        )
        assert joint == "true"


def rules_and_errors() -> None:
    with client() as http:
        anna, boris, carl = _person(http, "Аня"), _person(http, "Боря"), _person(http, "Карл")
        _befriend(http, anna, boris)
        _befriend(http, anna, carl)
        stranger = _person(http, "Чужой")
        body = {
            "id": str(uuid.uuid4()),
            "member_ids": [_id(http, stranger)],
            "start": START,
            "budget_s": 2 * HOUR,
            "participation": _participation(http, anna),
        }
        expect(http.post("/v1/groups", json=body, headers=auth(anna)), 422, "not_a_friend")
        extra = [_person(http, f"Друг {i}") for i in range(2)]
        for friend in extra:
            _befriend(http, anna, friend)
        too_many = dict(body, member_ids=[_id(http, t) for t in (boris, carl, *extra)])
        expect(http.post("/v1/groups", json=too_many, headers=auth(anna)), 422, "group_too_large")
        expect(
            http.post("/v1/groups", json=dict(body, member_ids=[_id(http, boris)], budget_s=60), headers=auth(anna)),
            422,
            "budget_out_of_range",
        )
        newbie, _ = register_with_apple(http, "Новичок")
        _befriend(http, newbie, boris)
        expect(
            http.post("/v1/groups", json=dict(body, member_ids=[_id(http, boris)]), headers=auth(newbie)),
            409,
            "profile_incomplete",
        )
        bad = _participation(http, anna)
        bad["context"]["K2"] = {"kind": "choice", "option_ids": ["nope"]}  # type: ignore[index]
        expect(
            http.post(
                "/v1/groups", json=dict(body, member_ids=[_id(http, boris)], participation=bad), headers=auth(anna)
            ),
            422,
            "answer_invalid",
        )

        group_id, _ = _group(http, anna, [boris, carl])
        path = f"/v1/groups/{group_id}"
        expect(http.get(path, headers=auth(stranger)), 404, "group_not_found")
        expect(http.post(f"{path}/start", headers=auth(anna)), 409, "group_not_ready")
        expect(http.post(f"{path}/start", headers=auth(boris)), 403, "not_initiator")
        expect(http.put(f"{path}/participation", json=_participation(http, boris, group_id), headers=auth(boris)), 200)
        expect(http.post(f"{path}/leave", headers=auth(anna)), 409, "initiator_cannot_leave")
        started = expect(http.post(f"{path}/start", headers=auth(anna)), 200)
        assert started["status"] == "voting"
        closed = [n["title"] for n in expect(http.get("/v1/notifications", headers=auth(carl)), 200)["items"]]  # type: ignore[index, union-attr]
        assert "Набор в группу закрыт" in closed
        left = expect(http.post(f"{path}/leave", headers=auth(boris)), 200)
        assert left["status"] == "cancelled", "fewer than two ready"
        expect(http.post(f"{path}/cancel", headers=auth(anna)), 409, "group_closed")

        group_id, _ = _group(http, anna, [boris])
        expect(http.post(f"/v1/groups/{group_id}/cancel", headers=auth(boris)), 403, "not_initiator")
        assert expect(http.post(f"/v1/groups/{group_id}/cancel", headers=auth(anna)), 200)["status"] == "cancelled"
        expect(
            http.put(
                f"/v1/groups/{group_id}/participation", json=_participation(http, boris, group_id), headers=auth(boris)
            ),
            409,
            "group_closed",
        )

        # Удаление из друзей отменяет приглашение в набираемую группу.
        group_id, _ = _group(http, anna, [boris, carl])
        expect(http.delete(f"/v1/friends/{_id(http, carl)}", headers=auth(anna)), 204)
        members = expect(http.get(f"/v1/groups/{group_id}", headers=auth(anna)), 200)["members"]
        assert [m["status"] for m in members if m["user"]["display_name"] == "Карл"] == ["declined"]  # type: ignore[index, union-attr]


def worker_deadlines() -> None:
    with client() as http:
        anna, boris = _person(http, "Аня"), _person(http, "Боря")
        _befriend(http, anna, boris)
        lonely, _ = _group(http, anna, [boris])
        title = "Тебя ждут в совместном маршруте"
        reminded = f"select count(*) from notifications where target_id = '{lonely}' and title = '{title}'"
        _tick(5 * HOUR)
        reminders = _sql(reminded)
        assert reminders == "1", reminders
        _tick(6 * HOUR)
        assert _sql(reminded) == "1"
        _tick(25 * HOUR)
        assert expect(http.get(f"/v1/groups/{lonely}", headers=auth(anna)), 200)["status"] == "cancelled"

        voting, _ = _group(http, anna, [boris])
        expect(
            http.put(
                f"/v1/groups/{voting}/participation", json=_participation(http, boris, voting), headers=auth(boris)
            ),
            200,
        )
        assert expect(http.get(f"/v1/groups/{voting}", headers=auth(anna)), 200)["status"] == "voting"
        expect(http.put(f"/v1/groups/{voting}/vote", json={"variant_number": 2}, headers=auth(boris)), 200)
        _tick(13 * HOUR)
        assert expect(http.get(f"/v1/groups/{voting}", headers=auth(anna)), 200)["status"] == "cancelled", (
            "one vote is below the minimum"
        )


SCENARIOS = [vote_decide_and_walk, rules_and_errors, worker_deadlines]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
