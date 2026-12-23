import csv
import tempfile
import unittest
from pathlib import Path

from route_metrics import FIELDS, load_route, wilson


def observation(participant, **changes):
    defaults = dict.fromkeys(FIELDS, "")
    defaults.update(sample_kind="live", experiment="I1", protocol_version="1",
                    participant_key=participant, arm="control", outcome="yes",
                    window_start="2026-01-03T08:00:00+03:00", window_end="2026-01-03T14:00:00+03:00",
                    as_of="2026-01-03T16:00:00+03:00")
    defaults.update(changes)
    return defaults


def payment(participant, **changes):
    defaults = dict(experiment="I3", price_kopecks="10000", refund_kopecks="0", cost_kopecks="1000",
                    paid_at="2026-01-03T09:00:00+03:00")
    defaults.update(changes)
    return observation(participant, **defaults)


class RouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def report(self, *rows):
        with (self.directory / "route_observations.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        return load_route(self.directory)

    def test_empty_and_qa(self):
        empty = load_route(self.directory)
        self.assertEqual(self.report(), empty)
        self.assertEqual(self.report(observation("abc", sample_kind="qa"),
                                     payment("abc", sample_kind="sandbox")), empty)
        self.assertEqual(empty[0]["rows"][0][5], "—")

    def test_complete_comparison_and_independence(self):
        report = self.report(observation("c", outcome="no"), observation("t", arm="treatment"),
                             observation("t", experiment="I2"))
        self.assertEqual(report[0]["rows"][0][1:5], ["1", "0", "0", "0"])
        self.assertEqual(report[1]["rows"][0][1:5], ["1", "1", "0", "0"])
        self.assertIn("100,0 п.п.", report[0]["notes"][0])
        self.assertIn("95% ДИ", report[0]["notes"][0])
        lo, hi = wilson(1, 2)
        self.assertAlmostEqual(lo, 0.09453, places=4)
        self.assertAlmostEqual(hi, 0.90547, places=4)

    def test_missing_and_pending(self):
        report = self.report(observation("c", outcome=""), observation("t", arm="treatment"),
                             observation("t2", arm="treatment", outcome="", window_end="2026-01-04T14:00:00+03:00"))
        self.assertEqual(report[0]["rows"][0][3:5], ["1", "0"])
        self.assertEqual(report[0]["rows"][1][3:5], ["0", "1"])
        self.assertIn("от -50,0 до 100,0", report[0]["notes"][0])

    def test_margin_including_nonbuyers_and_refund(self):
        report = self.report(payment("a", refund_kopecks="3000"), payment("b", outcome="no", paid_at=""),
                             payment("c", price_kopecks="5000", arm="treatment", cost_kopecks=""))
        self.assertEqual(report[2]["rows"][0][-2:], ["100,00 ₽", "25,00 ₽"])
        self.assertEqual(report[2]["rows"][1][-1], "—")

    def test_bad_rows_do_not_publish_partial_metrics_or_identifiers(self):
        private = "private-subject-987"
        for rows in [
            [observation(private), observation(private, arm="treatment")],
            [observation(private, as_of="2026-01-01T00:00:00Z")],
            [observation(private, sample_kind="unexpected")],
            [payment(private, paid_at="2026-01-03T14:00:00+03:00")],
            [payment(private), payment("b", arm="treatment", price_kopecks="15000")],
            [payment(private), payment("b", window_start="2026-01-03T07:00:00+03:00")],
            [observation(private), observation("b", protocol_version="2")],
        ]:
            with self.subTest(rows=len(rows)):
                report = self.report(*rows)
                self.assertEqual(report[0]["status"], "Ошибка импорта")
                self.assertFalse(any(c["rows"] for c in report))
                self.assertNotIn(private, str(report))

    def test_template_matches_importer(self):
        path = Path(__file__).with_name("route_observations_template.csv")
        with path.open(newline="") as stream:
            self.assertEqual(tuple(next(csv.reader(stream))), FIELDS)


if __name__ == "__main__":
    unittest.main()
