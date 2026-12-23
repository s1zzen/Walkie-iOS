"""Шаг 4: контекст по веткам, генерация, версии, "Другой вариант", корректировка (UC-10–UC-15) против docker compose."""

import uuid

from common import Json, auth, built_route, client, draft, expect, generate, user_in_branch


def context_and_generation_in_each_branch() -> None:
    with client() as http:
        for branch, flow, questions in (
            ("C0", "none", ["K1"]),
            ("C1", "questions", ["K1", "K2", "K3", "K4", "K5"]),
            ("C2", "phrase", ["K1"]),
        ):
            token = user_in_branch(http, branch)
            headers = auth(token)
            route_id = draft(http, token)
            path = f"/v1/routes/{route_id}"
            state = expect(http.get(f"{path}/context", headers=headers), 200)
            assert state["flow"] == flow and state["complete"] is False and state["next_question_id"] == "K1"
            definition: Json = state["definition"]  # type: ignore[assignment]
            assert [q["id"] for q in definition["questions"]] == questions, (branch, definition)  # type: ignore[union-attr, index]
            assert ("intro" in definition) is (branch == "C1")
            expect(
                http.post(
                    f"{path}/generations", json={"request_id": str(uuid.uuid4()), "kind": "initial"}, headers=headers
                ),
                409,
                "context_incomplete",
            )
            expect(
                http.put(f"{path}/context/answers/K1", json={"kind": "skip"}, headers=headers), 422, "answer_invalid"
            )
            expect(
                http.put(f"{path}/context/answers/K9", json={"kind": "skip"}, headers=headers),
                404,
                "question_not_found",
            )
            state = expect(
                http.put(
                    f"{path}/context/answers/K1", json={"kind": "choice", "option_ids": ["pair"]}, headers=headers
                ),
                200,
            )
            if branch == "C0":
                assert state["complete"] is True
                expect(
                    http.put(f"{path}/context/answers/K2", json={"kind": "skip"}, headers=headers),
                    409,
                    "question_not_in_flow",
                )
                expect(
                    http.put(f"{path}/context/phrase", json={"kind": "skip"}, headers=headers),
                    409,
                    "question_not_in_flow",
                )
            if branch == "C1":
                k4 = next(q for q in definition["questions"] if q["id"] == "K4")  # type: ignore[union-attr, index]
                options: list[Json] = k4["options"]  # type: ignore[index]
                assert len(options) == 6 and sum(1 for o in options if o.get("tag") == "new") == 2
                again = expect(http.get(f"{path}/context", headers=headers), 200)
                assert again["definition"] == definition, "K4 options are fixed in the draft"
                expect(
                    http.put(
                        f"{path}/context/answers/K2",
                        json={"kind": "choice", "option_ids": ["discover"]},
                        headers=headers,
                    ),
                    200,
                )
                expect(http.put(f"{path}/context/answers/K3", json={"kind": "skip"}, headers=headers), 200)
                state = expect(
                    http.put(
                        f"{path}/context/answers/K4",
                        json={"kind": "choice", "option_ids": [options[4]["id"]]},
                        headers=headers,
                    ),
                    200,
                )
                assert state["complete"] is False and state["next_question_id"] == "K5"
                state = expect(
                    http.put(
                        f"{path}/context/answers/K5",
                        json={"kind": "choice", "option_ids": ["if_on_the_way"]},
                        headers=headers,
                    ),
                    200,
                )
                assert state["complete"] is True
            if branch == "C2":
                assert state["complete"] is False and state["phrase_submitted"] is False
                state = expect(
                    http.put(
                        f"{path}/context/phrase",
                        json={"kind": "text", "text": "хочу к воде и выпить кофе"},
                        headers=headers,
                    ),
                    200,
                )
                assert state["complete"] is True and state["phrase_submitted"] is True
                # Сбой разбора: фраза сохраняется, признаки выводятся автоматически.
                expect(
                    http.put(f"{path}/context/phrase", json={"kind": "text", "text": "сбой разбора"}, headers=headers),
                    200,
                )

            request_id = str(uuid.uuid4())
            body = {"request_id": request_id, "kind": "initial"}
            result = expect(http.post(f"{path}/generations", json=body, headers=headers), 202)
            assert result["status"] == "succeeded" and result["kind"] == "initial" and "version_id" in result, result
            assert expect(http.post(f"{path}/generations", json=body, headers=headers), 200) == result
            assert expect(http.get(f"{path}/generations/{request_id}", headers=headers), 200) == result
            assert (
                expect(http.post(f"{path}/generations/{request_id}/cancel", headers=headers), 200)["status"]
                == "succeeded"
            )
            expect(http.get(f"{path}/generations/{uuid.uuid4()}", headers=headers), 404, "generation_not_found")
            version = expect(http.get(f"{path}/versions/{result['version_id']}", headers=headers), 200)
            _check_version(version)
            expect(http.get(f"{path}/versions/{uuid.uuid4()}", headers=headers), 404, "version_not_found")

            route = expect(http.get(path, headers=headers), 200)
            assert route["status"] == "built" and route["latest_version"] == version and "k" not in route
            expect(
                http.post(
                    f"{path}/generations", json={"request_id": str(uuid.uuid4()), "kind": "initial"}, headers=headers
                ),
                409,
                "route_already_built",
            )
            expect(
                http.put(
                    f"{path}/context/answers/K1", json={"kind": "choice", "option_ids": ["alone"]}, headers=headers
                ),
                409,
                "route_not_editable",
            )
            expect(http.patch(path, json={"budget_s": 3600}, headers=headers), 409, "route_not_editable")
            expect(http.post(f"{path}/abandon", headers=headers), 409, "route_not_editable")
            print(f"    {branch}: {version['summary']}")


