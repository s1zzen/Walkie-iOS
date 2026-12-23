import typing as t

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute, APIRouter
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import BaseRoute

from walkie_api.schemas.generated import FieldError, Problem, ProblemCode, ProblemHint

PROBLEM_MEDIA_TYPE = "application/problem+json"


class ApiProblem(Exception):
    """Ошибка API, отдается как application/problem+json по схеме Problem."""

    def __init__(
        self,
        code: ProblemCode,
        status: int,
        detail: str | None = None,
        hints: list[ProblemHint] | None = None,
        retry_after_s: int | None = None,
        attempts_left: int | None = None,
    ) -> None:
        super().__init__(code.value)
        self.problem = Problem(
            type="about:blank",
            title=code.value,
            status=status,
            code=code,
            detail=detail,
            hints=hints,
            retry_after_s=retry_after_s,
            attempts_left=attempts_left,
        )


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiProblem, _api_problem)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)


def problem_response(problem: Problem, headers: t.Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(mode="json", exclude_none=True),
        status_code=problem.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


async def _api_problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiProblem)
    return problem_response(exc.problem)


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        FieldError(field=".".join(str(part) for part in error["loc"][1:]) or "body", message=str(error["msg"]))
        for error in exc.errors()
    ]
    return problem_response(validation_problem(errors))


def validation_problem(errors: list[FieldError]) -> Problem:
    """422: email_invalid, если ошибка только в адресе почты (UC-03, ход 2а), иначе validation_error."""
    code = ProblemCode.VALIDATION_ERROR
    if errors and all(error.field.split(".")[-1] == "email" for error in errors):
        code = ProblemCode.EMAIL_INVALID
    return Problem(type="about:blank", title=code.value, status=422, code=code, field_errors=errors)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    # Неизвестный путь, метод, неразбираемое тело: в ProblemCode нет общего кода, отдаем validation_error.
    # Неразбираемый JSON (400 у FastAPI) по контракту – 422.
    assert isinstance(exc, StarletteHTTPException)
    status = 422 if exc.status_code == 400 else exc.status_code
    problem = Problem(type="about:blank", title=str(exc.detail), status=status, code=ProblemCode.VALIDATION_ERROR)
    headers = dict(exc.headers or {})
    if status == 405:
        headers["Allow"] = ", ".join(sorted(_allowed_methods(request)))
    return problem_response(problem, headers)


def _allowed_methods(request: Request) -> set[str]:
    """Методы всех маршрутов пути: Starlette берет Allow из одного маршрута, а у пути их бывает несколько.

    Статический путь важнее шаблона: /v1/friends/invite-link не наследует методы /v1/friends/{userId}.
    """
    matched = [route for route in _api_routes(request.app.routes) if route.path_regex.match(request.url.path)]
    fewest = min((route.path.count("{") for route in matched), default=0)
    return {method for route in matched if route.path.count("{") == fewest for method in route.methods or set()}


def _api_routes(routes: t.Sequence[BaseRoute]) -> t.Iterator[APIRoute]:
    """FastAPI 0.143 держит подключенные роутеры обертками; пути в них полные (роутеры без prefix)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif isinstance(router := getattr(route, "original_router", None), APIRouter):
            yield from _api_routes(router.routes)
