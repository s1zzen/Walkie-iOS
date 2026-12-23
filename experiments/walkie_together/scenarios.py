"""Repeatable QA data; all participants and provider records are synthetic."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from together import Together, POOLS, stamp, uid
from reporting import export


class Scenario:
    def __init__(self, path):
        self.time = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
        self.s = Together(path, lambda: self.time)

    def call(self, pool, op, **args):
        return self.s.run(dict(request_id=uid(), pool=pool, op=op, **args))

    def screen(self, pool, n):
        person = pool.replace(".", "-") + "-" + str(n)
        org = "org-" + person
        data = dict(
            unit_id=org if pool.startswith("G2") else "group-" + person,
            organizer_id=org,
            members=[person + "-1", person + "-2"],
            channel="campus",
            city="Москва",
            age=24,
            all_consented=True,
            members_adult=True,
            external_overlap=False,
            prior_purchase=False,
            consent_version="QA1",
            scheduled_at=stamp(self.time + timedelta(hours=1)),
        )
        return self.call(pool, "screen", **data)

    def setup(self, pool, n):
        scr = self.screen(pool, n)
        plan = "plan-" + scr["organizer_id"]
        args = dict(screen_id=scr["screen_id"], plan_id=plan)
        if pool == "G1":
            size = self.s.get(pool, "config", "v1")["k"]
            args.update(
                candidate_set_id="set-" + plan,
                routes=[
                    dict(
                        route_id=plan + "-" + str(i),
                        points_count=5,
                        feasible=True,
                        walk_minutes=35 + i,
                    )
                    for i in range(size)
                ],
            )
        elif pool == "G3":
            args["prior_status"] = dict(zip(scr["members"], ["new", "existing"]))
        else:
            self.call(
                pool,
                "free",
                organizer_id=scr["organizer_id"],
                plan_id="free-" + plan,
                channel="campus",
            )
            self.call(pool, "preview", organizer_id=scr["organizer_id"], plan_id=plan)
        self.time += timedelta(seconds=1)
        return scr, self.call(pool, "assign", **args)

    def event(self, pool, offer, name, actor, **payload):
        if pool.startswith("G2"):
            payload.setdefault("offer_id", offer["offer_id"])
        return self.call(
            pool,
            "event",
            assignment_id=offer["assignment_id"],
            plan_id=offer["plan_id"],
            event_id=uid(),
            event_name=name,
            actor_id=actor,
            **payload,
        )

    def reconcile_demo(self):
        self.call(
            "G2.paid",
            "audit",
            issue_type="ledger_reconciled",
            affected_from="2025-12-31T00:00:00Z",
            affected_to=stamp(self.time),
            resolution="QA fixture ledger checked",
        )

    def pay(self, offer, org, kind, amount, **kwargs):
        op = kwargs.pop("operation_id", uid())
        return self.call(
            "G2.paid",
            "payment",
            assignment_id=offer["assignment_id"],
            organizer_id=org,
            operation_id=op,
            operation_kind=kind,
            amount_kopecks=amount,
            status=kwargs.pop("status", "succeeded"),
            currency="RUB",
            occurred_at=stamp(self.time),
            **kwargs,
        )


def demo_run(directory):
    require_empty = Path(directory)
    require_empty.mkdir(parents=True, exist_ok=True)
    if any(require_empty.iterdir()):
        raise ValueError("Укажите пустой каталог для QA-прогона")
    t = Scenario(directory / "qa.sqlite")
    try:
        for pool in POOLS:
            t.call(pool, "configure", sample_kind="qa", k=3)
            for i in range(20):
                scr, offer = t.setup(pool, i)
                org = scr["organizer_id"]
                if pool == "G1":
                    t.event(pool, offer, "routes_shown", org)
                    route = offer["routes"][-1]
                    t.event(
                        pool, offer, "vote_saved", scr["members"][0], route_id=route
                    )
                    t.event(pool, offer, "route_selected", org, route_id=route)
                    if offer["arm"] == "B":
                        t.event(pool, offer, "walk_started", org, route_id=route)
                elif pool == "G3":
                    for person, token in offer["invitations"].items():
                        fields = dict(invite_id=token, recipient_key=person)
                        t.event(pool, offer, "invite_sent", org, **fields)
                        if offer["arm"] == "B":
                            t.event(pool, offer, "invite_opened", person, **fields)
                            if person == scr["members"][0]:
                                t.event(
                                    pool, offer, "first_service_visit", person, **fields
                                )
                            t.event(
                                pool,
                                offer,
                                "answer_saved",
                                person,
                                answer_code="does_not_fit",
                                **fields,
                            )
                else:
                    t.event(pool, offer, "offer_shown", org)
                    if pool == "G2.intent" and offer["arm"] == "B":
                        t.event(pool, offer, "buy_clicked", org)
                        t.event(pool, offer, "test_notice_shown", org)
                    if pool == "G2.paid":
                        t.event(pool, offer, "checkout_started", org)
                        charge = t.pay(offer, org, "initial_charge", 29900)
                        if offer["arm"] == "A":
                            t.pay(
                                offer,
                                org,
                                "refund",
                                9900,
                                original_charge_id=charge["operation_id"],
                            )
        t.time += timedelta(days=63)
        t.reconcile_demo()
        for pool in POOLS:
            export(t.s, pool, directory / (pool + ".zip"))
        print("QA: 80 назначений, 4 выгрузки. Данные синтетические.")
    finally:
        t.s.db.close()
