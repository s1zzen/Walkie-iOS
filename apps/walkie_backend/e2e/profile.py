"""Шаг 2: анкета профиля (UC-05, UC-07, UC-37 для анкеты) против docker compose."""

import uuid

from common import Json, auth, client, expect, register_with_apple


def questionnaire_until_confirmed_and_edit() -> None:
    with client() as http:
        token, _ = register_with_apple(http)
        headers = auth(token)
        definition = expect(http.get("/v1/questionnaires/profile", headers=headers), 200)
        questions: list[Json] = definition["questions"]  # type: ignore[assignment]
        assert definition["kind"] == "profile" and definition["version"] == "2.0" and len(questions) == 13
        assert [q["id"] for q in questions if q["required"]] == ["P2"]

        state = expect(http.get("/v1/profile", headers=headers), 200)
        assert state["answers"] == [] and state["next_question_id"] == "P1" and "confirmed_version" not in state
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}
        expect(http.get("/v1/profile/summary", headers=headers), 409, "profile_incomplete")
        expect(http.post("/v1/profile/versions", json={"request_id": str(uuid.uuid4())}, headers=headers), 409)

        expect(http.put("/v1/profile/answers/P99", json={"kind": "skip"}, headers=headers), 404, "question_not_found")
        expect(http.put("/v1/profile/answers/P2", json={"kind": "skip"}, headers=headers), 422, "answer_invalid")
        two = {"kind": "choice", "option_ids": ["water", "viewpoints"]}
        expect(http.put("/v1/profile/answers/P2", json=two, headers=headers), 422, "answer_invalid")
        unknown = {"kind": "choice", "option_ids": ["bars"]}
        expect(http.put("/v1/profile/answers/P1", json=unknown, headers=headers), 422, "answer_invalid")

        first = _first_options(questions[0])
        stored = expect(http.put("/v1/profile/answers/P1", json=first, headers=headers), 200)
        assert stored["question_id"] == "P1" and stored["option_ids"] == first["option_ids"]
        resume = expect(http.get("/v1/me/resume", headers=headers), 200)
        assert resume == {"kind": "profile_questionnaire", "question_id": "P2"}

        for question in questions[1:]:
            body: Json = {"kind": "skip"} if question["id"] in ("P5", "P12") else _first_options(question)
            expect(http.put(f"/v1/profile/answers/{question['id']}", json=body, headers=headers), 200)
        state = expect(http.get("/v1/profile", headers=headers), 200)
        assert "next_question_id" not in state and state["has_unconfirmed_changes"] is True
        assert len(state["answers"]) == 13  # type: ignore[arg-type]
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "profile_questionnaire"}
        phrases = expect(http.get("/v1/profile/summary", headers=headers), 200)["phrases"]
        assert 1 <= len(phrases) <= 3, phrases  # type: ignore[arg-type]

        request_id = str(uuid.uuid4())
        version = expect(http.post("/v1/profile/versions", json={"request_id": request_id}, headers=headers), 201)
        assert version["number"] == 1 and version["questionnaire_version"] == "2.0"
        again = expect(http.post("/v1/profile/versions", json={"request_id": request_id}, headers=headers), 200)
        assert again == version
        unchanged = expect(
            http.post("/v1/profile/versions", json={"request_id": str(uuid.uuid4())}, headers=headers), 200
        )
        assert unchanged["number"] == 1
        me = expect(http.get("/v1/me", headers=headers), 200)
        assert me["onboarding"] == {"name_set": True, "profile_confirmed": True}
        assert expect(http.get("/v1/me/resume", headers=headers), 200) == {"kind": "none"}

        # UC-07: правка после подтверждения не меняет версию до повторного подтверждения.
        edit = {"kind": "choice", "option_ids": ["water", "viewpoints", "quiet_courtyards", "outdoor_sports"]}
        expect(http.put("/v1/profile/answers/P2", json=edit, headers=headers), 200)
        state = expect(http.get("/v1/profile", headers=headers), 200)
        assert state["confirmed_version"] == 1 and state["has_unconfirmed_changes"] is True
        second = expect(http.post("/v1/profile/versions", json={"request_id": str(uuid.uuid4())}, headers=headers), 201)
        assert second["number"] == 2
        state = expect(http.get("/v1/profile", headers=headers), 200)
        assert state["confirmed_version"] == 2 and state["has_unconfirmed_changes"] is False


def exclusive_option_not_combined() -> None:
    with client() as http:
        token, _ = register_with_apple(http)
        headers = auth(token)
        definition = expect(http.get("/v1/questionnaires/profile", headers=headers), 200)
        p13 = next(q for q in definition["questions"] if q["id"] == "P13")  # type: ignore[union-attr, index]
        options: list[Json] = p13["options"]
        exclusive = next(str(o["id"]) for o in options if o.get("exclusive"))
        other = next(str(o["id"]) for o in options if not o.get("exclusive"))
        body = {"kind": "choice", "option_ids": [exclusive, other]}
        expect(http.put("/v1/profile/answers/P13", json=body, headers=headers), 422, "answer_invalid")
        expect(
            http.put("/v1/profile/answers/P13", json={"kind": "choice", "option_ids": [exclusive]}, headers=headers),
            200,
        )


def _first_options(question: Json) -> Json:
    options: list[Json] = question["options"]  # type: ignore[assignment]
    count = int(str(question.get("min_choices") or 1)) if question["type"] == "multi" else 1
    plain = [str(option["id"]) for option in options if not option.get("exclusive")]
    return {"kind": "choice", "option_ids": plain[:count]}


SCENARIOS = [questionnaire_until_confirmed_and_edit, exclusive_option_not_combined]

if __name__ == "__main__":
    for scenario in SCENARIOS:
        scenario()
        print(f"ok  {scenario.__name__}")
