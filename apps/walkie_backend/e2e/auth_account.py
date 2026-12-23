"""Шаг 1: вход и аккаунт (UC-02–UC-04, UC-07, UC-08, UC-38, UC-40) против docker compose с fake-сервисами."""

import uuid

from common import FAKE_EMAIL_CODE, auth, client, expect, register_with_apple, register_with_email


def apple_registration_and_login() -> None:
    with client() as http:
        sub = uuid.uuid4().hex
        device = str(uuid.uuid4())
        expect(
            http.post("/v1/auth/apple", json={"identity_token": "garbage", "device_id": device}),
            401,
            "apple_token_invalid",
        )
        first = expect(
            http.post(
                "/v1/auth/apple", json={"identity_token": f"fake-apple:{sub}", "device_id": device, "full_name": "Аня"}
            ),
            200,
        )
        assert first["status"] == "registration_required" and first["suggested_name"] == "Аня"
        body = {
            "registration_token": first["registration_token"],
            "consent_version": "1.0",
            "acquisition": {"source": "route_share", "link_token": "Xk3p9QmA"},
        }
        session = expect(http.post("/v1/auth/registrations", json=body), 201)
        again = expect(http.post("/v1/auth/registrations", json=body), 200)
        assert again["user_id"] == session["user_id"], "repeat registration must return the same user"
        token = str(session["access_token"])

        me = expect(http.get("/v1/me", headers=auth(token)), 200)
        assert me["context_branch"] in ("C0", "C1", "C2")
        assert me["onboarding"] == {"name_set": False, "profile_confirmed": False}
        assert "k" not in me
        expect(http.patch("/v1/me", json={"display_name": "   "}, headers=auth(token)), 422, "name_invalid")
        me = expect(http.patch("/v1/me", json={"display_name": "  Аня  "}, headers=auth(token)), 200)
        assert me["display_name"] == "Аня" and me["onboarding"]["name_set"] is True

        login = expect(
            http.post("/v1/auth/apple", json={"identity_token": f"fake-apple:{sub}", "device_id": device}), 200
        )
        assert login["status"] == "signed_in" and login["session"]["user_id"] == session["user_id"]

        refreshed = expect(http.post("/v1/auth/refresh", json={"refresh_token": session["refresh_token"]}), 200)
        expect(http.post("/v1/auth/refresh", json={"refresh_token": session["refresh_token"]}), 401, "session_revoked")
        new_token = str(refreshed["access_token"])
        expect(http.post("/v1/auth/logout", headers=auth(new_token)), 204)
        expect(http.get("/v1/me", headers=auth(new_token)), 401, "unauthorized")
        expect(
            http.post("/v1/auth/refresh", json={"refresh_token": refreshed["refresh_token"]}), 401, "session_revoked"
        )


def decline_registration() -> None:
    with client() as http:
        result = expect(
            http.post(
                "/v1/auth/apple",
                json={"identity_token": f"fake-apple:{uuid.uuid4().hex}", "device_id": str(uuid.uuid4())},
            ),
            200,
        )
        token = result["registration_token"]
        expect(http.post("/v1/auth/registrations/decline", json={"registration_token": token}), 204)
        expect(http.post("/v1/auth/registrations/decline", json={"registration_token": token}), 204)
        body = {"registration_token": token, "consent_version": "1.0", "acquisition": {"source": "unknown"}}
        expect(http.post("/v1/auth/registrations", json=body), 410, "registration_expired")


def email_login_with_limits() -> None:
    with client() as http:
        address = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
        device = str(uuid.uuid4())
        expect(
            http.post(
                "/v1/auth/email/codes",
                json={"email": "not-an-email", "device_id": device, "request_id": str(uuid.uuid4())},
            ),
            422,
            "email_invalid",
        )
        request_id = str(uuid.uuid4())
        sent = expect(
            http.post("/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": request_id}),
            202,
        )
        repeat = expect(
            http.post("/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": request_id}),
            202,
        )
        assert repeat == sent, "same request_id must not send a second code"
        limited = expect(
            http.post(
                "/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": str(uuid.uuid4())}
            ),
            429,
            "code_rate_limited",
        )
        assert int(str(limited["retry_after_s"])) > 0

        verify = {"email": address, "code": "000000", "device_id": device}
        wrong = expect(http.post("/v1/auth/email/verify", json=verify), 422, "code_invalid")
        assert wrong["attempts_left"] == 4
        other_device = dict(verify, code=FAKE_EMAIL_CODE, device_id=str(uuid.uuid4()))
        expect(http.post("/v1/auth/email/verify", json=other_device), 410, "code_expired")
        result = expect(http.post("/v1/auth/email/verify", json=dict(verify, code=FAKE_EMAIL_CODE)), 200)
        assert result["status"] == "registration_required"
        expect(http.post("/v1/auth/email/verify", json=dict(verify, code=FAKE_EMAIL_CODE)), 410, "code_expired")
        session = expect(
            http.post(
                "/v1/auth/registrations",
                json={
                    "registration_token": result["registration_token"],
                    "consent_version": "1.0",
                    "acquisition": {"source": "testflight", "channel": "tg"},
                },
            ),
            201,
        )
        methods = expect(http.get("/v1/me/auth-methods", headers=auth(str(session["access_token"]))), 200)
        assert methods == {"apple_linked": False, "email": address}


