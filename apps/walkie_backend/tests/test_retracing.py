import unittest

from walkie_core.base import LatLon, haversine_m
from walkie_core.planning.retracing import retraced_meters


def point(east: int, north: int = 0) -> LatLon:
    return LatLon(lat=55.73 + north / 1_000_000, lon=37.62 + east / 1_000_000)


class RetracingTests(unittest.TestCase):
    def test_return_inside_one_leg_and_across_stops(self) -> None:
        a, b, c = point(0), point(1000), point(1000, 500)
        expected = haversine_m(b, c) + haversine_m(a, b)
        self.assertAlmostEqual(retraced_meters([[a, b, b, c, b], [b, a]]), expected)

    def test_parallel_sidewalk_crossing_and_joining_point(self) -> None:
        a, b = point(0), point(1000)
        lines = [[a, b], [point(1000, 10), point(0, 10)], [point(500, -100), point(500, 100)], [a, point(-500)]]
        self.assertEqual(retraced_meters(lines), 0.0)

    def test_partial_return_with_different_subdivisions(self) -> None:
        a, b, c, d = (point(x, -x // 2) for x in (0, 250, 500, 1000))
        self.assertAlmostEqual(retraced_meters([[d, c, b], [a, d]]), 0.75 * haversine_m(a, d))
        self.assertAlmostEqual(retraced_meters([[a, d], [c, b]]), haversine_m(c, b))

    def test_disjoint_intervals_no_artificial_connectors(self) -> None:
        a, b, c, d = (point(0, y) for y in (0, 250, 500, 1000))
        self.assertAlmostEqual(retraced_meters([[a, b], [c, d], [d, a]]), 0.75 * haversine_m(d, a))

    def test_same_direction_does_not_inflate_one_return(self) -> None:
        a, b = point(0), point(500)
        self.assertEqual(retraced_meters([[a, b], [a, b]]), 0.0)
        self.assertAlmostEqual(retraced_meters([[a, b], [a, b, a, b]]), 2 * haversine_m(a, b))

    def test_empty_and_degenerate_lines(self) -> None:
        a = point(0)
        self.assertEqual(retraced_meters([]), 0.0)
        self.assertEqual(retraced_meters([[], [a], [a, a]]), 0.0)
