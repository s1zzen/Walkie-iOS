"""Шаг 8а: друзья по ссылке, лента уведомлений, устройства и push. Запуск с WALKIE_SOCIAL_ENABLED=true."""

import uuid

import httpx
from common import auth, built_route, client, expect, register_with_apple, user_in_branch
from sharing import _sql
from walks import _now, _start
from worker import _tick


def invite_accept_and_feed() -> None:
    with client() as http:
        anna, _ = register_with_apple(http, "Аня")
        boris, _ = register_with_apple(http, "Боря")
        link = expect(http.get("/v1/friends/invite-link", headers=auth(anna)), 200)
        assert expect(http.get("/v1/friends/invite-link", headers=auth(anna)), 200) == link
        token = str(link["token"])
        assert link["url"] == f"https://walkie.app/i/{token}"
        public = expect(http.get(f"/v1/public/invites/{token}"), 200)
        assert public["inviter_name"] == "Аня" and public["status"] == "active"
        assert "Аня зовёт тебя гулять" in http.get(f"/i/{token}").text

        assert expect(http.get(f"/v1/friends/invites/{token}", headers=auth(anna)), 200)["status"] == "own"
        expect(http.post(f"/v1/friends/invites/{token}/accept", headers=auth(anna)), 409, "invite_own")
        invite = expect(http.get(f"/v1/friends/invites/{token}", headers=auth(boris)), 200)
        assert invite["status"] == "valid" and invite["inviter"]["display_name"] == "Аня"  # type: ignore[index]
        friend = expect(http.post(f"/v1/friends/invites/{token}/accept", headers=auth(boris)), 200)
        assert friend["user"]["display_name"] == "Аня" and friend["walks_completed"] == 0  # type: ignore[index]
        assert expect(http.post(f"/v1/friends/invites/{token}/accept", headers=auth(boris)), 200) == friend
        assert expect(http.get(f"/v1/friends/invites/{token}", headers=auth(boris)), 200)["status"] == "already_friends"

        feed = expect(http.get("/v1/notifications", headers=auth(anna)), 200)
        assert feed["unread_count"] == 1 and len(feed["items"]) == 1, feed  # type: ignore[arg-type]
        item = feed["items"][0]  # type: ignore[index]
        assert item["type"] == "friend_accepted" and item["actor"]["display_name"] == "Боря"  # type: ignore[index]
        assert item["target"]["screen"] == "friend_profile" and item["read"] is False  # type: ignore[index]
        assert expect(http.get("/v1/notifications/unread-count", headers=auth(anna)), 200) == {"unread_count": 1}
        read = expect(http.post("/v1/notifications/read", json={"ids": [item["id"]]}, headers=auth(anna)), 200)  # type: ignore[index]
        assert read == {"unread_count": 0}
        assert expect(http.get("/v1/notifications", headers=auth(boris)), 200)["items"] == [], "accepter gets nothing"

        # Сброс: старая ссылка просрочена для новых получателей.
        fresh = expect(http.post("/v1/friends/invite-link/reset", headers=auth(anna)), 200)
        assert fresh["token"] != token
        carl, _ = register_with_apple(http, "Карл")
        assert expect(http.get(f"/v1/friends/invites/{token}", headers=auth(carl)), 200)["status"] == "expired"
        expect(http.post(f"/v1/friends/invites/{token}/accept", headers=auth(carl)), 410, "invite_expired")
        assert expect(http.get(f"/v1/public/invites/{token}"), 200)["status"] == "expired"
        expect(http.post(f"/v1/friends/invites/{fresh['token']}/decline", headers=auth(carl)), 204)
        expect(http.get("/v1/friends/invites/nosuchtoken", headers=auth(carl)), 404, "link_not_found")
        expect(http.post("/v1/friends/invites/nosuchtoken/accept", headers=auth(carl)), 404, "link_not_found")


def _befriend(http: httpx.Client, inviter: str, invitee: str) -> None:
    token = expect(http.get("/v1/friends/invite-link", headers=auth(inviter)), 200)["token"]
    expect(http.post(f"/v1/friends/invites/{token}/accept", headers=auth(invitee)), 200)