def email_code_annulled_after_five_attempts() -> None:
    with client() as http:
        address = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
        device = str(uuid.uuid4())
        expect(
            http.post(
                "/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": str(uuid.uuid4())}
            ),
            202,
        )
        verify = {"email": address, "code": "000000", "device_id": device}
        for left in (4, 3, 2, 1, 0):
            body = expect(http.post("/v1/auth/email/verify", json=verify), 422, "code_invalid")
            assert body["attempts_left"] == left
        expect(http.post("/v1/auth/email/verify", json=dict(verify, code=FAKE_EMAIL_CODE)), 410, "code_expired")


def account_settings_methods_pro_delete() -> None:
    with client() as http:
        token, session = register_with_apple(http)
        headers = auth(token)
        settings = expect(http.get("/v1/me/settings", headers=headers), 200)
        assert settings["routes_visibility"] == "friends" and settings["leaderboard_enabled"] is False
        expect(http.patch("/v1/me/settings", json={}, headers=headers), 422)
        updated = expect(
            http.patch(
                "/v1/me/settings", json={"leaderboard_enabled": True, "routes_visibility": "only_me"}, headers=headers
            ),
            200,
        )
        assert updated["leaderboard_enabled"] is True and "leaderboard_joined_at" in updated
        assert updated["notifications"]["invites"] is True

        address = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
        device = str(uuid.uuid4())
        expect(
            http.post(
                "/v1/me/auth-methods/email/codes",
                json={"email": address, "device_id": device, "request_id": str(uuid.uuid4())},
                headers=headers,
            ),
            202,
        )
        methods = expect(
            http.post(
                "/v1/me/auth-methods/email/verify",
                json={"email": address, "code": FAKE_EMAIL_CODE, "device_id": device},
                headers=headers,
            ),
            200,
        )
        assert methods["apple_linked"] is True and methods["email"] == address

        other_token = register_with_email(http)
        expect(
            http.post(
                "/v1/me/auth-methods/email/codes",
                json={"email": address, "device_id": str(uuid.uuid4()), "request_id": str(uuid.uuid4())},
                headers=auth(other_token),
            ),
            409,
            "auth_method_taken",
        )
        apple_of_first = f"fake-apple:{uuid.uuid4().hex}"
        expect(
            http.post(
                "/v1/me/auth-methods/apple",
                json={"identity_token": apple_of_first, "device_id": device},
                headers=auth(other_token),
            ),
            200,
        )
        expect(
            http.post(
                "/v1/me/auth-methods/apple",
                json={"identity_token": apple_of_first, "device_id": device},
                headers=headers,
            ),
            409,
            "auth_method_taken",
        )

        # Вход через Apple с подтвержденным адресом, уже привязанным почтой, попадает в ту же запись (UC-02, ход 2б).
        by_email = expect(
            http.post(
                "/v1/auth/apple",
                json={"identity_token": f"fake-apple:{uuid.uuid4().hex}:{address}", "device_id": device},
            ),
            200,
        )
        assert by_email["status"] == "signed_in" and by_email["session"]["user_id"] == session["user_id"]

        pro = expect(
            http.post("/v1/me/pro-intent", json={"request_id": str(uuid.uuid4()), "entry": "profile"}, headers=headers),
            200,
        )
        again = expect(
            http.post(
                "/v1/me/pro-intent", json={"request_id": str(uuid.uuid4()), "entry": "first_walk"}, headers=headers
            ),
            200,
        )
        assert pro["in_early_access"] is True and again["intent_at"] == pro["intent_at"]
        assert expect(http.get("/v1/me", headers=headers), 200)["pro"]["in_early_access"] is True

        expect(http.post("/v1/me/second-method-prompt", headers=headers), 204)
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}

        expect(http.delete("/v1/me", headers=headers), 204)
        expect(http.get("/v1/me", headers=headers), 401, "unauthorized")
        expect(http.post("/v1/auth/refresh", json={"refresh_token": session["refresh_token"]}), 401, "session_revoked")
        # Адрес освобожден: новая регистрация по почте.
        expect(
            http.post(
                "/v1/auth/email/codes", json={"email": address, "device_id": device, "request_id": str(uuid.uuid4())}
            ),
            202,
        )
        fresh = expect(
            http.post("/v1/auth/email/verify", json={"email": address, "code": FAKE_EMAIL_CODE, "device_id": device}),
            200,
        )
        assert fresh["status"] == "registration_required"


SCENARIOS = [
    apple_registration_and_login,
    decline_registration,
    email_login_with_limits,
    email_code_annulled_after_five_attempts,
    account_settings_methods_pro_delete,
]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
