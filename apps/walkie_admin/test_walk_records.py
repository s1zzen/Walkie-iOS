import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from walk_records import WalkSourceError, load_walks


class WalkQueryTests(unittest.TestCase):
    def test_bad_filter_cannot_reach_database(self):
        with patch("walk_records.subprocess.run") as run:
            for kwargs in ({"cohort": "other"}, {"status": "completed; SELECT 1"},
                           {"page": -1}, {"page": True}, {"page": 2**64}):
                with self.assertRaises(ValueError):
                    load_walks(**kwargs)
            run.assert_not_called()

    def test_unavailable_source_never_becomes_empty_cohort(self):
        with patch("walk_records.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaises(WalkSourceError):
                load_walks()


@unittest.skipUnless(os.environ.get("WALKIE_TEST_POSTGRES") == "1", "requires local PostgreSQL")
class WalkDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for command in ("initdb", "pg_ctl", "psql"):
            if not shutil.which(command):
                raise unittest.SkipTest(f"{command} is unavailable")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        data = str(Path(cls.tmp.name, "data"))
        cls.env = dict(os.environ, PGHOST=cls.tmp.name, PGPORT="55439", PGUSER="test_owner", PGDATABASE="postgres")
        for variable in ("PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"):
            cls.env.pop(variable, None)
        subprocess.run(["initdb", "-D", data, "-U", "test_owner", "-A", "trust", "--no-locale"],
                       stdout=subprocess.DEVNULL, check=True)
        subprocess.run(["pg_ctl", "-D", data, "-l", str(Path(cls.tmp.name, "pg.log")),
                        "-o", f"-k {cls.tmp.name} -p 55439 -c listen_addresses=''", "-w", "start"],
                       check=True, stdout=subprocess.DEVNULL)
        cls.addClassCleanup(subprocess.run, ["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"],
                            check=True, stdout=subprocess.DEVNULL)
        schema = """
            CREATE ROLE walkie_admin_reader LOGIN;
            CREATE TABLE users(id int, is_internal bool, deleted_at timestamptz);
            CREATE TABLE route_versions(id int, body jsonb);
            CREATE TABLE walks(id int, user_id int, version_id int, status text, kind text,
                started_at timestamptz, ended_at timestamptz, stats jsonb, rating int, finish_method text);
            CREATE TABLE walk_checkpoints(walk_id int, version_id int, stop_order int, kind text);
            INSERT INTO users VALUES (1,false,NULL), (2,true,NULL);
            INSERT INTO route_versions VALUES (2,'{"stops":[{},{},{},{}],"visited_stop_orders":[1]}');
            INSERT INTO walks SELECT n, 1, 2, 'completed', 'regular',
                '2026-01-01'::timestamptz + n * interval '1 minute', now(),
                '{"distance_m":0,"duration_s":1000}', 4, 'finish_last_point'
                FROM generate_series(1,26) n;
            INSERT INTO walks VALUES (27,2,2,'in_progress','regular',now(),NULL,NULL,NULL,NULL);
            INSERT INTO walk_checkpoints VALUES (1,1,1,'visited'), (1,1,4,'visited'),
                (1,2,2,'skipped'), (1,2,2,'visited'), (1,2,2,'visited'), (1,2,3,'skipped');
        """
        install = Path(__file__).with_name("walk_view.sql").read_text()
        subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1"], input=schema + install, env=cls.env,
                       text=True, check=True, stdout=subprocess.DEVNULL)

    def setUp(self):
        env = dict(self.env, WALKIE_ADMIN_DB_MODE="direct", PGUSER="walkie_admin_reader")
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_page_and_rerouted_progress(self):
        first, second = load_walks(), load_walks(2)
        self.assertEqual((len(first["rows"]), len(second["rows"]), second["total"]), (25, 1, 26))
        row = second["rows"][0]
        self.assertEqual((row["planned_stops"], row["visited_stops"], row["skipped_stops"]), (4, 2, 1))
        self.assertEqual((row["distance_m"], row["duration_s"]), (0, 1000))
        self.assertEqual(load_walks(3)["rows"], [])

    def test_counts_respect_cohort_and_detail_respects_status(self):
        page = load_walks(status="in_progress", cohort="all")
        self.assertEqual(page["counts"], {"all": 27, "completed": 26, "not_completed": 0, "in_progress": 1})
        self.assertEqual(page["total"], 1)
        self.assertTrue(page["rows"][0]["internal"])
        self.assertIsNone(page["rows"][0]["distance_m"])
        self.assertEqual(load_walks(cohort="internal", status="completed")["total"], 0)

    def test_login_cannot_read_users(self):
        result = subprocess.run(["psql", "-XAtc", "select * from users"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
