"""Шаг 3: черновик маршрута, параметры, список и гео (UC-09, UC-21, UC-37) против docker compose с fake-сервисами."""

import uuid

from common import auth, client, confirm_profile, expect, register_with_apple

START = {"location": {"lat": 55.7652, "lon": 37.5925}, "source": "map_pin", "title": "Тверская, 7"}


def draft_params_and_abandon() -> None:
    with client() as http:
        token, _ = register_with_apple(http)
        headers = auth(token)
        route_id = str(uuid.uuid4())
        create = {"id": route_id, "origin": "new_walk"}
        expect(http.post("/v1/routes", json=create, headers=headers), 409, "profile_incomplete")
        confirm_profile(http, token)

        route = expect(http.post("/v1/routes", json=create, headers=headers), 201)
        assert route["status"] == "draft" and route["origin"] == "new_walk" and "k" not in route
        assert route["alternatives_left"] == 5 and isinstance(route["context_complete"], bool)
        assert expect(http.post("/v1/routes", json=create, headers=headers), 200)["id"] == route_id

        other, _ = register_with_apple(http)
        confirm_profile(http, other)
        expect(http.post("/v1/routes", json=create, headers=auth(other)), 409, "id_conflict")
        expect(http.get(f"/v1/routes/{route_id}", headers=auth(other)), 404, "route_not_found")
        change = {"id": str(uuid.uuid4()), "origin": "params_change", "previous_route_id": route_id}
        expect(http.post("/v1/routes", json=change, headers=auth(other)), 422, "validation_error")
        expect(http.post("/v1/routes", json=dict(change, previous_route_id=None), headers=headers), 422)

        path = f"/v1/routes/{route_id}"
        expect(http.patch(path, json={}, headers=headers), 422, "validation_error")
        expect(http.patch(path, json={"budget_s": 600}, headers=headers), 422, "budget_out_of_range")
        updated = expect(http.patch(path, json={"start": START, "budget_s": 3600}, headers=headers), 200)
        assert updated["start"] == START and updated["budget_s"] == 3600
        far = {"mode": "point", "location": {"lat": 55.95, "lon": 37.5925}}
        problem = expect(http.patch(path, json={"finish": far}, headers=headers), 422, "finish_unreachable")
        assert problem["hints"] == ["increase_budget", "remove_finish"]
        near = {"mode": "point", "location": {"lat": 55.7700, "lon": 37.6000}}
        assert expect(http.patch(path, json={"finish": near}, headers=headers), 200)["finish"] == near
        cleared = expect(
            http.patch(path, json={"finish": {"mode": "none", "location": far["location"]}}, headers=headers), 200
        )
        assert cleared["finish"] == {"mode": "none"}
        expect(http.patch(path, json={"finish": {"mode": "point"}}, headers=headers), 422, "validation_error")

        listed = expect(http.get("/v1/routes", headers=headers), 200)
        assert listed == {"items": []}, "draft without versions is not listed"
        expect(http.get("/v1/routes?filter=bogus", headers=headers), 422)

        assert expect(http.post(f"{path}/abandon", headers=headers), 200)["status"] == "abandoned"
        assert expect(http.post(f"{path}/abandon", headers=headers), 200)["status"] == "abandoned"
        expect(http.patch(path, json={"budget_s": 3600}, headers=headers), 409, "route_not_editable")
        restart = {"id": str(uuid.uuid4()), "origin": "restart", "previous_route_id": route_id}
        assert expect(http.post("/v1/routes", json=restart, headers=headers), 201)["origin"] == "restart"
        expect(http.get(f"/v1/routes/{uuid.uuid4()}", headers=headers), 404, "route_not_found")


def geo_and_weather() -> None:
    with client() as http:
        token, _ = register_with_apple(http)
        headers = auth(token)
        expect(http.get("/v1/geo/suggest", params={"text": "Тв"}, headers=headers), 422)
        lone = expect(http.get("/v1/geo/suggest", params={"text": "Тверская", "lat": 55.76}, headers=headers), 200)
        assert all("distance_m" not in item for item in lone["items"]), "one coordinate is ignored"  # type: ignore[union-attr]
        found = expect(
            http.get("/v1/geo/suggest", params={"text": "Тверская", "lat": 55.7652, "lon": 37.5925}, headers=headers),
            200,
        )
        items = found["items"]
        assert isinstance(items, list) and items and all("distance_m" in item for item in items)  # type: ignore[operator]
        resolved = expect(http.get("/v1/geo/resolve", params={"uri": items[0]["uri"]}, headers=headers), 200)  # type: ignore[index]
        assert resolved["title"] == items[0]["title"]  # type: ignore[index]
        expect(
            http.get("/v1/geo/resolve", params={"uri": "fake-geo:1,2:nowhere"}, headers=headers),
            404,
            "address_not_found",
        )
        reverse = expect(http.get("/v1/geo/reverse", params={"lat": 55.7652, "lon": 37.5925}, headers=headers), 200)
        assert reverse["location"] == {"lat": 55.7652, "lon": 37.5925}
        weather = expect(http.get("/v1/weather", params={"lat": 55.7652, "lon": 37.5925}, headers=headers), 200)
        assert isinstance(weather["temperature_c"], int) and weather["condition"] == "cloudy"
        expect(http.get("/v1/weather", params={"lat": 95, "lon": 37}, headers=headers), 422)
        expect(http.get("/v1/weather", params={"lat": 55, "lon": 37}), 401, "unauthorized")


SCENARIOS = [draft_params_and_abandon, geo_and_weather]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
