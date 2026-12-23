"""Шаг 8: без флага соц-функций ручки friends, leaderboard, groups, notifications отвечают 404 feature_disabled.

Запуск с WALKIE_SOCIAL_ENABLED=false (по умолчанию).
"""

import uuid

from common import auth, client, expect, register_with_apple

CALLS = [
    ("GET", "/v1/friends", None),
    ("GET", "/v1/friends/invite-link", None),
    ("POST", "/v1/friends/invite-link/reset", None),
    ("GET", "/v1/friends/invites/sometoken1", None),
    ("GET", f"/v1/friends/{uuid.uuid4()}", None),
    ("GET", "/v1/leaderboard?metric=steps", None),
    ("PUT", "/v1/me/steps", {"days": [{"date": "2026-10-18", "steps": 1}]}),
    ("GET", "/v1/notifications", None),
    ("GET", "/v1/notifications/unread-count", None),
    ("POST", "/v1/notifications/read", {}),
    ("PUT", f"/v1/me/devices/{uuid.uuid4()}", {"apns_token": "a" * 64, "environment": "sandbox"}),
    ("GET", "/v1/groups/context-questionnaire", None),
    ("GET", f"/v1/groups/{uuid.uuid4()}", None),
]


def social_endpoints_hidden() -> None:
    with client() as http:
        token, _ = register_with_apple(http)
        assert expect(http.get("/v1/config", headers=auth(token)), 200)["features"] == {"social_enabled": False}
        for method, path, body in CALLS:
            expect(http.request(method, path, json=body, headers=auth(token)), 404, "feature_disabled")


SCENARIOS = [social_endpoints_hidden]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
