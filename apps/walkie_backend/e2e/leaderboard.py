"""Шаг 8б: суточные шаги и недельный рейтинг друзей. Запуск с WALKIE_SOCIAL_ENABLED=true."""

import datetime as dt
import random

from common import auth, built_route, client, expect, register_with_apple, user_in_branch
from friends import _befriend
from sharing import _sql
from walks import _now, _start
from worker import _tick

MSK = dt.timezone(dt.timedelta(hours=3))
JOIN = {"leaderboard_enabled": True}


def _today() -> dt.date:
    return dt.datetime.now(MSK).date()


def steps_and_live_week() -> None:
    with client() as http:
        anna = user_in_branch(http, "C0")
        expect(http.patch("/v1/me", json={"display_name": "Аня"}, headers=auth(anna)), 200)
        boris, _ = register_with_apple(http, "Боря")
        carl, _ = register_with_apple(http, "Карл")
        _befriend(http, anna, boris)
        _befriend(http, anna, carl)
        today = str(_today())
        expect(
            http.put("/v1/me/steps", json={"days": [{"date": today, "steps": 1}]}, headers=auth(anna)),
            409,
            "leaderboard_not_joined",
        )
        expect(
            http.get("/v1/leaderboard", params={"metric": "steps"}, headers=auth(anna)), 409, "leaderboard_not_joined"
        )
        for token in (anna, boris):
            expect(http.patch("/v1/me/settings", json=JOIN, headers=auth(token)), 200)

        expect(http.put("/v1/me/steps", json={"days": [{"date": today, "steps": 8000}]}, headers=auth(anna)), 204)
        expect(http.put("/v1/me/steps", json={"days": [{"date": today, "steps": 70000}]}, headers=auth(boris)), 204)
        board = expect(http.get("/v1/leaderboard", params={"metric": "steps"}, headers=auth(anna)), 200)
        values = [(e["user"]["display_name"], e["value"], e["rank"], e["is_me"]) for e in board["entries"]]  # type: ignore[index, union-attr]
        assert values == [("Аня", 8000, 1, True), ("Боря", 0, 2, False)], values
        expect(http.put("/v1/me/steps", json={"days": [{"date": today, "steps": 12000}]}, headers=auth(boris)), 204)
        board = expect(http.get("/v1/leaderboard", params={"metric": "steps"}, headers=auth(anna)), 200)
        values = [(e["user"]["display_name"], e["value"], e["rank"]) for e in board["entries"]]  # type: ignore[index, union-attr]
        assert values == [("Боря", 12000, 1), ("Аня", 8000, 2)], "flagged replaced, Карл not joined"
        assert (
            board["closed"] is False
            and board["week"] == f"{_today().isocalendar()[0]}-W{_today().isocalendar()[1]:02d}"
        )
        assert board["period_start"] <= today <= board["period_end"]  # type: ignore[operator]
        assert expect(http.get("/v1/me", headers=auth(anna)), 200)["stats"]["steps_week"] == 8000  # type: ignore[index]

        route_id, version = built_route(http, anna)
        walk = expect(http.post("/v1/walks", json=_start(auth(anna), route_id, version), headers=auth(anna)), 201)
        finish = {"method": "all_points", "ended_at": _now(60), "stats": {"duration_s": 3600, "distance_m": 3000}}
        expect(http.post(f"/v1/walks/{walk['id']}/finish", json=finish, headers=auth(anna)), 200)
        walks = expect(http.get("/v1/leaderboard", params={"metric": "walks"}, headers=auth(boris)), 200)
        assert [(e["user"]["display_name"], e["value"]) for e in walks["entries"]] == [("Аня", 1), ("Боря", 0)]  # type: ignore[index, union-attr]

        future = str(_today() + dt.timedelta(days=1))
        old = str(_today() - dt.timedelta(days=15))
        expect(
            http.put("/v1/me/steps", json={"days": [{"date": future, "steps": 1}]}, headers=auth(anna)),
            422,
            "validation_error",
        )
        expect(
            http.put("/v1/me/steps", json={"days": [{"date": old, "steps": 1}]}, headers=auth(anna)), 422, "week_closed"
        )
        expect(http.get("/v1/leaderboard", params={"metric": "steps", "week": "2026-W99"}, headers=auth(anna)), 422)
        flagged = _sql("select count(*) from events where type = 'steps_flagged' and payload->>'steps' = '70000'")
        assert int(flagged) >= 1


def closed_week_archive_and_results() -> None:
    with client() as http:
        anna, _ = register_with_apple(http, "Аня")
        boris, _ = register_with_apple(http, "Боря")
        _befriend(http, anna, boris)
        for token in (anna, boris):
            expect(http.patch("/v1/me/settings", json=JOIN, headers=auth(token)), 200)
        ids = {
            name: expect(http.get("/v1/me", headers=auth(token)), 200)["id"]
            for name, token in (("anna", anna), ("boris", boris))
        }
        # Неделя далеко в будущем, чтобы прогон был повторяемым: шаги – напрямую в базу, часы – аргументом тика.
        year = random.randint(2100, 2899)
        monday = dt.date.fromisocalendar(year, 10, 1)
        for name, steps in (("anna", 5000), ("boris", 9000)):
            _sql(f"insert into daily_steps values ('{ids[name]}', '{monday}', {steps}, false, now())")
        close_at = dt.datetime.combine(monday + dt.timedelta(days=7), dt.time(13), MSK)
        _tick(int((close_at - dt.datetime.now(dt.UTC)).total_seconds()), keep_archive=True)
        week = f"{year}-W10"
        board = expect(http.get("/v1/leaderboard", params={"metric": "steps", "week": week}, headers=auth(anna)), 200)
        assert board["closed"] is True and [e["value"] for e in board["entries"]] == [9000, 5000], board  # type: ignore[index, union-attr]
        results = _sql(f"select body from notifications where type = 'weekly_results' and user_id = '{ids['anna']}'")
        assert results == "По шагам ты на 2 месте из 2.", results


SCENARIOS = [steps_and_live_week, closed_week_archive_and_results]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
