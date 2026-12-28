import json, os, re, sqlite3, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import console, store
from app import create_app
H = "https://localhost"

class LabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "lab_events.db"
        store.init_db(self.db)
        store.start_experiment(self.db, "E1")
        self.app = create_app(self.db, "E1", "k" * 32)

    def tearDown(self):
        self.tmp.cleanup()

    def open(self):
        c = self.app.test_client()
        html = c.get("/", base_url=H).get_data(as_text=True)
        return c, re.search(r'const csrf = "([^"]+)"', html).group(1)

    def post(self, c, path, **body):
        return c.post(path, json=body, base_url=H)

    def test_flow_duplicates_scoring_and_analytics(self):
        c, t = self.open()
        c.get("/", base_url=H)
        c.head("/", base_url=H)
        self.assertEqual(self.post(c, "/event/quiz", csrf_token=t, answer="b").status_code, 409)
        for _ in range(2):
            self.assertEqual(self.post(c, "/event/review", csrf_token=t).status_code, 200)
        self.assertEqual(self.post(c, "/event/quiz", csrf_token=t, answer="b").json["score"], 100)
        self.assertEqual(self.post(c, "/event/quiz", csrf_token=t, answer="a").json["score"], 100)
        c2, t2 = self.open()
        self.open()
        self.post(c2, "/event/review", csrf_token=t2)
        self.post(c2, "/event/quiz", csrf_token=t2, answer="c")
        s = store.analyze(self.db, "E1")["summary"]
        self.assertEqual((s["page_open_events"], s["unique_sessions"], s["alert_interactions"],
                          s["quiz_submissions"], s["completed_exercises"], s["completion_rate_pct"],
                          s["average_score"]), (3, 3, 2, 2, 2, 66.7, 50.0))

    def test_rejections_and_no_admin(self):
        c, t = self.open()
        self.assertEqual(self.post(c, "/event/review", csrf_token="bad").status_code, 403)
        self.assertEqual(self.post(c, "/event/review", csrf_token="é").status_code, 403)
        self.assertEqual(self.post(c, "/event/review", csrf_token=t, note="x").status_code, 400)
        self.assertEqual(self.post(c, "/event/quiz", csrf_token=t, answer="z").status_code, 400)
        self.assertEqual(c.post("/event/review", data="x", base_url=H).status_code, 400)
        for path in ("/dashboard", "/admin/login"):
            self.assertEqual(c.get(path).status_code, 404)
        codes = [self.post(c, "/event/review", csrf_token=t).status_code for _ in range(25)]
        self.assertIn(429, codes)

    def test_migration_keeps_old_rows(self):
        old = Path(self.tmp.name) / "old.db"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, "
                   "timestamp TEXT NOT NULL, session_ref TEXT NOT NULL, score INTEGER)")
        for _ in range(2):
            db.execute("INSERT INTO events(event,timestamp,session_ref) VALUES "
                       "('PAGE_OPENED','2026-01-01T00:00:00+00:00','abc')")
        db.commit()
        db.close()
        self.assertTrue(store.init_db(old).exists())
        self.assertIsNone(store.init_db(old))
        self.assertEqual(len(store.rows(old, "LEGACY")), 2)

    def test_reports(self):
        self.open()
        for scope in ("E1", None, "LEGACY"):
            files = store.export(self.db, Path(self.tmp.name) / "r", scope)
            self.assertEqual(len(files), 4)
            json.loads(files[1].read_text())

    def test_process_lifecycle_with_fake_tunnel(self):
        os.environ["LAB_CLOUDFLARED"] = str(ROOT / "tests" / "fake_cloudflared.py")
        lab = console.Lab(self.db, public_wait=0)
        try:
            lab.start()
            self.assertEqual(lab.url, "https://fake-test-tunnel.trycloudflare.com")
            self.assertFalse(lab.verified)  # must not claim success
            self.assertTrue(console.healthy(f"http://127.0.0.1:{lab.port}", lab.instance))
            procs = (lab.flask, lab.tunnel)
        finally:
            lab.stop()
            del os.environ["LAB_CLOUDFLARED"]
        self.assertTrue(all(p.poll() is not None for p in procs))
        self.assertTrue(store.experiments(self.db)[0]["ended_at"])

    def test_single_instance(self):
        path = Path(self.tmp.name) / "l"
        first = console.lock_instance(path)
        self.assertIsNone(console.lock_instance(path))
        first.close()

if __name__ == "__main__":
    unittest.main()
