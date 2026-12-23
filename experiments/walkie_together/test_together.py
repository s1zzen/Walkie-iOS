import csv
import io
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from together import Together, POOLS, stamp, uid
from reporting import CONTRACTS, snapshot, t975, welch, newcombe, summarize
from scenarios import Scenario, demo_run


class Cases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "db"
        self.t = Scenario(self.path)
        self.addCleanup(self.t.s.db.close)
        for pool in POOLS:
            self.t.call(pool, "configure", sample_kind="qa", k=3)

    def report(self, pool, days=63):
        self.t.time += timedelta(days=days)
        if pool == "G2.paid":
            self.t.reconcile_demo()
        return snapshot(self.t.s, pool, stamp(self.t.time))

    def test_assignment_concurrency(self):
        # Independent writers racing on one plan must receive one assignment.
        scr = self.t.screen("G3", 1)
        self.t.time += timedelta(seconds=1)

        def worker(n):
            db = Together(self.path, lambda: self.t.time)
            try:
                return db.run(
                    dict(
                        request_id="r" + str(n),
                        op="assign",
                        pool="G3",
                        plan_id="p",
                        screen_id=scr["screen_id"],
                        prior_status={p: "unknown" for p in scr["members"]},
                    )
                )
            finally:
                db.db.close()

        with ThreadPoolExecutor(4) as threads:
            results = list(threads.map(worker, range(8)))
        self.assertTrue(all(r == results[0] for r in results))
        self.assertEqual(len(self.t.s.rows("G3", "roster")), 2)

    def test_g1_both_arms_default_and_votes(self):
        offers = []
        for i in range(2):
            s, o = self.t.setup("G1", i)
            org = s["organizer_id"]
            self.t.event("G1", o, "routes_shown", org)
            with self.assertRaises(ValueError):
                self.t.event(
                    "G1", o, "walk_started", s["members"][0], route_id=o["routes"][0]
                )
            with self.assertRaises(ValueError):
                self.t.event("G1", o, "walk_started", org, route_id="foreign")
            if o["arm"] == "B":
                for r in o["routes"]:
                    self.t.event("G1", o, "vote_saved", s["members"][0], route_id=r)
            self.t.event("G1", o, "walk_started", org, route_id=o["routes"][0])
            state = self.t.s.route_state(o["assignment_id"])
            self.assertEqual(state["selected"], o["routes"][0])
            self.assertEqual(sum(state["votes"].values()), int(o["arm"] == "B"))
            self.assertEqual(state["votes"][o["routes"][-1]], int(o["arm"] == "B"))
            offers.append(len(o["routes"]))
        data = self.report("G1")
        self.assertEqual(sorted(offers), [1, 3])
        self.assertEqual(sum(r["shown"] for r in data["routes"]), 4)
        self.assertEqual(sum(u["n_voters"] for u in data["units"]), 1)
        self.assertEqual([u["started_24h"] for u in data["units"]], [1, 1])

    def test_idempotency_and_conflicts(self):
        s, o = self.t.setup("G1", 1)
        cmd = dict(
            pool="G1",
            op="event",
            request_id=uid(),
            event_id="evt",
            event_name="routes_shown",
            assignment_id=o["assignment_id"],
            plan_id=o["plan_id"],
            actor_id=s["organizer_id"],
        )
        first = self.t.s.run(cmd)
        self.assertEqual(first, self.t.s.run(cmd))
        self.assertEqual(first, self.t.s.run(dict(cmd, request_id=uid())))
        for change in (
            dict(event_name="render_error"),
            dict(request_id=uid(), event_name="render_error"),
        ):
            with self.assertRaises(ValueError):
                self.t.s.run(dict(cmd, **change))
        self.assertEqual(len(self.t.s.rows("G1", "events")), 1)

    def test_g1_boundary_zero_and_immature(self):
        s, o = self.t.setup("G1", 1)
        self.t.event("G1", o, "routes_shown", s["organizer_id"])
        self.assertIsNone(self.report("G1", 0)["units"][0]["started_24h"])
        self.t.time += timedelta(hours=24)
        self.t.event(
            "G1", o, "walk_started", s["organizer_id"], route_id=o["routes"][0]
        )
        self.assertEqual(self.report("G1", 2)["units"][0]["started_24h"], 0)

    def test_recruitment_pause_deadline_and_overlap(self):
        s, o = self.t.setup("G1", 1)
        self.t.call("G1", "audit", issue_type="pause", resolution="QA")
        with self.assertRaisesRegex(ValueError, "paused"):
            self.t.setup("G1", 2)
        self.t.call("G1", "audit", issue_type="restart", resolution="QA")
        self.t.setup("G1", 3)
        gs = self.t.screen("G3", 1)
        cmd = dict(
            request_id=uid(),
            pool="G3",
            op="screen",
            unit_id="other",
            organizer_id=s["organizer_id"],
            members=gs["members"],
            channel="city",
            city="Москва",
            age=29,
            all_consented=True,
            members_adult=True,
            external_overlap=False,
            consent_version="v",
        )
        gs = self.t.s.run(cmd)
        self.t.time += timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "already enrolled"):
            self.t.call(
                "G3",
                "assign",
                screen_id=gs["screen_id"],
                plan_id="other",
                prior_status={p: "new" for p in gs["members"]},
            )
        self.t.time += timedelta(days=42)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.t.setup("G1", 4)

    def test_outage_and_missing_bounds(self):
        s, o = self.t.setup("G1", 1)
        self.t.setup("G1", 2)
        self.t.call(
            "G1",
            "audit",
            issue_type="outage",
            assignment_id=o["assignment_id"],
            resolution="QA",
            affected_from=stamp(self.t.time),
            affected_to=stamp(self.t.time + timedelta(hours=1)),
        )
        data = self.report("G1")
        self.assertEqual(sum(x["n_missing"] for x in data["results"]), 1)
        self.assertIn("missing_bounds", data)
        self.assertEqual(data["results"][1]["decision"], "inconclusive")

    def test_g2_free_second_plan_and_independence(self):
        org = "unreturned"
        self.t.call(
            "G2.intent", "free", organizer_id=org, plan_id="first", channel="city"
        )
        with self.assertRaisesRegex(ValueError, "different plan"):
            self.t.call("G2.intent", "preview", organizer_id=org, plan_id="first")
        s = self.t.screen("G2.intent", 1)
        with self.assertRaisesRegex(ValueError, "preview"):
            self.t.call(
                "G2.intent", "assign", screen_id=s["screen_id"], plan_id="second"
            )
        self.assertEqual(self.report("G2.intent", 0)["funnel"][0]["assignment_id"], "")
        self.assertEqual(
            self.t.s.db.execute("SELECT COUNT(*) FROM participants").fetchone()[0], 0
        )

    def test_g2_intent(self):
        s, o = self.t.setup("G2.intent", 1)
        for name in ("offer_shown", "buy_clicked", "test_notice_shown"):
            self.t.event("G2.intent", o, name, s["organizer_id"])
        with self.assertRaises(ValueError):
            self.t.event("G2.intent", o, "checkout_started", s["organizer_id"])
        with self.assertRaises(ValueError):
            self.t.call("G2.intent", "payment")
        r = self.report("G2.intent")
        self.assertEqual(r["units"][0]["intent_24h"], 1)
        self.assertEqual(r["ledger"], [])

    def test_g2_provider_retries_refunds_and_unpaid(self):
        s, o = self.t.setup("G2.paid", 1)
        self.t.setup("G2.paid", 2)
        org = s["organizer_id"]
        self.t.event("G2.paid", o, "offer_shown", org)
        self.t.pay(
            o, org, "initial_charge", 29900, operation_id="txn", status="pending"
        )
        earlier = stamp(self.t.time)
        self.t.time += timedelta(seconds=2)
        self.t.pay(o, org, "initial_charge", 29900, operation_id="txn")
        self.t.pay(o, org, "initial_charge", 29900, operation_id="txn")
        self.t.pay(o, org, "refund", 900, original_charge_id="txn")
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.t.pay(o, org, "refund", 29900, original_charge_id="txn")
        self.assertEqual(
            snapshot(self.t.s, "G2.paid", earlier)["ledger"][0]["status"], "pending"
        )
        report = self.report("G2.paid")
        self.assertEqual(len(report["ledger"]), 2)
        self.assertEqual([u["net_60d_kopecks"] for u in report["units"]], [29000, 0])
        self.assertEqual(report["units"][0]["paid_24h"], 1)
        self.assertEqual(report["results"][1]["decision"], "inconclusive")

    def test_no_ledger_reconciliation_leaves_absence_unknown(self):
        self.t.setup("G2.paid", 1)
        self.t.time += timedelta(days=70)
        u = snapshot(self.t.s, "G2.paid", stamp(self.t.time))["units"][0]
        self.assertIsNone(u["paid_24h"])
        self.assertNotIn("net_60d_kopecks", u)
        self.t.reconcile_demo()
        u = snapshot(self.t.s, "G2.paid", stamp(self.t.time))["units"][0]
        self.assertEqual(u["net_60d_kopecks"], 0)

    def test_g2_pending_not_zero(self):
        s, o = self.t.setup("G2.paid", 1)
        self.t.event("G2.paid", o, "offer_shown", s["organizer_id"])
        self.t.pay(o, s["organizer_id"], "initial_charge", 29900, status="pending")
        u = self.report("G2.paid")["units"][0]
        self.assertIsNone(u["paid_24h"])
        self.assertNotIn("net_60d_kopecks", u)

    def test_g3_token_identity_and_cohort(self):
        s, o = self.t.setup("G3", 1)
        person, token = next(iter(o["invitations"].items()))
        fields = dict(invite_id=token, recipient_key=person)
        with self.assertRaises(ValueError):
            self.t.event(
                "G3", o, "answer_saved", "outsider", answer_code="fits", **fields
            )
        self.t.event("G3", o, "first_service_visit", person, **fields)
        for answer in ["fits", "does_not_fit"]:
            self.t.event("G3", o, "answer_saved", person, answer_code=answer, **fields)
        self.t.time += timedelta(hours=48)
        other = s["members"][1]
        self.t.event(
            "G3",
            o,
            "answer_saved",
            other,
            invite_id=o["invitations"][other],
            recipient_key=other,
            answer_code="fits",
        )
        u = self.report("G3")["units"][0]
        self.assertEqual(
            [
                u[k]
                for k in (
                    "n_activated",
                    "n_new_activated",
                    "n_existing_activated",
                    "n_new_acquired",
                )
            ],
            [1, 1, 0, 1],
        )

    def test_registration_gate_and_sample_isolation(self):
        db = Together(":memory:")
        try:
            with self.assertRaises(ValueError):
                db.run(
                    dict(
                        request_id=uid(),
                        op="configure",
                        pool="G2.paid",
                        sample_kind="main",
                        fulfillment_ref="a",
                    )
                )
            db.run(dict(request_id=uid(), op="configure", pool="G1", sample_kind="qa"))
            with self.assertRaises(ValueError):
                db.run(
                    dict(
                        request_id=uid(), op="configure", pool="G3", sample_kind="main"
                    )
                )
        finally:
            db.db.close()

    def test_calibrated_two_routes_and_hidden_candidate(self):
        fresh = Scenario(Path(self.temp.name) / "two")
        self.addCleanup(fresh.s.db.close)
        fresh.call("G1", "configure", sample_kind="calibration", k=2)
        for n in range(2):
            s, o = fresh.setup("G1", n)
            fresh.event("G1", o, "routes_shown", s["organizer_id"])
            options = fresh.s.rows("G1", "routes", o["assignment_id"])
            if o["arm"] == "A":
                with self.assertRaises(ValueError):
                    fresh.event(
                        "G1",
                        o,
                        "vote_saved",
                        s["members"][0],
                        route_id=options[1]["route_id"],
                    )
            else:
                self.assertEqual(len(o["routes"]), 2)
                with self.assertRaises(ValueError):
                    fresh.event(
                        "G1",
                        o,
                        "walk_started",
                        s["organizer_id"],
                        route_id=o["routes"][1],
                    )

    def test_repeat_and_renewal_sixty_day_window(self):
        pairs = [self.t.setup("G2.paid", n) for n in (1, 2)]
        for s, o in pairs:
            org = s["organizer_id"]
            self.t.event("G2.paid", o, "offer_shown", org)
            self.t.pay(o, org, "initial_charge", 29900)
        self.t.time += timedelta(days=30)
        for s, o in pairs:
            self.t.pay(
                o,
                s["organizer_id"],
                "renewal" if o["arm"] == "A" else "repeat_charge",
                29900,
            )
        self.t.time += timedelta(days=30)
        for s, o in pairs:
            self.t.pay(
                o,
                s["organizer_id"],
                "renewal" if o["arm"] == "A" else "repeat_charge",
                29900,
            )
        data = self.report("G2.paid", 3)
        self.assertEqual([u["net_60d_kopecks"] for u in data["units"]], [59800, 59800])

    def test_withdrawal_and_new_vs_existing(self):
        s, o = self.t.setup("G3", 1)
        p = s["members"][1]
        fields = dict(invite_id=o["invitations"][p], recipient_key=p)
        with self.assertRaises(ValueError):
            self.t.event("G3", o, "first_service_visit", p, **fields)
        self.t.event("G3", o, "answer_saved", p, answer_code="does_not_fit", **fields)
        self.t.call(
            "G3",
            "audit",
            issue_type="withdrawal",
            assignment_id=o["assignment_id"],
            resolution="QA",
        )
        with self.assertRaises(ValueError):
            self.t.event("G3", o, "answer_saved", p, answer_code="fits", **fields)
        u = self.report("G3")["units"][0]
        self.assertIsNone(u["n_activated"])
        self.assertEqual(u["n_existing_activated"], 1)

    def test_test_statistics_and_decisions(self):
        self.assertAlmostEqual(t975(1), 12.7062, places=3)
        self.assertAlmostEqual(t975(50), 2.00856, places=4)
        self.assertIsNone(welch([1, 1], [0, 0]))
        lo, hi = newcombe([0] * 100, [1] * 100)
        self.assertLess(lo, 1)
        self.assertAlmostEqual(hi, 1)
        for a, b, expected in [
            (100, 180, "success"),
            (150, 90, "below_threshold"),
            (150, 175, "inconclusive"),
        ]:
            units = [
                dict(arm=arm, started_24h=int(i < count), observed_24h=1, exposed=1)
                for arm, count in (("A", a), ("B", b))
                for i in range(388)
            ]
            self.assertEqual(
                summarize("G1", units, "", "main")[0][1]["decision"], expected
            )

    def test_demo_exports_match_official_templates(self):
        dest = Path(self.temp.name) / "demo"
        demo_run(dest)
        for pool in POOLS:
            with (
                zipfile.ZipFile(dest / (pool + ".zip")) as out,
                zipfile.ZipFile(
                    CONTRACTS / (pool.split(".")[0] + "_exports.zip")
                ) as template,
            ):
                for name in template.namelist():
                    if name.endswith(".csv"):
                        read = lambda z: next(
                            csv.reader(io.StringIO(z.read(name).decode("utf-8-sig")))
                        )
                        self.assertEqual(read(template), read(out))
                unit = list(
                    csv.DictReader(
                        io.StringIO(out.read("units.csv").decode("utf-8-sig"))
                    )
                )
                self.assertEqual(len(unit), 20)
                self.assertEqual(sum(u["arm"] == "A" for u in unit), 10)
                self.assertEqual({u["arm"] for u in unit}, {"A", "B"})
                self.assertIn(b"qa", out.read("snapshot.csv"))


if __name__ == "__main__":
    unittest.main()
