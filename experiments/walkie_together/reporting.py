"""Rebuild the registered CSV projections from a consistent journal snapshot."""

import csv
import io
import math
import os
import random
import statistics
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path
from statistics import NormalDist

from together import POOLS, parse, require, stamp

CONTRACTS = Path(__file__).parent / "contracts"


def wilson(p, n):
    z = NormalDist().inv_cdf(0.975)
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return center - margin, center + margin


def newcombe(a, b):
    p, q = statistics.mean(a), statistics.mean(b)
    la, ua = wilson(p, len(a))
    lb, ub = wilson(q, len(b))
    return q - p - math.hypot(q - lb, ua - p), q - p + math.hypot(ub - q, p - la)


def t975(df):
    # Integrate Student's density after x=sqrt(df)*tan(theta) to avoid an infinite tail.
    scale = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(
        math.pi
    )
    lo, hi = 0.0, math.pi / 2
    for _ in range(44):
        theta = (lo + hi) / 2
        step = theta / 256
        area = 1 + math.cos(theta) ** (df - 1)
        for k in range(1, 256):
            area += (4 if k % 2 else 2) * math.cos(k * step) ** (df - 1)
        if area * step / 3 * scale < 0.475:
            lo = theta
        else:
            hi = theta
    return math.sqrt(df) * math.tan((lo + hi) / 2)


def welch(a, b):
    if min(len(a), len(b)) < 2:
        return None
    va, vb = statistics.variance(a) / len(a), statistics.variance(b) / len(b)
    if va + vb == 0:
        return None
    df = (va + vb) ** 2 / (va**2 / (len(a) - 1) + vb**2 / (len(b) - 1))
    margin = t975(df) * math.sqrt(va + vb)
    delta = statistics.mean(b) - statistics.mean(a)
    return delta - margin, delta + margin


def unit(pool, a, events, roster, ledger, audit, cutoff):
    start = parse(a["assigned_at"])

    def window(hours):
        return stamp(start + timedelta(hours=hours))

    def complete(hours):
        end = window(hours)
        bad = any(
            r["issue_type"] in {"withdrawal", "outage"}
            and (not r["assignment_id"] or r["assignment_id"] == a["assignment_id"])
            and r["affected_from"] < end
            and (not r["affected_to"] or r["affected_to"] > a["assigned_at"])
            for r in audit
        )
        return int(not bad and cutoff >= window(hours + 48))

    hours = 48 if pool == "G3" else 24
    seen = sorted(
        (e for e in events if a["assigned_at"] <= e["occurred_at"] < window(hours)),
        key=lambda e: (e["occurred_at"], e["received_at"]),
    )

    def named(name):
        return [e for e in seen if e["event_name"] == name]

    def flag(name):
        return 1 if named(name) else (0 if complete(hours) else None)

    u = dict(assignment_id=a["assignment_id"], arm=a["arm"])
    if pool == "G1":
        starts = named("walk_started")
        selected = named("route_selected")
        u.update(
            assigned_at=a["assigned_at"],
            observed_24h=complete(24),
            exposed=flag("routes_shown"),
            started_24h=flag("walk_started"),
            first_start_at=starts[0]["occurred_at"] if starts else "",
            n_voters=len({e["actor_id"] for e in named("vote_saved")}),
            route_selected=selected[-1]["route_id"]
            if selected
            else (starts[0]["route_id"] if starts else ""),
        )
    elif pool == "G3":

        def recipients(name):
            return {e["recipient_key"] for e in named(name)}

        answered = recipients("answer_saved")
        known = complete(48) or len(answered) == 2
        u.update(
            observed_48h=complete(48),
            n_roster=len(roster),
            n_delivered=len(recipients("invite_delivered")),
            n_opened=len(recipients("invite_opened")),
            n_activated=len(answered) if known else None,
            n_new_acquired=len(recipients("first_service_visit")),
        )
        for tag in ("new", "existing", "unknown"):
            u["n_" + tag + "_activated"] = sum(
                r["recipient_key"] in answered and r["prior_status"] == tag
                for r in roster
            )
    else:
        u.update(
            phase=a["phase"], observed_24h=complete(24), exposed=flag("offer_shown")
        )
        if pool == "G2.intent":
            u["intent_24h"] = flag("buy_clicked")
        else:
            success = [r for r in ledger if r["status"] == "succeeded"]
            paid = any(
                r["operation_kind"] == "initial_charge"
                and r["occurred_at"] < window(24)
                for r in success
            )
            pending = [r for r in ledger if r["status"] == "pending"]

            def reconciled(hours):
                return any(
                    r["issue_type"] == "ledger_reconciled"
                    and r["affected_from"] <= a["assigned_at"]
                    and r["affected_to"] >= window(hours)
                    for r in audit
                )

            known24 = (
                complete(24)
                and reconciled(24)
                and not any(
                    r["operation_kind"] == "initial_charge"
                    and r["occurred_at"] < window(24)
                    for r in pending
                )
            )
            known60 = (
                complete(1440)
                and reconciled(1440)
                and not any(r["occurred_at"] < window(1440) for r in pending)
            )
            u.update(
                observed_24h=int(known24),
                paid_24h=1 if paid else (0 if known24 else None),
                observed_60d=int(known60),
            )
            if u["observed_60d"]:
                period = [r for r in success if r["occurred_at"] < window(1440)]
                charges = sum(
                    r["amount_kopecks"]
                    for r in period
                    if r["operation_kind"] != "refund"
                )
                refunds = sum(
                    r["amount_kopecks"]
                    for r in period
                    if r["operation_kind"] == "refund"
                )
                u.update(
                    charges_60d_kopecks=charges,
                    refunds_60d_kopecks=refunds,
                    net_60d_kopecks=charges - refunds,
                )
    return u