def alternative_and_correction() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        route_id, first = built_route(http, token)
        path = f"/v1/routes/{route_id}"
        expect(
            http.post(
                f"{path}/generations", json={"request_id": str(uuid.uuid4()), "kind": "correction"}, headers=headers
            ),
            422,
        )

        alternative = generate(http, token, route_id, "alternative")
        assert alternative["status"] == "succeeded", alternative
        second = expect(http.get(f"{path}/versions/{alternative['version_id']}", headers=headers), 200)
        assert second["number"] == 2 and second["kind"] == "alternative"
        assert not {s["place"]["id"] for s in first["stops"]} & {s["place"]["id"] for s in second["stops"]}  # type: ignore[union-attr, index]
        assert expect(http.get(path, headers=headers), 200)["alternatives_left"] == 4

        unknown = {"id": str(uuid.uuid4()), "version_id": second["id"], "text": "абракадабра"}
        not_understood = expect(http.post(f"{path}/corrections", json=unknown, headers=headers), 201)
        assert not_understood["status"] == "not_understood" and not_understood["constraints"] == []
        expect(
            http.post(
                f"{path}/generations",
                json={"request_id": str(uuid.uuid4()), "kind": "correction", "correction_id": unknown["id"]},
                headers=headers,
            ),
            409,
            "correction_not_confirmable",
        )

        wish = {
            "id": str(uuid.uuid4()),
            "version_id": second["id"],
            "text": "без кафе, больше парков, замени 1, сделай 6 мест",
        }
        correction = expect(http.post(f"{path}/corrections", json=wish, headers=headers), 201)
        assert expect(http.post(f"{path}/corrections", json=wish, headers=headers), 200) == correction
        kinds = [c["kind"] for c in correction["constraints"]]  # type: ignore[union-attr, index]
        assert correction["status"] == "understood", correction
        assert sorted(kinds) == ["add_interest", "exclude_interest", "replace_place"], correction
        corrected = generate(http, token, route_id, "correction", correction_id=str(wish["id"]))
        assert corrected["status"] == "succeeded", corrected
        third = expect(http.get(f"{path}/versions/{corrected['version_id']}", headers=headers), 200)
        assert third["kind"] == "correction" and third["number"] == 3
        assert all(s["place"]["interest"] != "coffee_desserts" for s in third["stops"])  # type: ignore[union-attr, index]
        assert second["stops"][0]["place"]["id"] not in {s["place"]["id"] for s in third["stops"]}  # type: ignore[index, union-attr]
        # Корректировка от устаревшей версии не подтверждается.
        stale = {"id": str(uuid.uuid4()), "version_id": second["id"], "text": "без кафе"}
        expect(http.post(f"{path}/corrections", json=stale, headers=headers), 201)
        expect(
            http.post(
                f"{path}/generations",
                json={"request_id": str(uuid.uuid4()), "kind": "correction", "correction_id": stale["id"]},
                headers=headers,
            ),
            409,
            "correction_not_confirmable",
        )

        for _ in range(4):
            assert generate(http, token, route_id, "alternative")["status"] == "succeeded"
        assert expect(http.get(path, headers=headers), 200)["alternatives_left"] == 0
        expect(
            http.post(
                f"{path}/generations", json={"request_id": str(uuid.uuid4()), "kind": "alternative"}, headers=headers
            ),
            409,
            "alternative_limit_reached",
        )

        change = {"id": str(uuid.uuid4()), "origin": "params_change", "previous_route_id": route_id}
        copied = expect(http.post("/v1/routes", json=change, headers=headers), 201)
        assert copied["context_complete"] is True and copied["status"] == "draft"


