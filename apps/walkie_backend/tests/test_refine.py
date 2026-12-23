import datetime as dt
import unittest

from walkie_core.base import LatLon
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import PlannedRoute, PlanningProblem, ScoredPlace
from walkie_core.planning.refine import refine
from walkie_core.planning.travel import assemble
from walkie_core.planning.validator import validate


def place(name: str, *categories: str, interest: Interest = Interest.PARKS_NATURE) -> Place:
    return Place(
        id=name,
        name=name,
        interest=interest,
        categories=categories,
        location=LatLon(lat=55.73, lon=37.62 + (ord(name) - 64) * 0.006),
        outdoor=True,
    )


def ids(route: PlannedRoute) -> str:
    return "".join(stop.place.id for stop in route.stops)


class RefinementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.problem = PlanningProblem(
            start=LatLon(lat=55.73, lon=37.62),
            finish=None,
            start_at=dt.datetime(2026, 12, 19, 12),
            budget_s=7200,
            candidates=(),
            speed_mps=1.0,
            distance_limit_m=7500,
            max_leg_m=None,
            require_venue=False,
            max_venues=2,
            max_per_interest={},
            visit_s={interest: 300 for interest in Interest},
            visit_radius_m=40,
            tolerance_min=0.1,
            tolerance_max=1.1,
        )
        self.lengths: dict[tuple[LatLon, LatLon], int] = {}
        self.checked: list[str] = []
        self.returns: dict[str, float] = {}

    def meters(self, a: LatLon, b: LatLon) -> float:
        return self.lengths.get((a, b), 500)

    def schedule(self, order: list[Place]) -> PlannedRoute | None:
        scores = {c.place.id: c.score for c in self.problem.candidates}
        route = assemble(self.problem, order, scores, self, "test")
        return None if validate(route, self.problem, len(order)) else route

    def retrace(self, route: PlannedRoute) -> float:
        self.checked.append(ids(route))
        return self.returns.get(ids(route), 100.0)

    def initial(self, order: list[Place], *extra: ScoredPlace) -> PlannedRoute:
        pool = tuple(ScoredPlace(place=p, score=1.0) for p in order) + extra
        self.problem = self.problem.model_copy(update={"candidates": pool})
        route = self.schedule(order)
        assert route is not None
        return route

    def test_short_return_needs_no_search(self) -> None:
        route = self.initial([place("A"), place("B")])
        self.returns["AB"] = 9.9
        self.assertIs(refine(self.problem, route, self.schedule, self.retrace), route)
        self.assertEqual(self.checked, ["AB"])

    def test_can_reverse_or_relocate_without_replacing(self) -> None:
        route = self.initial([place("A"), place("B"), place("C")])
        for selected in ("CBA", "BCA", "CAB"):
            self.returns = {selected: 0.0}
            result = refine(self.problem, route, self.schedule, self.retrace)
            self.assertEqual(ids(result), selected)

    def test_extra_distance_must_pay_off_and_stay_under_cap(self) -> None:
        a, b = place("A"), place("B")
        route = self.initial([a, b])
        self.returns = {"AB": 150.0, "BA": 20.0}
        self.lengths[b.location, a.location] = 601
        self.assertIs(refine(self.problem, route, self.schedule, self.retrace), route)
        self.assertEqual(self.checked, ["AB"])
        self.lengths[b.location, a.location] = 600
        self.assertEqual(ids(refine(self.problem, route, self.schedule, self.retrace)), "BA")
        self.returns["BA"] = 65.0
        self.assertIs(refine(self.problem, route, self.schedule, self.retrace), route)

    def test_replacement_retains_named_category_interest_and_step(self) -> None:
        self.problem = self.problem.model_copy(
            update={
                "sequence": ("garden", "monument"),
                "required_categories": ("park",),
                "required_interests": (Interest.PARKS_NATURE,),
                "first_interest": Interest.PARKS_NATURE,
                "last_interest": Interest.ARCHITECTURE_HISTORY,
            }
        )
        route = self.initial(
            [place("A", "garden", "park"), place("B", "monument", interest=Interest.ARCHITECTURE_HISTORY)],
            ScoredPlace(place=place("C", "garden"), score=1.0),
            ScoredPlace(place=place("D", "park"), score=1.0),
            ScoredPlace(place=place("E", "garden", "park"), score=0.4),
            ScoredPlace(place=place("F", "garden", "park", interest=Interest.WATER), score=1.2),
            ScoredPlace(place=place("G", "garden", "park"), score=0.95),
        )
        self.returns["GB"] = 85.0
        self.assertIs(refine(self.problem, route, self.schedule, self.retrace), route)
        self.assertEqual(self.checked, ["AB", "GB"])
        self.returns["GB"] = 5.0
        self.assertEqual(ids(refine(self.problem, route, self.schedule, self.retrace)), "GB")

    def test_only_six_alternatives_need_geometry(self) -> None:
        self.problem = self.problem.model_copy(update={"finish": LatLon(lat=55.74, lon=37.625)})
        route = self.initial([place(c) for c in "ABCDE"])
        self.assertIs(refine(self.problem, route, self.schedule, self.retrace), route)
        self.assertEqual(len(self.checked), 7)
        self.assertEqual(len(set(self.checked)), 7)
