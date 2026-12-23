"""Журнал серверных прогулок, доступный через закрытое представление PostgreSQL."""

import json
import os
import subprocess

PAGE_SIZE = 25
STATUSES = ("all", "in_progress", "completed", "not_completed")
COHORTS = ("participants", "internal", "all")
STATUS_FILTERS = {
    "all": "TRUE",
    "in_progress": "status = 'in_progress'",
    "completed": "status = 'completed'",
    "not_completed": "status = 'not_completed'",
}
COHORT_FILTERS = {"participants": "NOT internal", "internal": "internal", "all": "TRUE"}


class WalkSourceError(RuntimeError):
    """The walk database could not be queried. The observed sample is unknown."""


def _command():
    mode = os.environ.get("WALKIE_ADMIN_DB_MODE", "ssh")
    if mode == "direct":
        # libpq takes the database address and read-only login from the process environment.
        return ["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1"]
    if mode == "ssh":
        if not os.environ.get("WALKIE_SSH_HOST") or not os.environ.get("WALKIE_SSH_KEY"):
            raise WalkSourceError("Задайте WALKIE_SSH_HOST и WALKIE_SSH_KEY для подключения к журналу.")
        # No request or filter value is passed to the remote shell.
        return [
            "ssh", "-T", "-i", os.environ["WALKIE_SSH_KEY"],
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5",
            os.environ["WALKIE_SSH_HOST"],
            "cd ~/walkie-backend && sudo -n docker compose -f compose.pilot.yaml "
            "exec -T db psql -X -qAt -v ON_ERROR_STOP=1 -U walkie -d walkie",
        ]
    raise WalkSourceError("Неизвестный режим подключения к базе прогулок.")


def load_walks(page=1, *, status="all", cohort="participants"):
    """Read one page. Status counts cover all walks in the selected cohort."""
    if type(page) is not int or page < 1 or (page - 1) * PAGE_SIZE > 2**63 - 1:
        raise ValueError("Недопустимый номер страницы.")
    if status not in STATUS_FILTERS or cohort not in COHORT_FILTERS:
        raise ValueError("Неизвестный фильтр прогулок.")
    query = f"""
        BEGIN READ ONLY;
        SET LOCAL statement_timeout = '8s';
        SET LOCAL timezone = 'UTC';
        WITH counts AS (
            SELECT count(*) AS all_count,
                count(*) FILTER (WHERE status = 'in_progress') AS in_progress,
                count(*) FILTER (WHERE status = 'completed') AS completed,
                count(*) FILTER (WHERE status = 'not_completed') AS not_completed,
                count(*) FILTER (WHERE {STATUS_FILTERS[status]}) AS total
            FROM walkie_admin.walk_records
            WHERE {COHORT_FILTERS[cohort]}
        ),
        page_rows AS (
            SELECT walk_ref, started_at, ended_at, status, kind, internal,
                   planned_stops, visited_stops, skipped_stops,
                   duration_s, distance_m, rating, finish_method
            FROM walkie_admin.walk_records
            WHERE {COHORT_FILTERS[cohort]} AND {STATUS_FILTERS[status]}
            ORDER BY started_at DESC, walk_ref DESC
            LIMIT {PAGE_SIZE} OFFSET {(page - 1) * PAGE_SIZE}
        )
        SELECT json_build_object(
            'counts', json_build_object('all', all_count, 'in_progress', in_progress,
                                        'completed', completed, 'not_completed', not_completed),
            'total', total,
            'rows', COALESCE((SELECT json_agg(page_rows ORDER BY started_at DESC, walk_ref DESC)
                              FROM page_rows), '[]'::json)
        ) FROM counts;
        COMMIT;
    """
    try:
        result = subprocess.run(
            _command(), input=query, capture_output=True, check=True, text=True, timeout=16,
        )
        payload = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # Keep server addresses, database credentials and command output out of web responses.
        raise WalkSourceError("Журнал прогулок недоступен. Проверьте подключение к базе панели.") from exc
    payload["page"] = page
    payload["page_size"] = PAGE_SIZE
    return payload