def summarize(pool, units, cutoff, kind):
    outcome, metric, threshold = {
        "G1": ("started_24h", "cr_start", 0.10),
        "G3": ("n_activated", "mean_activated", 0.20),
        "G2.intent": ("intent_24h", "cr_intent", 0.08),
        "G2.paid": ("paid_24h", "cr_pay", 0.05),
    }[pool]
    results = []
    samples = []
    revenues = []
    for arm in "AB":
        group = [u for u in units if u["arm"] == arm]
        vals = [u[outcome] for u in group if u.get(outcome) is not None]
        samples.append(vals)
        n = len(group)
        row = dict(
            arm=arm,
            n_assigned=n,
            n_known=len(vals),
            n_missing=n - len(vals),
            cutoff_at=cutoff,
        )
        if vals and len(vals) == n:
            row[metric] = statistics.mean(vals)
        if pool == "G3":
            for k in [
                "n_roster",
                "n_new_acquired",
                "n_new_activated",
                "n_existing_activated",
                "n_unknown_activated",
            ]:
                row[k] = sum(u[k] for u in group)
            row["n_activated"] = sum(
                row[k]
                for k in [
                    "n_new_activated",
                    "n_existing_activated",
                    "n_unknown_activated",
                ]
            )
            if metric in row:
                row["cr_act"] = row[metric] / 2
        else:
            row["n_exposed"] = sum(u.get("exposed") == 1 for u in group)
            row[
                {"G1": "n_started", "G2.intent": "n_intent", "G2.paid": "n_paid"}[pool]
            ] = sum(vals)
        if pool.startswith("G2"):
            row["phase"] = pool.split(".")[1]
        if pool == "G2.paid":
            rev = [u["net_60d_kopecks"] / 100 for u in group if u.get("observed_60d")]
            revenues.append(rev)
            if n and len(rev) == n:
                row.update(
                    net_60d_kopecks=sum(u["net_60d_kopecks"] for u in group),
                    arpu_60d_rub=statistics.mean(rev),
                )
        results.append(row)
    ra, rb = results
    rb["decision"] = "inconclusive"
    if pool == "G2.paid" and all("arpu_60d_rub" in r for r in results):
        rb["delta_arpu_rub"] = rb["arpu_60d_rub"] - ra["arpu_60d_rub"]
    supplement = {}
    if pool == "G2.paid" and "delta_arpu_rub" in rb:
        rng = random.Random(20261201)
        a, b = revenues
        draws = sorted(
            sum(rng.choices(b, k=len(b))) / len(b)
            - sum(rng.choices(a, k=len(a))) / len(a)
            for _ in range(10000)
        )
        supplement["arpu_bootstrap"] = [
            dict(
                repetitions=10000,
                seed=20261201,
                ci_low_rub=draws[249],
                ci_high_rub=draws[9749],
            )
        ]
    if not all(metric in r for r in results):
        # Later successes can still be known when observation was incomplete.
        if all(r["n_assigned"] for r in results):
            limits = []
            for arm in "AB":
                rows = [u for u in units if u["arm"] == arm]
                lows = [
                    (
                        u[outcome]
                        if u.get(outcome) is not None
                        else sum(
                            u.get(k, 0)
                            for k in (
                                "n_new_activated",
                                "n_existing_activated",
                                "n_unknown_activated",
                            )
                        )
                    )
                    for u in rows
                ]
                highs = [
                    u[outcome]
                    if u.get(outcome) is not None
                    else (2 if pool == "G3" else 1)
                    for u in rows
                ]
                limits.append((statistics.mean(lows), statistics.mean(highs)))
            supplement["missing_bounds"] = [
                dict(
                    delta_min=limits[1][0] - limits[0][1],
                    delta_max=limits[1][1] - limits[0][0],
                )
            ]
        return results, supplement
    delta = rb[metric] - ra[metric]
    rb["delta_b_minus_a"] = delta
    ci = welch(*samples) if pool == "G3" else newcombe(*samples)
    if ci:
        rb.update(ci_low=ci[0], ci_high=ci[1])
    observation = {
        "G1": "observed_24h",
        "G3": "observed_48h",
        "G2.intent": "observed_24h",
        "G2.paid": "observed_60d",
    }[pool]
    if (
        not ci
        or kind != "main"
        or min(len(s) for s in samples) < POOLS[pool]
        or not all(u[observation] for u in units)
    ):
        return results, supplement
    if ci[1] < threshold:
        rb["decision"] = "below_threshold"
    elif delta + 1e-12 >= threshold and ci[0] > 0:
        rb["decision"] = (
            "below_threshold"
            if pool == "G2.paid" and rb["delta_arpu_rub"] < 0
            else "success"
        )
    return results, supplement


