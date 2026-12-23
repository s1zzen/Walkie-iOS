"""Шаг 6: ссылка на маршрут (UC-41), S-44 и apple-app-site-association против docker compose."""

import subprocess
import uuid

from common import auth, built_route, client, draft, expect, register_with_apple, user_in_branch

PUBLIC_KEYS = {"sender_name", "title", "duration_s", "distance_m", "places", "testflight_url"}


def _sql(query: str) -> str:
    command = ["docker", "compose", "exec", "-T", "db", "psql", "-U", "walkie", "-tAc", query]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def route_link_to_registration() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        expect(http.patch("/v1/me", json={"display_name": "Аня"}, headers=headers), 200)
        empty = draft(http, token)
        expect(http.post(f"/v1/routes/{empty}/share-links", headers=headers), 409, "route_not_built")
        expect(http.post(f"/v1/routes/{uuid.uuid4()}/share-links", headers=headers), 404, "route_not_found")
        route_id, version = built_route(http, token)
        link = expect(http.post(f"/v1/routes/{route_id}/share-links", headers=headers), 200)
        assert link["url"] == f"https://walkie.app/r/{link['token']}" and str(link["url"]) in str(link["share_text"])
        assert expect(http.post(f"/v1/routes/{route_id}/share-links", headers=headers), 200) == link
        link_token = str(link["token"])

        own = expect(http.get(f"/v1/shared-routes/{link_token}", headers=headers), 200)
        assert own["is_own"] is True and own["own_route_id"] == route_id

        public = expect(http.get(f"/v1/public/route-links/{link_token}"), 200)
        assert set(public) <= PUBLIC_KEYS and public["sender_name"] == "Аня", public
        stops: list[dict[str, dict[str, str]]] = version["stops"]  # type: ignore[assignment]
        assert [p["name"] for p in public["places"]] == [s["place"]["name"] for s in stops]  # type: ignore[union-attr, index]
        assert public["duration_s"] == version["summary"]["duration_s"]  # type: ignore[index]
        assert public["testflight_url"] == "https://testflight.apple.com/join/walkie-dev"

        # Получатель: установил приложение, открыл ссылку повторно, зарегистрировался с меткой.
        other, _ = register_with_apple(http, "Боря", {"source": "route_share", "link_token": link_token})
        shared = expect(http.get(f"/v1/shared-routes/{link_token}", headers=auth(other)), 200)
        assert shared["is_own"] is False and "own_route_id" not in shared and shared["places"] == public["places"]
        acquisition = _sql(f"select acquisition_source from users where acquisition_link_token = '{link_token}'")
        assert acquisition == "route_share", acquisition
        opened = _sql(
            f"select count(*) from events where type = 'share_link_opened' and payload->>'token' = '{link_token}'"
        )
        assert opened == "3", opened
        created = _sql(f"select count(*) from events where type = 'route_share_created' and route_id = '{route_id}'")
        assert created == "2", created

        page = http.get(f"/r/{link_token}")
        assert page.status_code == 200 and "Аня делится прогулкой" in page.text and "TestFlight" in page.text
        assert stops[0]["place"]["name"] in page.text

        expect(http.get("/v1/public/route-links/nosuchtoken"), 404, "link_not_found")
        expect(http.get("/v1/shared-routes/nosuchtoken", headers=headers), 404, "link_not_found")
        expect(http.get("/v1/public/invites/nosuchtoken"), 404, "link_not_found")
        expect(http.get(f"/v1/public/invites/{link_token}"), 404, "link_not_found")
        assert http.get("/r/nosuchtoken").status_code == 404 and http.get("/i/nosuchtoken").status_code == 404

        # Удаление учетной записи убирает и ссылку.
        expect(http.delete("/v1/me", headers=headers), 204)
        expect(http.get(f"/v1/shared-routes/{link_token}", headers=auth(other)), 404, "link_not_found")
        assert http.get(f"/r/{link_token}").status_code == 404


def apple_app_site_association() -> None:
    with client() as http:
        response = http.get("/.well-known/apple-app-site-association")
        assert response.status_code == 200 and response.headers["content-type"] == "application/json"
        details = response.json()["applinks"]["details"]
        assert details == [{"appID": "DEVTEAM000.app.walkie.ios", "paths": ["/r/*", "/i/*"]}], details


SCENARIOS = [route_link_to_registration, apple_app_site_association]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