def friends_list_profile_and_removal() -> None:
    with client() as http:
        anna, _ = register_with_apple(http, "Аня")
        boris = user_in_branch(http, "C0")
        expect(http.patch("/v1/me", json={"display_name": "Боря"}, headers=auth(boris)), 200)
        _befriend(http, anna, boris)
        route_id, version = built_route(http, boris)
        walk = expect(http.post("/v1/walks", json=_start(auth(boris), route_id, version), headers=auth(boris)), 201)
        finish = {"method": "all_points", "ended_at": _now(60), "stats": {"duration_s": 3600, "distance_m": 3000}}
        expect(http.post(f"/v1/walks/{walk['id']}/finish", json=finish, headers=auth(boris)), 200)

        items = expect(http.get("/v1/friends", headers=auth(anna)), 200)["items"]
        assert len(items) == 1 and items[0]["walks_completed"] == 1 and "last_active_at" in items[0], items  # type: ignore[index, operator, arg-type]
        boris_id = items[0]["user"]["id"]  # type: ignore[index]
        profile = expect(http.get(f"/v1/friends/{boris_id}", headers=auth(anna)), 200)
        assert profile["walks_total"] == 1 and profile["walks_week"] == 1 and profile["routes_hidden"] is False
        routes = profile["routes"]
        assert len(routes) == 1 and routes[0]["route_id"] == route_id, routes  # type: ignore[index, arg-type]
        stops: list[dict[str, dict[str, str]]] = version["stops"]  # type: ignore[assignment]
        assert [p["name"] for p in routes[0]["places"]] == [s["place"]["name"] for s in stops]  # type: ignore[index, union-attr]
        assert set(routes[0]) == {"route_id", "title", "walked_at", "duration_s", "distance_m", "places"}  # type: ignore[index, arg-type]

        expect(http.patch("/v1/me/settings", json={"routes_visibility": "only_me"}, headers=auth(boris)), 200)
        hidden = expect(http.get(f"/v1/friends/{boris_id}", headers=auth(anna)), 200)
        assert hidden["routes_hidden"] is True and hidden["routes"] == [] and hidden["walks_total"] == 1

        stranger, _ = register_with_apple(http, "Чужой")
        expect(http.get(f"/v1/friends/{boris_id}", headers=auth(stranger)), 404, "friend_not_found")
        expect(http.delete(f"/v1/friends/{boris_id}", headers=auth(anna)), 204)
        expect(http.get(f"/v1/friends/{boris_id}", headers=auth(anna)), 404, "friend_not_found")
        assert expect(http.get("/v1/friends", headers=auth(boris)), 200)["items"] == []
        expect(http.delete(f"/v1/friends/{boris_id}", headers=auth(anna)), 404, "friend_not_found")


def devices_and_push() -> None:
    with client() as http:
        anna, _ = register_with_apple(http, "Аня")
        device = str(uuid.uuid4())
        registration = {"apns_token": "a" * 64, "environment": "sandbox"}
        expect(http.put(f"/v1/me/devices/{device}", json=registration, headers=auth(anna)), 204)
        expect(
            http.put(f"/v1/me/devices/{device}", json=dict(registration, apns_token="b" * 64), headers=auth(anna)), 204
        )
        assert _sql(f"select apns_token from devices where id = '{device}'") == "b" * 64

        _befriend(http, anna, register_with_apple(http, "Боря")[0])
        notification = _sql(
            "select id from notifications where type = 'friend_accepted' order by created_at desc limit 1"
        )
        # Воркер в compose мог доставить раньше ручного тика – проверяется итог, а не счетчик тика.
        assert _sql(f"select push_status from notifications where id = '{notification}'") in {"pending", "sent"}
        _tick(0)
        assert _sql(f"select push_status from notifications where id = '{notification}'") == "sent"
        delivered = "select count(*) from events where type = 'notification_delivered'"
        assert _sql(f"{delivered} and payload->>'notification_id' = '{notification}'") == "1"

        off = {"invites": False, "joint_routes": True, "rating_reminder": True, "weekly_results": True}
        expect(http.patch("/v1/me/settings", json={"notifications": off}, headers=auth(anna)), 200)
        _befriend(http, anna, register_with_apple(http, "Карл")[0])
        muted = _sql(
            "select push_status from notifications where type = 'friend_accepted' order by created_at desc limit 1"
        )
        assert muted == "skipped", "category off: feed only"
        assert expect(http.get("/v1/notifications/unread-count", headers=auth(anna)), 200) == {"unread_count": 2}
        expect(http.post("/v1/notifications/read", json={}, headers=auth(anna)), 200)
        assert expect(http.get("/v1/notifications/unread-count", headers=auth(anna)), 200) == {"unread_count": 0}
        expect(http.delete(f"/v1/me/devices/{device}", headers=auth(anna)), 204)
        assert _sql(f"select count(*) from devices where id = '{device}'") == "0"


SCENARIOS = [invite_accept_and_feed, friends_list_profile_and_removal, devices_and_push]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
