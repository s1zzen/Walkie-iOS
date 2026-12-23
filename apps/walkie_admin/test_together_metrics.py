import csv
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from together_metrics import load_together, load_together_exports

QA = Path(__file__).resolve().parents[2] / "experiments" / "walkie_together" / "qa"


@unittest.skipUnless((QA / "G1.zip").is_file(), "Optional Together QA archives unavailable")
class TogetherMetricsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.input = self.root / "together"
        self.input.mkdir()

    def edited_g1(self, change, supplement=None):
        with ZipFile(QA / "G1.zip") as original, ZipFile(self.input / "G1.zip", "w") as new:
            for name in ("snapshot.csv", "results.csv"):
                reader = csv.DictReader(io.StringIO(original.read(name).decode("utf-8-sig")))
                rows = list(reader)
                change(name, rows)
                out = io.StringIO(newline="")
                writer = csv.DictWriter(out, fieldnames=reader.fieldnames)
                writer.writeheader()
                writer.writerows(rows)
                new.writestr(name, out.getvalue())
            if supplement:
                new.writestr(*supplement)

    def test_existing_synthetic_projections_match_registered_report(self):
        cards = load_together_exports(QA)
        self.assertEqual(["G1", "G2-intent", "G2-paid", "G3"], [c["id"] for c in cards])
        self.assertTrue(all(c["status"] == "Синтетические данные" for c in cards))
        self.assertEqual(cards[0]["rows"][1][1:], ["10", "10", "0", "10", "10", "100 %"])
        self.assertEqual(cards[1]["rows"][0][-1], "0 %")
        self.assertEqual(cards[2]["rows"][0][-2:], ["2000", "200"])
        self.assertEqual(cards[2]["rows"][1][-2:], ["2990", "299"])
        self.assertTrue(any("99 ₽" in note for note in cards[2]["notes"]))
        self.assertEqual(cards[3]["rows"][1][-8:], ["20", "20", "2", "100 %", "10", "10", "10", "0"])

    def test_no_default_sample_and_no_accidental_merging(self):
        shutil.copy(QA / "G1.zip", self.input / "G1.previous.zip")
        self.assertTrue(all(not c["rows"] for c in load_together(self.root)))
        shutil.copy(QA / "G1.zip", self.input / "G1.zip")
        self.assertEqual(load_together(self.root)[0]["status"], "Ошибка выгрузки")
        self.assertFalse(load_together(self.root)[0]["rows"])

    def test_bad_pool_and_broken_zip_are_isolated(self):
        shutil.copy(QA / "G2.paid.zip", self.input / "G1.zip")
        (self.input / "G2.intent.zip").write_bytes(b"corrupt")
        shutil.copy(QA / "G3.zip", self.input / "G3.zip")
        cards = load_together(self.root)
        self.assertEqual([c["status"] for c in cards], ["Ошибка выгрузки", "Ошибка выгрузки", "Нет выгрузки", "Ошибка выгрузки"])
        self.assertFalse(cards[0]["rows"])

    def test_main_missing_result_preserves_missingness_and_itt_bounds(self):
        def incomplete(name, rows):
            if name == "snapshot.csv":
                rows[0]["sample_kind"] = "main"
            else:
                rows[0].update(n_known="9", n_missing="1", cr_start="")
                rows[1].update(delta_b_minus_a="", ci_low="", ci_high="")

        self.edited_g1(incomplete, ("missing_bounds.csv", "delta_min,delta_max\n0.9,1\n"))
        card = load_together(self.root)[0]
        self.assertEqual(card["status"], "Основная выборка")
        self.assertEqual(card["rows"][0][-1], "—")
        self.assertTrue(any("90 до 100 п. п." in note for note in card["notes"]))
        self.assertTrue(any("недостаточно данных" in note for note in card["notes"]))

    def test_untyped_snapshot_refused(self):
        def invalid(name, rows):
            if name == "snapshot.csv":
                rows[0]["sample_kind"] = ""

        self.edited_g1(invalid)
        self.assertEqual(load_together(self.root)[0]["status"], "Ошибка выгрузки")


if __name__ == "__main__":
    unittest.main()