def snapshot(service, pool, cutoff):
    from collections import defaultdict

    cfg = service.get(pool, "config", "v1")
    require(
        cfg and cfg["configured_at"] <= cutoff, "no configured experiment at cutoff"
    )

    def rows(kind):
        return service.rows(pool, kind, cutoff=cutoff)

    assignments = rows("assignments")
    events = rows("events")
    by_screen = {a["screen_id"]: a["assignment_id"] for a in assignments}
    out = dict(
        assignments=assignments,
        events=events,
        audit=rows("audit"),
        screening=[
            dict(s, assignment_id=by_screen.get(s["screen_id"], ""))
            for s in rows("screening")
        ],
    )
    ledger = {r["operation_id"]: r for r in rows("ledger_versions")}
    by_aid = defaultdict(list)
    by_payment = defaultdict(list)
    by_roster = defaultdict(list)
    for e in events:
        by_aid[e["assignment_id"]].append(e)
    for r in ledger.values():
        by_payment[r["assignment_id"]].append(r)
    if pool == "G3":
        out["roster"] = rows("roster")
        for r in out["roster"]:
            by_roster[r["roster_id"]].append(r)
        for a in assignments:
            active = {
                e.get("recipient_key")
                for e in by_aid[a["assignment_id"]]
                if e["event_name"]
                in {"invite_opened", "answer_saved", "first_service_visit"}
            }
            for r in by_roster[a["roster_id"]]:
                if r["recipient_key"] in active:
                    r["canonical_user_id"] = r["recipient_key"]
    if pool == "G1":
        out["routes"] = rows("routes")
        options = {a["assignment_id"]: a["k_shown"] for a in assignments}
        shown = {
            e["assignment_id"] for e in events if e["event_name"] == "routes_shown"
        }
        for r in out["routes"]:
            aid = r["assignment_id"]
            r["shown"] = int(aid in shown and r["rank"] <= options[aid])
    if pool.startswith("G2"):
        previews = {r["second_plan_id"]: r for r in rows("preview")}
        # Preview rows are keyed by organizer, including previewed but unassigned plans.
        out["funnel"] = []
        orgs = {a["organizer_id"]: a for a in assignments}
        for f in rows("free"):
            org = f["organizer_id"]
            v = service.get(pool, "preview", org)
            if (
                v
                and v["second_plan_id"] in previews
                and v["second_preview_at"] <= cutoff
            ):
                f.update(v)
            f["assignment_id"] = orgs.get(org, {}).get("assignment_id", "")
            out["funnel"].append(f)
        out["ledger"] = list(ledger.values())
    out["units"] = [
        unit(
            pool,
            a,
            by_aid[a["assignment_id"]],
            by_roster[a.get("roster_id", "")],
            by_payment[a["assignment_id"]],
            out["audit"],
            cutoff,
        )
        for a in assignments
    ]
    out["results"], supplement = summarize(
        pool, out["units"], cutoff, cfg["sample_kind"]
    )
    out.update(supplement)
    return out


def export(service, pool, destination, cutoff=None):
    now = stamp(service.clock())
    cutoff = stamp(parse(cutoff)) if cutoff else now
    require(cutoff <= now, "cutoff is in the future")
    service.db.execute("BEGIN")
    try:
        data = snapshot(service, pool, cutoff)
        kind = service.get(pool, "config", "v1")["sample_kind"]
    finally:
        service.db.execute("ROLLBACK")
    template = CONTRACTS / (pool.split(".")[0] + "_exports.zip")
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    require(dest.resolve() != template.resolve(), "destination is a contract")
    database = service.db.execute("PRAGMA database_list").fetchone()[2]
    require(
        not database or dest.resolve() != Path(database).resolve(),
        "destination is the database",
    )
    tmp = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
    tmp.close()
    try:
        with (
            zipfile.ZipFile(template) as src,
            zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as out,
        ):

            def write(name, fields, rows):
                stream = io.StringIO(newline="")
                writer = csv.DictWriter(
                    stream, fieldnames=fields, extrasaction="ignore"
                )
                writer.writeheader()
                writer.writerows(rows)
                out.writestr(name, stream.getvalue().encode("utf-8-sig"))

            for name in src.namelist():
                table = name.removesuffix(".csv")
                if table in data:
                    fields = next(
                        csv.reader(io.StringIO(src.read(name).decode("utf-8-sig")))
                    )
                    write(name, fields, data[table])
                else:
                    out.writestr(name, src.read(name))
            for extra in ("arpu_bootstrap", "missing_bounds"):
                if extra in data:
                    write(extra + ".csv", list(data[extra][0]), data[extra])
            write(
                "snapshot.csv",
                ["pool", "sample_kind", "cutoff_at", "generated_at"],
                [dict(pool=pool, sample_kind=kind, cutoff_at=cutoff, generated_at=now)],
            )
        os.replace(tmp.name, dest)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return data["results"]
