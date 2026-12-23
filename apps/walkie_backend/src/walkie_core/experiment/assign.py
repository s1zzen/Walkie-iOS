import enum
import hashlib
import typing as t
import uuid


class ContextBranch(enum.StrEnum):
    C0 = "C0"
    C1 = "C1"
    C2 = "C2"


T = t.TypeVar("T")


def assign_k(route_id: uuid.UUID, levels: t.Sequence[int], salt: str) -> int:
    """Уровень k на запрос построения: детерминированный хеш от route_id, клиенту не отдается."""
    return _pick(route_id, levels, salt)


def assign_branch(user_id: uuid.UUID, salt: str) -> ContextBranch:
    """Ветка C пользователю, один раз при регистрации."""
    return _pick(user_id, list(ContextBranch), salt)


def _pick(entity_id: uuid.UUID, levels: t.Sequence[T], salt: str) -> T:
    digest = hashlib.sha256(f"{salt}:{entity_id}".encode()).digest()
    return levels[int.from_bytes(digest[:8], "big") % len(levels)]
