import itertools
import typing as t

from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place
from walkie_core.context.features import CATEGORY_FACTOR
from walkie_core.planning.problem import PlannedRoute, PlanningProblem
from walkie_core.planning.scoring import step_index
from walkie_core.planning.travel import TravelEstimator, assemble
from walkie_core.planning.validator import COMPLETION_VIOLATIONS, validate

# Цена времени при вставке: доля бюджета, пересчитанная в очки скоринга. Если вставка застряла,
# строим заново с более высокой ценой – ближние места оставляют запас под остальные.
TIME_PENALTIES = (1.0, 2.0, 4.0)
# Повтор категории в маршруте: множитель ценности за каждое уже выбранное место той же категории.
REPEAT_FACTOR = 0.6
MAX_SWAP_ROUNDS = 24
# Якорь первого места: удаленность от старта в очках скоринга за километр; сколько вариантов якорей пробовать.
ANCHOR_DISTANCE_PENALTY_PER_KM = 0.3
ANCHOR_OPTIONS = 2
# Добор времени: маршрут короче этой доли бюджета растягивает посещения. Множитель – сколько базового
# времени посещения можно добавить сверху (в парке можно гулять вдвое дольше, у памятника – нет).
STRETCH_TARGET = 0.95
# Знаменитое место (есть статья в Википедии) – дольше: Кремль за 5 минут не осматривают.
FAMOUS_RATING = 4.5
FAMOUS_STRETCH_S = 1200
WISHED_STRETCH = 2.0
# Минимум времени на месте, до которого растяжение доводит в первую очередь.
STRETCH_FLOOR_S: dict[Interest, int] = {
    Interest.FOOD_MARKETS: 2700,
    Interest.COFFEE_DESSERTS: 1200,
    Interest.PARKS_NATURE: 1200,
    Interest.WATER: 1200,
}
FAMOUS_FLOOR_S = 1200
# Переход длиннее этого – штраф при вставке пропорционально лишнему (долго идти до первой точки и между точками).
SOFT_LEG_M = 900
LONG_LEG_WEIGHT = 0.15
# Соседние места одной категории (два сквера подряд) – ценность вставки ниже.
NEIGHBOR_REPEAT_FACTOR = 0.7
OUTDOOR_ART_STRETCH = 0.25
STRETCH_FACTOR: dict[Interest, float] = {
    Interest.PARKS_NATURE: 2.0,
    Interest.WATER: 2.0,
    Interest.MUSEUMS_EXHIBITIONS: 0.25,
    Interest.COFFEE_DESSERTS: 1.0,
    Interest.FOOD_MARKETS: 1.5,
    Interest.VIEWPOINTS: 1.0,
    Interest.LOCAL_SHOPS: 1.0,
    Interest.CONTEMPORARY_ART: 1.0,
    Interest.QUIET_COURTYARDS: 1.0,
    Interest.OUTDOOR_SPORTS: 1.0,
    Interest.PHOTOGENIC_PLACES: 0.5,
    Interest.ARCHITECTURE_HISTORY: 0.5,
}


class RouteBuilder(t.Protocol):
    name: str

    def build(self, problem: PlanningProblem, n: int) -> PlannedRoute | None:
        """Ровно n мест из кандидатов, допустимый маршрут или None."""
        ...


