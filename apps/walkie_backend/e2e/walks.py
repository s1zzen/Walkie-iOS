"""Шаг 5: прогулка (UC-16–UC-21, UC-37) против docker compose с fake-сервисами."""

import datetime as dt
import uuid

from common import Json, auth, built_route, client, draft, expect, generate, register_with_apple, user_in_branch


def _now(shift_s: int = 0) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=shift_s)).isoformat()


def _start(http_headers: dict[str, str], route_id: str, version: Json, kind: str = "regular") -> Json:
    return {
        "id": str(uuid.uuid4()),
        "route_id": route_id,
        "version_id": version["id"],
        "kind": kind,
        "started_at": _now(),
        "motion_permission": True,
    }


def _visit(version: Json, order: int, kind: str = "visited", shift_s: int = 60) -> Json:
    return {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "stop_order": order,
        "version_id": version["id"],
        "at": _now(shift_s),
        "dwell_s": 90,
        "accuracy_m": 8.5,
    }


def full_walk_rating_and_stats() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        route_id, version = built_route(http, token)
        body = _start(headers, route_id, version)
        walk = expect(http.post("/v1/walks", json=body, headers=headers), 201)
        assert walk["status"] == "in_progress" and walk["progress"]["visited_orders"] == [] and "k" not in walk  # type: ignore[index]
        assert expect(http.post("/v1/walks", json=body, headers=headers), 200)["id"] == walk["id"]
        expect(
            http.post("/v1/walks", json=dict(body, id=str(uuid.uuid4())), headers=headers), 409, "walk_already_active"
        )
        assert expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)["status"] == "in_progress"
        resume = expect(http.get("/v1/me/resume", headers=headers), 200)
        assert resume["kind"] == "active_walk" and resume["walk_id"] == walk["id"] and resume["route_id"] == route_id

        path = f"/v1/walks/{walk['id']}"
        stops: list[Json] = version["stops"]  # type: ignore[assignment]
        expect(
            http.post(f"{path}/checkpoints", json={"items": [_visit(version, 99)]}, headers=headers),
            422,
            "stop_not_in_version",
        )
        batch = {"items": [_visit(version, s["order"], shift_s=60 * int(str(s["order"]))) for s in stops]}  # type: ignore[call-overload]
        synced = expect(http.post(f"{path}/checkpoints", json=batch, headers=headers), 200)
        assert synced == expect(http.post(f"{path}/checkpoints", json=batch, headers=headers), 200), (
            "repeated batch is ignored"
        )
        assert synced["progress"] == {
            "visited_orders": [s["order"] for s in stops],
            "skipped_orders": [],
            "total": len(stops),
        }
        expect(
            http.post(
                f"/v1/routes/{route_id}/generations",
                json={"request_id": str(uuid.uuid4()), "kind": "alternative"},
                headers=headers,
            ),
            409,
            "walk_started",
        )
        expect(
            http.put(f"{path}/rating", json={"kind": "rating", "stars": 5}, headers=headers), 409, "walk_not_finished"
        )

        stats = {"duration_s": 5400, "distance_m": 4200, "steps": 6100, "visited_share": 1.0}
        finish = {"method": "all_points", "ended_at": _now(3600), "stats": stats}
        result = expect(http.post(f"{path}/finish", json=finish, headers=headers), 200)
        assert result["show_pro_offer"] is True and result["walk"]["status"] == "completed"  # type: ignore[index]
        assert expect(http.post(f"{path}/finish", json=finish, headers=headers), 200) == result
        route = expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)
        assert route["status"] == "completed" and route["last_walk"]["walk_id"] == walk["id"]  # type: ignore[index]

        rated = expect(
            http.put(f"{path}/rating", json={"kind": "rating", "stars": 4, "comment": "Хорошо"}, headers=headers), 200
        )
        assert rated["rating"] == 4 and rated["rating_comment"] == "Хорошо"
        rated = expect(http.put(f"{path}/rating", json={"kind": "rating", "stars": 5}, headers=headers), 200)
        assert rated["rating"] == 5 and "rating_comment" not in rated
        me = expect(http.get("/v1/me", headers=headers), 200)
        assert me["stats"] == {"walks_completed": 1, "distance_total_m": 4200, "steps_week": 0, "rating_avg": 5.0}, me
        item = expect(http.get("/v1/routes", params={"filter": "completed"}, headers=headers), 200)["items"][0]  # type: ignore[index]
        assert item["id"] == route_id and item["rating"] == 5 and item["visited_share"] == 1.0  # type: ignore[index]
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}

        # "Пройти снова": повторная прогулка, Pro больше не предлагается.
        again = expect(http.post("/v1/walks", json=_start(headers, route_id, version, "repeat"), headers=headers), 201)
        assert again["kind"] == "repeat"
        second = {
            "method": "finish_last_point",
            "ended_at": _now(1800),
            "stats": {"duration_s": 1800, "distance_m": 1000},
        }
        result = expect(http.post(f"/v1/walks/{again['id']}/finish", json=second, headers=headers), 200)
        assert result["show_pro_offer"] is False and result["walk"]["status"] == "completed"  # type: ignore[index]
        expect(http.get(f"/v1/walks/{again['id']}", headers=auth(register_with_apple(http)[0])), 404, "walk_not_found")


