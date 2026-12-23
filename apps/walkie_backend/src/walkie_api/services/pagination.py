import base64
import datetime as dt
import uuid

from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import ProblemCode


def encode_cursor(at: dt.datetime, id_: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{id_}".encode()).decode()


def decode_cursor(cursor: str | None) -> tuple[dt.datetime, uuid.UUID] | None:
    """Курсор "время|id" для лент "новые сверху"."""
    if not cursor:
        return None
    try:
        at, _, id_ = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        return dt.datetime.fromisoformat(at), uuid.UUID(id_)
    except ValueError as exc:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="cursor is invalid") from exc
