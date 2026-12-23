-- Run in the Walkie database as the owner after creating the login walkie_admin_reader.
-- Re-running the file updates the view and preserves its restricted access.
BEGIN;
CREATE SCHEMA IF NOT EXISTS walkie_admin;
REVOKE ALL ON SCHEMA walkie_admin FROM PUBLIC;

CREATE OR REPLACE VIEW walkie_admin.walk_records AS
SELECT
    left(md5('walk:' || w.id::text), 16) AS walk_ref,
    w.started_at,
    w.ended_at,
    w.status,
    w.kind,
    u.is_internal AS internal,
    jsonb_array_length(v.body -> 'stops') AS planned_stops,
    progress.visited_stops,
    progress.skipped_stops,
    (w.stats ->> 'duration_s')::integer AS duration_s,
    (w.stats ->> 'distance_m')::integer AS distance_m,
    w.rating,
    w.finish_method
FROM public.walks AS w
JOIN public.users AS u ON u.id = w.user_id AND u.deleted_at IS NULL
LEFT JOIN public.route_versions AS v ON v.id = w.version_id
LEFT JOIN LATERAL (
    -- A visit prevails over a skip for the same stop. After a reroute the new
    -- version carries visits from previous versions in visited_stop_orders.
    SELECT
        count(*) FILTER (WHERE stops.visited)::integer AS visited_stops,
        count(*) FILTER (WHERE NOT stops.visited)::integer AS skipped_stops
    FROM (
        SELECT marks.stop_order, bool_or(marks.visited) AS visited
        FROM (
            SELECT c.stop_order, c.kind = 'visited' AS visited
            FROM public.walk_checkpoints AS c
            WHERE c.walk_id = w.id AND c.version_id = w.version_id
            UNION ALL
            SELECT previous.stop_order::integer, true
            FROM jsonb_array_elements_text(
                coalesce(nullif(v.body -> 'visited_stop_orders', 'null'::jsonb), '[]'::jsonb)
            ) AS previous(stop_order)
        ) AS marks
        GROUP BY marks.stop_order
    ) AS stops
) AS progress ON true;

REVOKE ALL ON walkie_admin.walk_records FROM PUBLIC;
GRANT USAGE ON SCHEMA walkie_admin TO walkie_admin_reader;
GRANT SELECT ON walkie_admin.walk_records TO walkie_admin_reader;
COMMIT;