def interrupted_walk_with_return_and_reroute() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        route_id, version = built_route(http, token)
        stops: list[Json] = version["stops"]  # type: ignore[assignment]
        assert len(stops) >= 3, version["summary"]
        walk = expect(http.post("/v1/walks", json=_start(headers, route_id, version), headers=headers), 201)
        path = f"/v1/walks/{walk['id']}"
        batch = {"items": [_visit(version, 1, "skipped"), _visit(version, 2, shift_s=120)]}
        progress = expect(http.post(f"{path}/checkpoints", json=batch, headers=headers), 200)["progress"]
        assert progress == {"visited_orders": [2], "skipped_orders": [1], "total": len(stops)}

        third = stops[2]["place"]["location"]  # type: ignore[index]
        back = expect(http.post(f"{path}/return-path", json={"location": third, "at": _now(600)}, headers=headers), 200)
        assert back["to_order"] == 3 and len(back["leg"]["points"]) >= 2  # type: ignore[index, arg-type]

        track = {
            "points": [
                {"seq": i, "at": _now(i * 10), "location": third, "accuracy_m": 5.0, "steps_total": i * 15}
                for i in range(5)
            ]
        }
        expect(http.post(f"{path}/track", json=track, headers=headers), 204)
        expect(http.post(f"{path}/track", json=track, headers=headers), 204)

        request = {"request_id": str(uuid.uuid4()), "location": third, "at": _now(900)}
        rerouted = expect(http.post(f"{path}/reroutes", json=request, headers=headers), 201)
        assert rerouted["kind"] == "reroute" and rerouted["visited_stop_orders"] == [1]
        assert rerouted["stops"][0]["place"]["id"] == stops[1]["place"]["id"]  # type: ignore[index]
        assert len(rerouted["stops"]) >= 2 and rerouted["summary"]["places_count"] == len(rerouted["stops"])  # type: ignore[index, arg-type]
        assert expect(http.post(f"{path}/reroutes", json=request, headers=headers), 200) == rerouted
        state = expect(http.get(path, headers=headers), 200)
        assert state["version_id"] == rerouted["id"] and state["progress"]["visited_orders"] == [1]  # type: ignore[index]
        assert (
            expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)["latest_version"]["id"] == rerouted["id"]
        )  # type: ignore[index]
        late = {"request_id": str(uuid.uuid4()), "location": third, "at": _now(8 * 3600)}
        expect(http.post(f"{path}/reroutes", json=late, headers=headers), 422, "budget_exhausted")

        finish = {"method": "interrupted", "ended_at": _now(1200), "stats": {"duration_s": 1200, "distance_m": 900}}
        result = expect(http.post(f"{path}/finish", json=finish, headers=headers), 200)
        assert result["walk"]["status"] == "not_completed" and result["walk"]["finish_method"] == "interrupted"  # type: ignore[index]
        assert expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)["status"] == "not_completed"
        expect(
            http.post(f"{path}/return-path", json={"location": third, "at": _now()}, headers=headers),
            409,
            "walk_not_active",
        )
        # Офлайн-отметки после закрытия: раньше ended_at принимаются, позже – нет.
        late_batch = {"items": [_visit(rerouted, 2, shift_s=1000), _visit(rerouted, 3, shift_s=5000)]}
        progress = expect(http.post(f"{path}/checkpoints", json=late_batch, headers=headers), 200)["progress"]
        assert progress["visited_orders"] == [1, 2], progress  # type: ignore[index]
        expect(http.put(f"{path}/rating", json={"kind": "skip"}, headers=headers), 200)
        assert expect(http.get(path, headers=headers), 200)["rating_skipped"] is True


def resume_draft_steps() -> None:
    with client() as http:
        token = user_in_branch(http, "C1")
        headers = auth(token)
        route_id = str(uuid.uuid4())
        expect(http.post("/v1/routes", json={"id": route_id, "origin": "new_walk"}, headers=headers), 201)
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {
            "kind": "route_draft",
            "route_id": route_id,
            "step": "params",
        }
        start = {"location": {"lat": 55.7652, "lon": 37.5925}, "source": "current_location"}
        expect(http.patch(f"/v1/routes/{route_id}", json={"start": start, "budget_s": 5400}, headers=headers), 200)
        assert expect(http.get("/v1/me/resume", headers=headers), 200)["step"] == "context"
        state = expect(http.get(f"/v1/routes/{route_id}/context", headers=headers), 200)
        for question in state["definition"]["questions"]:  # type: ignore[index, union-attr]
            options = question["options"]  # type: ignore[index]
            expect(
                http.put(
                    f"/v1/routes/{route_id}/context/answers/{question['id']}",
                    json={"kind": "choice", "option_ids": [options[0]["id"]]},
                    headers=headers,
                ),
                200,
            )  # type: ignore[index]
        assert expect(http.get("/v1/me/resume", headers=headers), 200)["step"] == "generation"
        assert generate(http, token, route_id)["status"] == "succeeded"
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}, (
            "built route is not unfinished"
        )
        other = draft(http, token)
        expect(http.post(f"/v1/routes/{other}/abandon", headers=headers), 200)
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}


SCENARIOS = [full_walk_rating_and_stats, interrupted_walk_with_return_and_reroute, resume_draft_steps]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
