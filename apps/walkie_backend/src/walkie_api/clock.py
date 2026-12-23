import datetime as dt


def utcnow() -> dt.datetime:
    """Единая точка текущего времени API (ядро время получает аргументом)."""
    return dt.datetime.now(dt.UTC)
