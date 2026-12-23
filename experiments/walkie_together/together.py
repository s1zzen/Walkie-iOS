"""Transactional experimental service for a trusted application backend."""

import hashlib
import json
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
POOLS = {"G1": 388, "G2.intent": 377, "G2.paid": 435, "G3": 177}
CHANNELS = {"campus", "work", "city", "referral"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.tzinfo is not None, "UTC offset required")
    return dt.astimezone(UTC)


def stamp(dt):
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def uid():
    return uuid.uuid4().hex


def key(value):
    require(
        isinstance(value, str)
        and 0 < len(value) <= 150
        and all(c.isascii() and (c.isalnum() or c in "_-.") for c in value),
        "expected opaque identifier",
    )
    return value


class Together:
    def __init__(self, path, clock=None):
        self.clock = clock or (lambda: datetime.now(UTC))
        self.db = sqlite3.connect(path, isolation_level=None, timeout=20)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS records(
            seq INTEGER PRIMARY KEY, pool TEXT NOT NULL, kind TEXT NOT NULL,
            id TEXT NOT NULL, aid TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL,
            UNIQUE(pool,kind,id));
        CREATE INDEX IF NOT EXISTS by_assignment ON records(pool,kind,aid);
        CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, digest TEXT, response TEXT);
        CREATE TABLE IF NOT EXISTS participants(id TEXT PRIMARY KEY, aid TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(id TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)

    def put(self, pool, kind, ident, row, aid=""):
        self.db.execute(
            "INSERT INTO records(pool,kind,id,aid,at,data) VALUES(?,?,?,?,?,?)",
            (pool, kind, ident, aid, self.now, json.dumps(row, ensure_ascii=False)),
        )
        return row

    def rows(self, pool, kind, aid=None, cutoff=None):
        query = "SELECT data FROM records WHERE pool=? AND kind=?"
        args = [pool, kind]
        if aid is not None:
            query += " AND aid=?"
            args.append(aid)
        if cutoff:
            query += " AND at<=?"
            args.append(cutoff)
        return [
            json.loads(r[0]) for r in self.db.execute(query + " ORDER BY seq", args)
        ]

    def get(self, pool, kind, ident):
        r = self.db.execute(
            "SELECT data FROM records WHERE pool=? AND kind=? AND id=?",
            (pool, kind, ident),
        ).fetchone()
        return json.loads(r[0]) if r else None

    def run(self, cmd):
        rid, pool, op = key(cmd["request_id"]), cmd["pool"], cmd["op"]
        require(pool in POOLS, "unknown experiment")
        handlers = {
            "configure": self.configure,
            "screen": self.screen,
            "free": self.free,
            "preview": self.preview,
            "assign": self.assign,
            "event": self.event,
            "payment": self.payment,
            "audit": self.audit,
        }
        require(op in handlers, "unknown operation")
        digest = hashlib.sha256(json.dumps(cmd, sort_keys=True).encode()).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.now = stamp(self.clock())
            cached = self.db.execute(
                "SELECT digest,response FROM requests WHERE id=?", (rid,)
            ).fetchone()
            if cached:
                require(cached[0] == digest, "request_id reused with different payload")
                result = json.loads(cached[1])
            else:
                cfg = self.get(pool, "config", "v1")
                require(cfg or op == "configure", "configure experiment first")
                result = handlers[op](pool, cmd, cfg)
                self.db.execute(
                    "INSERT INTO requests VALUES(?,?,?)",
                    (rid, digest, json.dumps(result)),
                )
            self.db.execute("COMMIT")
            return result
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def configure(self, pool, c, cfg):
        require(not cfg, "configuration already frozen")
        kind = c["sample_kind"]
        require(kind in {"qa", "calibration", "main"}, "unknown sample")
        old = self.db.execute("SELECT value FROM settings WHERE id='sample'").fetchone()
        require(
            not old or old[0] == kind, "use separate databases for separate samples"
        )
        self.db.execute("INSERT OR IGNORE INTO settings VALUES('sample',?)", (kind,))
        k = c.get("k", 3)
        require(k in (2, 3), "G1 calibration must choose 2 or 3")
        if pool == "G1" and kind == "main":
            key(c["calibration_ref"])
        if pool == "G2.paid" and kind == "main":
            from reporting import snapshot

            prior = snapshot(self, "G2.intent", self.now)
            require(
                any(r.get("decision") == "success" for r in prior["results"]),
                "intent gate closed",
            )
            key(c["fulfillment_ref"])
        row = dict(
            sample_kind=kind,
            k=k,
            protocol_version="1",
            configured_at=self.now,
            evidence=c.get("calibration_ref") or c.get("fulfillment_ref", ""),
        )
        row["block_heads"] = "".join(secrets.choice("AB") for _ in range(POOLS[pool]))
        self.put(pool, "config", "v1", row)
        row = {k: v for k, v in row.items() if k != "block_heads"}
        self.log(pool, "freeze", json.dumps(row, ensure_ascii=False))
        return row

    def log(self, pool, issue, resolution, aid="", start="", end=""):
        ident = uid()
        return self.put(
            pool,
            "audit",
            ident,
            dict(
                record_id=ident,
                assignment_id=aid,
                logged_at=self.now,
                issue_type=issue,
                affected_from=start,
                affected_to=end,
                resolution=resolution,
            ),
            aid,
        )

    def audit(self, pool, c, cfg):
        issue = c["issue_type"]
        require(
            issue
            in {
                "outage",
                "withdrawal",
                "pause",
                "restart",
                "closure",
                "correction",
                "ledger_reconciled",
            },
            "unknown audit type",
        )
        aid = c.get("assignment_id", "")
        if aid:
            require(self.get(pool, "assignments", aid), "unknown assignment")
        start = stamp(parse(c["affected_from"])) if c.get("affected_from") else self.now
        end = stamp(parse(c["affected_to"])) if c.get("affected_to") else ""
        require(not end or start < end, "invalid audit interval")
        if issue == "ledger_reconciled":
            require(
                pool == "G2.paid"
                and not aid
                and end
                and end <= self.now
                and c.get("affected_from")
                and c.get("resolution"),
                "supply reconciled provider period and reference",
            )
        if issue == "outage":
            require(end, "supply known outage interval, pause ongoing incidents")
        if issue == "withdrawal":
            require(aid, "withdrawal needs assignment")
        return self.log(pool, issue, c["resolution"], aid, start, end)

    def screen(self, pool, c, cfg):
        unit = key(c["unit_id"])
        organizer = key(c["organizer_id"])
        people = [key(p) for p in c.get("members", [])]
        require(c["channel"] in CHANNELS, "unknown recruitment channel")
        checks = [
            (c["city"] == "Москва" and 18 <= c["age"] <= 35, "segment"),
            (
                bool(c.get("consent_version")) and c.get("all_consented") is True,
                "consent",
            ),
            (c.get("members_adult") is True, "age"),
            (c.get("external_overlap") is False, "overlap"),
            (len(set(people + [organizer])) == len(people) + 1, "duplicate_member"),
        ]
        if pool == "G1":
            when = parse(c["scheduled_at"])
            checks.extend(
                [
                    (len(people) >= 1, "no_group"),
                    (
                        parse(self.now) <= when < parse(self.now) + timedelta(days=1),
                        "schedule",
                    ),
                ]
            )
        if pool == "G3":
            checks.append((len(people) == 2, "need_two_recipients"))
        if pool.startswith("G2"):
            checks.append(
                (
                    unit == organizer and c.get("prior_purchase") is False,
                    "returning_buyer",
                )
            )
        reason = next((msg for ok, msg in checks if not ok), "eligible")
        sid = uid()
        row = dict(
            screen_id=sid,
            unit_id=unit,
            screened_at=self.now,
            channel=c["channel"],
            eligibility="eligible" if reason == "eligible" else "excluded",
            reason=reason,
            sample_kind=cfg["sample_kind"],
            assignment_id="",
            organizer_id=organizer,
            members=people,
            consent_version=c.get("consent_version"),
            scheduled_at=c.get("scheduled_at"),
        )
        return self.put(pool, "screening", sid, row)

    def free(self, pool, c, cfg):
        require(pool.startswith("G2"), "G2 only")
        org = key(c["organizer_id"])
        require(c["channel"] in CHANNELS, "unknown channel")
        return self.put(
            pool,
            "free",
            org,
            dict(
                organizer_id=org,
                free_plan_id=key(c["plan_id"]),
                free_activated_at=self.now,
                channel=c["channel"],
            ),
        )

    def preview(self, pool, c, cfg):
        org = key(c["organizer_id"])
        f = self.get(pool, "free", org)
        require(
            f
            and f["free_plan_id"] != c["plan_id"]
            and f["free_activated_at"] <= self.now,
            "different plan after actual free use required",
        )
        return self.put(
            pool,
            "preview",
            org,
            dict(second_plan_id=key(c["plan_id"]), second_preview_at=self.now),
        )

    def assign(self, pool, c, cfg):
        s = self.get(pool, "screening", c["screen_id"])
        require(s and s["eligibility"] == "eligible", "eligible screening required")
        plan = key(c["plan_id"])
        existing = self.db.execute(
            "SELECT data FROM records WHERE pool=? AND kind='assignments' AND json_extract(data,'$.unit_id')=?",
            (pool, s["unit_id"]),
        ).fetchone()
        if existing:
            a = json.loads(existing[0])
            require(
                a["plan_id"] == plan and a["screen_id"] == s["screen_id"],
                "unit already assigned",
            )
            return self.offer(pool, a)
        history = self.rows(pool, "assignments")
        require(len(history) < 2 * POOLS[pool], "target reached")
        if history:
            require(
                parse(self.now) < parse(history[0]["assigned_at"]) + timedelta(days=42),
                "recruitment expired",
            )
        state = [
            x["issue_type"]
            for x in self.rows(pool, "audit")
            if x["issue_type"] in {"pause", "restart", "closure"}
        ]
        require(
            "closure" not in state and (not state or state[-1] != "pause"),
            "recruitment closed or paused",
        )
        aid = uid()
        # The second member of each concealed pair takes the opposite arm.
        head = cfg["block_heads"][len(history) // 2]
        arm = {"A": "B", "B": "A"}[head] if len(history) % 2 else head
        a = dict(
            assignment_id=aid,
            unit_id=s["unit_id"],
            organizer_id=s["organizer_id"],
            plan_id=plan,
            arm=arm,
            assigned_at=self.now,
            block_id=str(len(history) // 2 + 1),
            channel=s["channel"],
            consent_version=s["consent_version"],
            protocol_version="1",
            screen_id=s["screen_id"],
        )
        for person in [s["organizer_id"], *s["members"]]:
            require(
                not self.db.execute(
                    "SELECT 1 FROM participants WHERE id=?", (person,)
                ).fetchone(),
                "participant already enrolled",
            )
            self.db.execute("INSERT INTO participants VALUES(?,?)", (person, aid))
        require(
            not self.db.execute(
                "SELECT 1 FROM records WHERE kind='assignments' AND json_extract(data,'$.plan_id')=?",
                (plan,),
            ).fetchone(),
            "plan already enrolled",
        )
        if pool == "G1":
            require(
                parse(self.now)
                <= parse(s["scheduled_at"])
                < parse(self.now) + timedelta(days=1),
                "schedule expired",
            )
            routes = c["routes"]
            k = cfg["k"]
            require(
                len(routes) == k and len({key(r["route_id"]) for r in routes}) == k,
                "ranked K routes required",
            )
            a.update(
                k_shown=1 if arm == "A" else k,
                points_per_route=5,
                candidate_set_id=key(c["candidate_set_id"]),
            )
            for rank, r in enumerate(routes, 1):
                require(
                    r["points_count"] == 5
                    and r["feasible"] is True
                    and r["walk_minutes"] > 0,
                    "invalid route",
                )
                self.put(
                    pool,
                    "routes",
                    aid + ":" + str(rank),
                    dict(
                        assignment_id=aid,
                        rank=rank,
                        route_id=r["route_id"],
                        points_count=5,
                        feasible=1,
                        walk_minutes=r["walk_minutes"],
                    ),
                    aid,
                )
        elif pool == "G3":
            require(s["screened_at"] < self.now, "lock roster before assignment")
            a["roster_id"] = s["screen_id"]
            for person in s["members"]:
                status = c["prior_status"].get(person)
                require(
                    status in {"new", "existing", "unknown"},
                    "history classification required",
                )
                token = secrets.token_urlsafe(24)
                self.put(
                    pool,
                    "roster",
                    token,
                    dict(
                        roster_id=a["roster_id"],
                        plan_id=plan,
                        invite_id=token,
                        recipient_key=person,
                        locked_at=s["screened_at"],
                        prior_status=status,
                        canonical_user_id="",
                    ),
                    aid,
                )
        else:
            org = s["organizer_id"]
            f = self.get(pool, "free", org)
            v = self.get(pool, "preview", org)
            require(f and v and v["second_plan_id"] == plan, "preview next plan first")
            a.update(
                phase=pool.split(".")[1],
                free_plan_id=f["free_plan_id"],
                free_activated_at=f["free_activated_at"],
                second_preview_at=v["second_preview_at"],
                price_kopecks=29900,
                currency="RUB",
            )
        self.put(pool, "assignments", aid, a, aid)
        return self.offer(pool, a)

    def offer(self, pool, a):
        aid = a["assignment_id"]
        result = dict(assignment_id=aid, arm=a["arm"], plan_id=a["plan_id"])
        if pool == "G1":
            result["routes"] = [
                r["route_id"] for r in self.rows(pool, "routes", aid)[: a["k_shown"]]
            ]
        elif pool == "G3":
            result["interactive"] = a["arm"] == "B"
            result["invitations"] = {
                r["recipient_key"]: r["invite_id"]
                for r in self.rows(pool, "roster", aid)
            }
        else:
            result.update(
                offer_id="subscription_30d" if a["arm"] == "A" else "one_walk",
                price_kopecks=29900,
                phase=a["phase"],
            )
        return result

    def route_state(self, assignment_id):
        assignment = self.get("G1", "assignments", key(assignment_id))
        require(assignment, "unknown G1 assignment")
        routes = self.offer("G1", assignment)["routes"]
        selected = routes[0]
        votes = {}
        events = sorted(
            self.rows("G1", "events", assignment_id),
            key=lambda e: (e["occurred_at"], e["received_at"]),
        )
        for event in events:
            if event["event_name"] == "vote_saved":
                votes[event["actor_id"]] = event["route_id"]
            elif event["event_name"] == "route_selected":
                selected = event["route_id"]
        return dict(
            selected=selected, votes={r: list(votes.values()).count(r) for r in routes}
        )

    def event(self, pool, c, cfg):
        aid = c["assignment_id"]
        a = self.get(pool, "assignments", aid)
        require(a and c["plan_id"] == a["plan_id"], "assignment/plan mismatch")
        if any(x["issue_type"] == "withdrawal" for x in self.rows(pool, "audit", aid)):
            raise ValueError("participant withdrawn")
        name = c["event_name"]
        actor = key(c["actor_id"])
        # Trusted adapter supplies backend event time, never an unverified device timestamp.
        when = stamp(parse(c["occurred_at"])) if "occurred_at" in c else self.now
        require(
            a["assigned_at"] <= when <= self.now, "event outside assignment lifetime"
        )
        row = dict(
            event_id=key(c["event_id"]),
            assignment_id=aid,
            plan_id=a["plan_id"],
            actor_id=actor,
            event_name=name,
            occurred_at=when,
            received_at=self.now,
        )
        if pool == "G1":
            require(
                name
                in {
                    "routes_shown",
                    "vote_saved",
                    "route_selected",
                    "walk_started",
                    "render_error",
                },
                "unknown G1 event",
            )
            offer = self.offer(pool, a)
            s = self.get(pool, "screening", a["screen_id"])
            require(
                actor == a["organizer_id"]
                or (name == "vote_saved" and actor in s["members"]),
                "wrong actor",
            )
            row["candidate_set_id"] = a["candidate_set_id"]
            if name in {"walk_started", "route_selected", "vote_saved"}:
                require(
                    c.get("route_id") in offer["routes"], "route outside assigned set"
                )
                require(
                    any(
                        e["event_name"] == "routes_shown" and e["occurred_at"] <= when
                        for e in self.rows(pool, "events", aid)
                    ),
                    "show routes first",
                )
                row["route_id"] = c["route_id"]
                if name == "walk_started":
                    choices = sorted(
                        (
                            e
                            for e in self.rows(pool, "events", aid)
                            if e["event_name"] == "route_selected"
                            and e["occurred_at"] <= when
                        ),
                        key=lambda e: (e["occurred_at"], e["received_at"]),
                    )
                    selected = (
                        choices[-1]["route_id"] if choices else offer["routes"][0]
                    )
                    require(
                        row["route_id"] == selected, "start selected or default route"
                    )
        elif pool == "G3":
            r = self.get(pool, "roster", c["invite_id"])
            require(
                r
                and r["plan_id"] == a["plan_id"]
                and r["recipient_key"] == c["recipient_key"],
                "foreign invitation",
            )
            require(
                name
                in {
                    "invite_sent",
                    "invite_delivered",
                    "invite_error",
                    "invite_opened",
                    "answer_saved",
                    "first_service_visit",
                },
                "unknown G3 event",
            )
            sender = name in {"invite_sent", "invite_delivered", "invite_error"}
            require(
                actor == (a["organizer_id"] if sender else r["recipient_key"]),
                "wrong actor",
            )
            row.update(invite_id=r["invite_id"], recipient_key=r["recipient_key"])
            if name == "answer_saved":
                require(c["answer_code"] in {"fits", "does_not_fit"}, "unknown answer")
                row["answer_code"] = c["answer_code"]
            if name == "first_service_visit":
                require(r["prior_status"] == "new", "prior history is not new")
        else:
            valid = (
                {"offer_shown", "buy_clicked", "test_notice_shown"}
                if a["phase"] == "intent"
                else {
                    "offer_shown",
                    "buy_clicked",
                    "checkout_started",
                    "subscription_cancelled",
                }
            )
            require(
                name in valid and actor == a["organizer_id"],
                "wrong event/actor for phase",
            )
            offer = self.offer(pool, a)["offer_id"]
            require(c["offer_id"] == offer, "wrong offer")
            if name == "test_notice_shown":
                require(
                    any(
                        e["event_name"] == "buy_clicked" and e["occurred_at"] <= when
                        for e in self.rows(pool, "events", aid)
                    ),
                    "fake-door click required",
                )
            if name == "subscription_cancelled":
                require(a["arm"] == "A", "not a subscription")
            if name != "offer_shown":
                require(
                    any(
                        e["event_name"] == "offer_shown" and e["occurred_at"] <= when
                        for e in self.rows(pool, "events", aid)
                    ),
                    "show offer first",
                )
            row.update(phase=a["phase"], offer_id=offer)
        old = self.get(pool, "events", row["event_id"])
        if old:
            fields = set(row) - {"received_at"}
            if "occurred_at" not in c:
                fields.discard("occurred_at")
            require(all(old.get(k) == row[k] for k in fields), "event_id conflict")
            return old
        return self.put(pool, "events", row["event_id"], row, aid)

    def payment(self, pool, c, cfg):
        require(pool == "G2.paid", "no charges in intent")
        a = self.get(pool, "assignments", c["assignment_id"])
        require(a and a["organizer_id"] == c["organizer_id"], "wrong payer")
        aid = a["assignment_id"]
        require(
            any(
                e["event_name"] == "offer_shown"
                and parse(e["occurred_at"]) <= parse(c["occurred_at"])
                for e in self.rows(pool, "events", aid)
            ),
            "show price before payment",
        )
        ident = key(c["operation_id"])
        kind = c["operation_kind"]
        status = c["status"]
        amount = c["amount_kopecks"]
        when = stamp(parse(c["occurred_at"]))
        require(
            a["assigned_at"] <= when <= self.now and c["currency"] == "RUB",
            "invalid time/currency",
        )
        require(
            type(amount) is int
            and amount > 0
            and status in {"succeeded", "pending", "failed"},
            "invalid operation",
        )
        old = self.rows(pool, "ledger_versions", aid)
        latest = {x["operation_id"]: x for x in old}
        orig = c.get("original_charge_id", "")
        if kind == "refund":
            charge = latest.get(orig)
            require(
                charge
                and charge["status"] == "succeeded"
                and charge["operation_kind"] != "refund"
                and charge["occurred_at"] <= when,
                "missing confirmed charge",
            )
            refunded = sum(
                x["amount_kopecks"]
                for x in latest.values()
                if x["operation_id"] != ident
                and x["original_charge_id"] == orig
                and x["status"] == "succeeded"
            )
            require(
                refunded + amount <= charge["amount_kopecks"], "refund exceeds charge"
            )
        else:
            require(
                kind
                in {"initial_charge", "renewal" if a["arm"] == "A" else "repeat_charge"}
                and amount == 29900
                and not orig,
                "wrong charge",
            )
            previous = [
                x
                for x in latest.values()
                if x["operation_kind"] == "initial_charge"
                and x["status"] == "succeeded"
                and x["operation_id"] != ident
            ]
            require(
                (
                    not previous
                    if kind == "initial_charge"
                    else any(x["occurred_at"] <= when for x in previous)
                ),
                "invalid initial/repeat sequence",
            )
        row = dict(
            operation_id=ident,
            assignment_id=aid,
            organizer_id=a["organizer_id"],
            operation_kind=kind,
            original_charge_id=orig,
            occurred_at=when,
            received_at=self.now,
            status=status,
            amount_kopecks=amount,
            currency="RUB",
        )
        if existing := self.get(pool, "operation_owner", ident):
            require(existing["aid"] == aid, "operation belongs to another payer")
            before = latest[ident]
            require(
                all(
                    before[k] == v
                    for k, v in row.items()
                    if k not in {"received_at", "status", "occurred_at"}
                ),
                "conflicting operation",
            )
            if before["status"] == status:
                return before
            require(before["status"] == "pending", "terminal status is immutable")
        else:
            self.put(pool, "operation_owner", ident, {"aid": aid}, aid)
        self.put(pool, "ledger_versions", uid(), row, aid)
        if status != "pending":
            event = (
                "payment_failed"
                if status == "failed"
                else ("refund_confirmed" if kind == "refund" else "charge_confirmed")
            )
            eid = "provider:" + ident
            self.put(
                pool,
                "events",
                eid,
                dict(
                    event_id=eid,
                    assignment_id=aid,
                    phase="paid",
                    event_name=event,
                    occurred_at=when,
                    received_at=self.now,
                    actor_id=a["organizer_id"],
                    plan_id=a["plan_id"],
                    offer_id=self.offer(pool, a)["offer_id"],
                    operation_id=ident,
                ),
                aid,
            )
        return row
