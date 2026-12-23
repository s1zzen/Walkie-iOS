from collections.abc import Callable, Iterator
from itertools import combinations, pairwise

from walkie_core.base import haversine_m
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import PlannedRoute, PlanningProblem
from walkie_core.planning.scoring import step_index

# Один исходный маршрут и не более шести альтернатив требуют полной геометрии.
_SHORTLIST = 6
_MIN_GAIN_M = 10
_REPLACE_COST_M = 10
_MIN_SCORE_RATIO = 0.9


def _alternatives(problem: PlanningProblem, initial: PlannedRoute) -> Iterator[tuple[list[Place], bool]]:
    order = [stop.place for stop in initial.stops]
    taken = {p.id for p in order}
    for i, j in combinations(range(len(order)), 2):
        middle = order[i : j + 1]
        yield order[:i] + middle[::-1] + order[j + 1 :], False
        if j > i + 1:
            yield order[:i] + middle[1:] + middle[:1] + order[j + 1 :], False
            yield order[:i] + middle[-1:] + middle[:-1] + order[j + 1 :], False

    for i, stop in enumerate(initial.stops):
        old = stop.place
        named = set(problem.required_categories).intersection(old.categories)
        step = step_index(problem.sequence, old)
        for candidate in problem.candidates:
            place = candidate.place
            # Состав интересов и запрошенные типы остаются теми же. Проверка
            # порядка сама по себе не обнаружит исчезнувший шаг из фразы.
            if (
                place.id not in taken
                and place.interest == old.interest
                and candidate.score >= stop.score * _MIN_SCORE_RATIO
                and named.issubset(place.categories)
                and step_index(problem.sequence, place) == step
            ):
                yield [*order[:i], place, *order[i + 1 :]], True


def _detour_estimate(route: PlannedRoute) -> float:
    """Оценка возможного возврата возле остановок только для отбора на проверку."""
    points = [route.start, *(stop.place.location for stop in route.stops)]
    if route.finish is not None:
        points.append(route.finish)
    total = 0.0
    for i, (incoming, outgoing) in enumerate(pairwise(route.legs)):
        # Избыток двух пеших переходов над прямой между соседями включает
        # оба прохода по ответвлению. Обход препятствия тоже даёт избыток,
        # поэтому итоговое решение принимаем только по реальной геометрии.
        a, b = incoming.distance_m, outgoing.distance_m
        excess = a + b - haversine_m(points[i], points[i + 2])
        total += max(0.0, min(a, b, excess / 2))
    return total


def _shortlist(options: list[tuple[PlannedRoute, bool]]) -> Iterator[tuple[PlannedRoute, bool]]:
    """Чередуем короткие варианты и варианты с меньшим риском возвратов."""
    by_length = sorted(options, key=lambda item: (item[0].distance_m, item[1], -item[0].score))
    by_detour = sorted(by_length, key=lambda item: _detour_estimate(item[0]))
    seen: set[tuple[str, ...]] = set()
    for pair in zip(by_length, by_detour, strict=True):
        for route, replaced in pair:
            ids = tuple(stop.place.id for stop in route.stops)
            if ids not in seen:
                seen.add(ids)
                yield route, replaced
                if len(seen) == _SHORTLIST:
                    return


def refine(
    problem: PlanningProblem,
    initial: PlannedRoute,
    schedule: Callable[[list[Place]], PlannedRoute | None],
    retrace: Callable[[PlannedRoute], float],
) -> PlannedRoute:
    """Сокращает возвраты. schedule пересчитывает и валидирует каждую альтернативу."""
    baseline = retrace(initial)
    if baseline < _MIN_GAIN_M:
        return initial

    distance = initial.distance_m
    options = []
    for order, replaced in _alternatives(problem, initial):
        route = schedule(order)
        if route is not None and 10 * route.distance_m <= 11 * distance:
            options.append((route, replaced))

    best = initial
    best_gain = 0.0
    for route, replaced in _shortlist(options):
        # Дополнительный метр пути должен убрать хотя бы метр возврата.
        # Сокращение длины само по себе не оправдывает замену остановки.
        gain = baseline - retrace(route) - max(0, route.distance_m - distance)
        if replaced:
            gain -= _REPLACE_COST_M
        if gain >= _MIN_GAIN_M and (gain, -route.distance_m) > (best_gain, -best.distance_m):
            best, best_gain = route, gain
    return best
