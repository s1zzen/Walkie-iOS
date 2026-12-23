"""Шаг 7: воркер – зависшие прогулки (6 ч) и одно напоминание об оценке; часы сдвигаются аргументом тика."""

import datetime as dt
import json
import subprocess

from common import auth, built_route, client, expect, user_in_branch
from sharing import _sql
from walks import _now, _start


def _tick(shift_s: int, keep_archive: bool = False) -> dict[str, int]:
    """Тик воркера в сдвинутом времени. Архив недели рейтинга, закрытый "из будущего", убирается:
    иначе текущая настоящая неделя остается закрытой для следующих прогонов."""
    now = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=shift_s)).isoformat()
    command = ["docker", "compose", "exec", "-T", "api", "python", "-m", "walkie_api.cli", "worker-tick", "--now", now]
    output = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    result: dict[str, int] = json.loads(output)
    if not keep_archive:
        _sql("delete from leaderboard_weeks where closed_at > now()")
    return result


def _reminders(walk_id: str) -> int:
    return int(_sql(f"select count(*) from notifications where type = 'rating_reminder' and target_id = '{walk_id}'"))


def stale_walk_closed_and_replaced() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        route_id, version = built_route(http, token)
        walk = expect(http.post("/v1/walks", json=_start(headers, route_id, version), headers=headers), 201)
        path = f"/v1/walks/{walk['id']}"
        _tick(5 * 3600)
        assert expect(http.get(path, headers=headers), 200)["status"] == "in_progress"
        _tick(7 * 3600)
        closed = expect(http.get(path, headers=headers), 200)
        assert closed["status"] == "not_completed" and closed["finish_method"] == "inactivity", closed
        assert expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)["status"] == "not_completed"
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}
        assert _reminders(str(walk["id"])) == 1, "server close reminds at once"
        _tick(9 * 3600)
        assert _reminders(str(walk["id"])) == 1, "only one reminder"

        # Поздний итог с устройства заменяет закрытие сервером.
        finish = {"method": "all_points", "ended_at": _now(3000), "stats": {"duration_s": 3000, "distance_m": 2500}}
        result = expect(http.post(f"{path}/finish", json=finish, headers=headers), 200)
        assert result["walk"]["status"] == "completed" and result["walk"]["finish_method"] == "all_points"  # type: ignore[index]
        assert expect(http.get(f"/v1/routes/{route_id}", headers=headers), 200)["status"] == "completed"
        again = {"method": "interrupted", "ended_at": _now(3100), "stats": {"duration_s": 3100, "distance_m": 2500}}
        assert expect(http.post(f"{path}/finish", json=again, headers=headers), 200) == result, "client result is final"


def rating_reminder_once_and_respects_settings() -> None:
    with client() as http:
        walks: dict[str, str] = {}
        for name, notify in (("unrated", True), ("rated", True), ("muted", False)):
            token = user_in_branch(http, "C0")
            headers = auth(token)
            if not notify:
                off = {"invites": True, "joint_routes": True, "rating_reminder": False, "weekly_results": True}
                expect(http.patch("/v1/me/settings", json={"notifications": off}, headers=headers), 200)
            route_id, version = built_route(http, token)
            walk = expect(http.post("/v1/walks", json=_start(headers, route_id, version), headers=headers), 201)
            finish = {
                "method": "finish_last_point",
                "ended_at": _now(),
                "stats": {"duration_s": 1800, "distance_m": 1500},
            }
            expect(http.post(f"/v1/walks/{walk['id']}/finish", json=finish, headers=headers), 200)
            if name == "rated":
                expect(
                    http.put(f"/v1/walks/{walk['id']}/rating", json={"kind": "rating", "stars": 4}, headers=headers),
                    200,
                )
            walks[name] = str(walk["id"])
        _tick(3600)
        assert all(_reminders(walk_id) == 0 for walk_id in walks.values()), "too early"
        _tick(3 * 3600)
        assert _reminders(walks["unrated"]) == 1 and _reminders(walks["rated"]) == 0 and _reminders(walks["muted"]) == 1
        # UC-36, шаг 2: выключенная категория отключает только push, запись в ленте остается.
        push = _sql(f"select push_status from notifications where target_id = '{walks['muted']}'")
        assert push == "skipped", push
        _tick(4 * 3600)
        assert _reminders(walks["unrated"]) == 1 and _reminders(walks["muted"]) == 1


SCENARIOS = [stale_walk_closed_and_replaced, rating_reminder_once_and_respects_settings]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