def failures_and_list() -> None:
    with client() as http:
        token = user_in_branch(http, "C0")
        headers = auth(token)
        route_id = draft(http, token, start={"lat": -33.86, "lon": 151.21})
        path = f"/v1/routes/{route_id}"
        expect(
            http.post(
                f"{path}/generations", json={"request_id": str(uuid.uuid4()), "kind": "alternative"}, headers=headers
            ),
            409,
            "route_not_built",
        )
        expect(
            http.put(f"{path}/context/answers/K1", json={"kind": "choice", "option_ids": ["alone"]}, headers=headers),
            200,
        )
        failed = generate(http, token, route_id)
        problem: Json = failed["problem"]  # type: ignore[assignment]
        assert failed["status"] == "failed" and problem["code"] == "not_enough_places", failed
        assert problem["hints"] and failed["candidates_found"] == 0
        assert (
            expect(http.post(f"{path}/generations/{failed['request_id']}/cancel", headers=headers), 200)["status"]
            == "failed"
        )
        assert expect(http.get(path, headers=headers), 200)["status"] == "draft"

        built = [built_route(http, token)[0] for _ in range(3)]
        page = expect(http.get("/v1/routes", params={"limit": 2}, headers=headers), 200)
        items: list[Json] = page["items"]  # type: ignore[assignment]
        assert [item["id"] for item in items] == built[::-1][:2] and "next_cursor" in page
        rest = expect(http.get("/v1/routes", params={"limit": 2, "cursor": page["next_cursor"]}, headers=headers), 200)
        assert [item["id"] for item in rest["items"]] == built[:1] and "next_cursor" not in rest  # type: ignore[union-attr, index]
        assert all(item["status"] == "built" and item["preview"] for item in items)
        assert expect(http.get("/v1/routes", params={"filter": "completed"}, headers=headers), 200) == {"items": []}
        assert len(expect(http.get("/v1/routes", params={"filter": "built"}, headers=headers), 200)["items"]) == 3  # type: ignore[arg-type]
        expect(http.get("/v1/routes", params={"cursor": "garbage"}, headers=headers), 422, "validation_error")


def _check_version(version: Json) -> None:
    stops: list[Json] = version["stops"]  # type: ignore[assignment]
    legs: list[Json] = version["legs"]  # type: ignore[assignment]
    summary: Json = version["summary"]  # type: ignore[assignment]
    assert summary["places_count"] == len(stops) and 1 <= len(stops) <= 8
    assert [s["order"] for s in stops] == list(range(1, len(stops) + 1))
    assert [(leg["from_order"], leg["to_order"]) for leg in legs] == [(i, i + 1) for i in range(len(stops))]
    assert all(s["reasons"] or s.get("reason_fallback") for s in stops)
    assert version["end"] == stops[-1]["place"]["location"]  # type: ignore[index]
    assert str(version["yandex_maps_url"]).startswith("https://yandex.ru/maps/")


SCENARIOS = [context_and_generation_in_each_branch, alternative_and_correction, failures_and_list]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