class GreedyRouteBuilder:
    """Ядро пилота: якоря первого и последнего места, жадная вставка между ними по скорингу с ценой времени,
    2-opt, добор длительности заменами, растяжение посещений до бюджета."""

    name = "greedy"

    def __init__(self, estimator: TravelEstimator) -> None:
        self._estimator = estimator

    def build(self, problem: PlanningProblem, n: int) -> PlannedRoute | None:
        scores = {candidate.place.id: candidate.score for candidate in problem.candidates}
        pool = [candidate.place for candidate in problem.candidates]
        for penalty in TIME_PENALTIES:
            for first, last in self._anchor_options(problem, pool, scores):
                order = self._insert_all(problem, n, pool, scores, penalty, first, last)
                if order is None:
                    continue
                front, back = int(first is not None), int(last is not None)
                order = self._two_opt(problem, order, scores, front, back)
                # Сначала дольше на местах, и только если не хватает – менять места на более далекие.
                route = self.schedule(problem, order, scores) or self.schedule(
                    problem, self._fill_duration(problem, order, pool, scores, front, back), scores
                )
                if route is not None:
                    return route
        return None

    def _anchor_options(
        self, problem: PlanningProblem, pool: list[Place], scores: t.Mapping[str, float]
    ) -> list[tuple[Place | None, Place | None]]:
        """Лучшие места для якорей: первое – с поправкой на удаленность от старта, последнее – по скорингу."""
        firsts: list[Place | None] = [None]
        lasts: list[Place | None] = [None]
        if problem.first_interest is not None:
            options = _step_places(problem, [p for p in pool if p.interest is problem.first_interest], 0)
            options.sort(
                key=lambda p: self._estimator.meters(problem.start, p.location)
                * ANCHOR_DISTANCE_PENALTY_PER_KM / 1000 - scores[p.id]
            )
            firsts = list(options[:ANCHOR_OPTIONS]) or [None]
        if problem.last_interest is not None:
            last = _step_places(
                problem, [p for p in pool if p.interest is problem.last_interest], len(problem.sequence) - 1
            )
            options = sorted(last, key=lambda p: -scores[p.id])
            lasts = list(options[:ANCHOR_OPTIONS]) or [None]
        return [(f, la) for f, la in itertools.product(firsts, lasts) if f is None or la is None or f.id != la.id]

    def _insert_all(
        self,
        problem: PlanningProblem,
        n: int,
        pool: list[Place],
        scores: t.Mapping[str, float],
        penalty: float,
        first: Place | None,
        last: Place | None,
    ) -> list[Place] | None:
        order: list[Place] = [p for p in (first, last) if p is not None]
        front, back = int(first is not None), int(last is not None)
        if len(order) > n:
            return None
        # Названные типы ("и потом в кино") – до всего остального: сеанс на 2 часа иначе не влезает после
        # семи коротких остановок. Не влезает вовсе (закрыто) – пропускается.
        for category in problem.required_categories:
            if len(order) < n and not any(category in p.categories for p in order):
                named = [p for p in pool if p not in order and category in p.categories]
                order = self._best_insertion(problem, order, named, scores, penalty, front, back) or order
        while len(order) < n:
            venue_only = problem.require_venue and len(order) == n - 1 and not any(p.is_venue for p in order)
            options = [p for p in pool if p not in order and (p.is_venue or not venue_only)]
            missing = set(problem.required_interests) - {p.interest for p in order}
            missing_categories = {c for c in problem.required_categories if not any(c in p.categories for p in order)}
            # Названные типы мест – первыми, пока для них есть место; желания – когда слотов остается впритык.
            named = [p for p in options if not missing_categories.isdisjoint(p.categories)]
            wished = [p for p in options if p.interest in missing] if len(missing) >= n - len(order) else []
            # Желание, которое никуда не встает, не обрывает сборку: тогда – любое допустимое место.
            best = None
            for group in (named, wished, options):
                best = best or (
                    self._best_insertion(problem, order, group, scores, penalty, front, back) if group else None
                )
            if best is None:
                return None
            order = best
        return order

    def _best_insertion(
        self,
        problem: PlanningProblem,
        order: list[Place],
        options: list[Place],
        scores: t.Mapping[str, float],
        penalty: float,
        front: int,
        back: int,
    ) -> list[Place] | None:
        current = self._route(problem, order, scores)
        best: tuple[float, list[Place]] | None = None
        for place in options:
            repeats = sum(1 for p in order if p.interest is place.interest)
            worth = scores[place.id] * REPEAT_FACTOR**repeats
            # Множитель названного типа – только первому такому месту: второе кафе после кофейни – повтор.
            named = set(problem.required_categories) & set(place.categories)
            if named and all(any(c in p.categories for p in order) for c in named):
                worth /= CATEGORY_FACTOR
            for position in range(front, len(order) - back + 1):
                candidate = [*order[:position], place, *order[position:]]
                route = self._route(problem, candidate, scores)
                if not self._partially_valid(route, problem):
                    continue
                # Цена – доля бюджета времени или предела дистанции, смотря что расходуется быстрее.
                spent = max(
                    (route.duration_s - current.duration_s) / problem.budget_s,
                    (route.distance_m - current.distance_m) / problem.distance_limit_m,
                )
                neighbors = order[max(position - 1, 0) : position + 1]
                near_repeat = NEIGHBOR_REPEAT_FACTOR if any(p.interest is place.interest for p in neighbors) else 1.0
                long_legs = _long_legs(route) - _long_legs(current)
                value = worth * near_repeat - penalty * spent - LONG_LEG_WEIGHT * long_legs
                if best is None or value > best[0]:
                    best = (value, candidate)
        return best[1] if best else None

    def _two_opt(
        self, problem: PlanningProblem, order: list[Place], scores: t.Mapping[str, float], front: int, back: int
    ) -> list[Place]:
        best = order
        best_time = self._route(problem, order, scores).walking_s
        improved = True
        while improved:
            improved = False
            for i in range(front, len(best) - back - 1):
                for j in range(i + 1, len(best) - back):
                    candidate = [*best[:i], *reversed(best[i : j + 1]), *best[j + 1 :]]
                    route = self._route(problem, candidate, scores)
                    if route.walking_s < best_time and self._partially_valid(route, problem):
                        best, best_time, improved = candidate, route.walking_s, True
        return best

    def _fill_duration(
        self,
        problem: PlanningProblem,
        order: list[Place],
        pool: list[Place],
        scores: t.Mapping[str, float],
        front: int,
        back: int,
    ) -> list[Place]:
        """Маршрут короче нижней границы: менять места (кроме якорей) на более далекие, пока не войдет в допуск."""
        current = order
        for _ in range(MAX_SWAP_ROUNDS):
            duration = self._route(problem, current, scores).duration_s
            if duration >= problem.min_duration_s:
                return current
            best: tuple[float, list[Place]] | None = None
            for index in range(front, len(current) - back):
                removed = current[index]
                rest = current[:index] + current[index + 1 :]
                keeps_venue = not problem.require_venue or any(p.is_venue for p in rest)
                for place in pool:
                    if place in current or (not keeps_venue and not place.is_venue):
                        continue
                    for position in range(front, len(rest) - back + 1):
                        candidate = [*rest[:position], place, *rest[position:]]
                        route = self._route(problem, candidate, scores)
                        if route.duration_s <= duration or not self._partially_valid(route, problem):
                            continue
                        gain = min(route.duration_s, problem.min_duration_s) - duration
                        value = gain / problem.budget_s + scores[place.id] - scores[removed.id]
                        if best is None or value > best[0]:
                            best = (value, candidate)
            if best is None:
                return current
            current = best[1]
        return current

    def schedule(
        self, problem: PlanningProblem, order: list[Place], scores: t.Mapping[str, float]
    ) -> PlannedRoute | None:
        """Дольше в парке, кафе, у знаменитого места – до STRETCH_TARGET бюджета. Допустимый маршрут или None."""
        route = self._route(problem, order, scores)
        gap = STRETCH_TARGET * problem.budget_s - route.duration_s
        room = {p.id: _stretch_room(problem, p) for p in order}
        # Сначала довести до минимума ужин, кофе, парк и знаменитое место (5 минут у Кремля – не осмотр),
        # остаток – поровну по запасу.
        floor = {p.id: min(room[p.id], float(max(0, _floor_s(p) - problem.visit_of(p)))) for p in order}
        if gap > 0 and sum(room.values()) > 0:
            floor_total = sum(floor.values())
            floor_share = min(1.0, gap / floor_total) if floor_total else 0.0
            first = {place_id: value * floor_share for place_id, value in floor.items()}
            rest = {place_id: room[place_id] - first[place_id] for place_id in room}
            left, rest_total = gap - sum(first.values()), sum(rest.values())
            share = min(1.0, left / rest_total) if left > 0 and rest_total else 0.0
            extra = {place_id: round(first[place_id] + rest[place_id] * share) for place_id in room}
            stretched = assemble(problem, order, scores, self._estimator, self.name, extra)
            if not validate(stretched, problem, len(order)):
                return stretched
        return None if validate(route, problem, len(order)) else route

    def _route(self, problem: PlanningProblem, order: t.Sequence[Place], scores: t.Mapping[str, float]) -> PlannedRoute:
        return assemble(problem, order, scores, self._estimator, self.name)

    def _partially_valid(self, route: PlannedRoute, problem: PlanningProblem) -> bool:
        violations = validate(route, problem, len(route.stops))
        return all(violation in COMPLETION_VIOLATIONS for violation in violations)


