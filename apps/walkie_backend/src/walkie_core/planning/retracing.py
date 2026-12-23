from collections.abc import Sequence
from itertools import pairwise
from math import gcd

from walkie_core.base import LatLon, haversine_m

# Разрешение координат геометрии OSRM в градусах.
_SCALE = 1_000_000
_Interval = tuple[int, int]


def _remember(intervals: list[_Interval], start: int, end: int) -> None:
    """Храним объединение пройденных участков, чтобы не учитывать одни метры дважды."""
    i = 0
    while i < len(intervals) and intervals[i][1] < start:
        i += 1
    j = i
    while j < len(intervals) and intervals[j][0] <= end:
        start = min(start, intervals[j][0])
        end = max(end, intervals[j][1])
        j += 1
    intervals[i:j] = [(start, end)]


def retraced_meters(lines: Sequence[Sequence[LatLon]]) -> float:
    """Метры каждого прохода, ранее пройденные в противоположном направлении.

    Используем полные линии OSRM в порядке обхода. Учитываем только совпадающие
    участки в точности сетки OSRM, даже если на прямой разные промежуточные точки.
    Между концом одной линии и началом следующей ребро не добавляем.
    """
    seen: dict[tuple[int, int, int, bool], list[_Interval]] = {}
    total = 0.0
    for line in lines:
        for a, b in pairwise(line):
            x, y = round(a.lon * _SCALE), round(a.lat * _SCALE)
            u, v = round(b.lon * _SCALE), round(b.lat * _SCALE)
            dx, dy = u - x, v - y
            step = gcd(dx, dy)
            if not step:
                continue

            # Приводим вектор к одному направлению. Смещение прямой различает
            # параллельные тротуары. Положение на ней задаёт долгота или широта.
            forward = (dx, dy) > (0, 0)
            divisor = step if forward else -step
            dx, dy = dx // divisor, dy // divisor
            offset = x * dy - y * dx
            start, end = sorted((x, u) if dx else (y, v))
            reverse = seen.get((dx, dy, offset, not forward), [])
            overlap = sum(max(0, min(end, hi) - max(start, lo)) for lo, hi in reverse)
            if overlap:
                total += haversine_m(a, b) * overlap / (end - start)
            _remember(seen.setdefault((dx, dy, offset, forward), []), start, end)
    return total
