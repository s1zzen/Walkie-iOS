import json
import typing as t

from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import JsonValue

from walkie_api.contract import request_body_validator
from walkie_api.problems import problem_response, validation_problem
from walkie_api.schemas.generated import FieldError

MAX_FIELD_ERRORS = 20


class ContractRoute(APIRoute):
    """Тело запроса проверяется по схеме операции из openapi.yml до обработчика (422 validation_error).

    Сгенерированные pydantic-модели мягче контракта: принимают null, даты числом, теряют minProperties.
    После проверки тело нормализуется: NUL вырезается (Postgres его не хранит), целые float становятся int.
    """

    def get_route_handler(self) -> t.Callable[[Request], t.Coroutine[None, None, Response]]:
        handler = super().get_route_handler()
        method = next(iter(self.methods or {"GET"}))
        validator = request_body_validator(self.path_format, method)

        async def checked(request: Request) -> Response:
            if validator is None:
                return await handler(request)
            body = await request.body()
            try:
                data: JsonValue = json.loads(body) if body else None
            except ValueError:
                return await handler(request)
            if data is None:
                return await handler(request)
            errors = sorted(validator.iter_errors(data), key=lambda error: [str(p) for p in error.absolute_path])
            if errors:
                return problem_response(
                    validation_problem(
                        [
                            FieldError(
                                field=".".join(str(part) for part in error.absolute_path) or "body",
                                message=error.message[:300],
                            )
                            for error in errors[:MAX_FIELD_ERRORS]
                        ]
                    )
                )
            request._body = json.dumps(_normalized(data), ensure_ascii=False).encode()
            return await handler(request)

        return checked


def _normalized(value: JsonValue) -> JsonValue:
    """Без NUL в строках; 5.0 → 5: для JSON Schema это integer, а strict-модели float в int не принимают."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    if isinstance(value, dict):
        return {key.replace("\x00", ""): _normalized(item) for key, item in value.items()}
    return value