def _step_places(problem: PlanningProblem, options: list[Place], step: int) -> list[Place]:
    """Якорь при порядке из фразы – место первого (последнего) шага: "винный, потом сыр" – винный магазин,
    а не любой магазин."""
    matching = [p for p in options if problem.sequence and step_index(problem.sequence, p) == step]
    return matching or options


def _long_legs(route: PlannedRoute) -> float:
    return sum(max(0, leg.distance_m - SOFT_LEG_M) for leg in route.legs) / SOFT_LEG_M


def _floor_s(place: Place) -> int:
    floor = STRETCH_FLOOR_S.get(place.interest, 0)
    return max(floor, FAMOUS_FLOOR_S) if (place.rating or 0) >= FAMOUS_RATING else floor


def _stretch_room(problem: PlanningProblem, place: Place) -> float:
    """Запас времени сверх базового посещения: больше у знаменитых мест и у категорий, которые просили;
    у уличного арт-объекта – меньше, чем у галереи той же категории. Сеанс в кино не растягивается."""
    if problem.named_visit(place) is not None:
        return 0.0
    famous = FAMOUS_STRETCH_S if (place.rating or 0) >= FAMOUS_RATING else 0
    factor = STRETCH_FACTOR[place.interest] * (WISHED_STRETCH if place.interest in problem.required_interests else 1)
    if place.outdoor and place.interest is Interest.CONTEMPORARY_ART:
        factor *= OUTDOOR_ART_STRETCH
    return problem.visit_s[place.interest] * factor + famous
