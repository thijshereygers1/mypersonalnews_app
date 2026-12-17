import os
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from google.genai import errors
import requests
import httpx2

from app import db, finance, reader, services, weather
from app.main import app


class NewsletterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_path = db.DB_PATH
        db.DB_PATH = Path(self.directory.name) / "newsletter.db"
        self.env = patch.dict(os.environ, {"ADMIN_PASSWORD": "test-password", "GEMINI_API_KEY": "test-key"})
        self.env.start()
        self.fill = patch("app.services.section_candidates", return_value=[])
        self.fill.start()
        self.real_fetch_article_text = services.fetch_article_text
        self.source_text = patch("app.services.fetch_article_text", return_value="Full source text.")
        self.source_text_mock = self.source_text.start()
        self.client = TestClient(app)
        self.client.__enter__()
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '0' WHERE key = 'exploration_enabled'")
        self.auth = ("admin", "test-password")
        self.origin = {"Origin": "http://testserver"}
        reader.last_request = 0.0

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.env.stop()
        self.fill.stop()
        self.source_text.stop()
        db.DB_PATH = self.old_path
        self.directory.cleanup()

    def post(self, url, data):
        return self.client.post(url, data=data, auth=self.auth, headers=self.origin, follow_redirects=False)

    def create_job(self, section=""):
        now = datetime.now(timezone.utc)
        with db.connect() as conn:
            job_id = conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at)
                                     VALUES (?, ?, 'running', ?)""", (section, now.date().isoformat(), now.isoformat())).lastrowid
            return dict(conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job_id,)).fetchone())

    def run_job(self, job):
        self.assertTrue(services.lock.acquire(blocking=False))
        services.status["running"] = True
        services.run_generation(job)

    def test_authentication_and_origin(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/admin").status_code, 401)
        self.assertEqual(self.client.post("/admin/generate", auth=self.auth).status_code, 403)
        with patch.dict(os.environ, {"ADMIN_PASSWORD": ""}):
            self.assertEqual(self.client.get("/admin").status_code, 503)

    def test_legacy_feed_schema_migrates(self):
        legacy_path = Path(self.directory.name) / "legacy.db"
        with sqlite3.connect(legacy_path) as conn:
            conn.execute("CREATE TABLE feeds (id INTEGER PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1)")
            conn.execute("INSERT INTO feeds (name, url) VALUES ('Existing', 'https://example.com/rss')")
            conn.execute("CREATE TABLE editions (id INTEGER PRIMARY KEY, date TEXT NOT NULL UNIQUE, title TEXT NOT NULL, intro TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'Previous edition', 'Intro')")
            conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE, category TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, why_it_matters TEXT NOT NULL, source_name TEXT NOT NULL, source_url TEXT NOT NULL)")
            conn.execute("INSERT INTO articles VALUES (1, 1, 'Science', 'Old story', 'Summary', 'Impact', 'News', 'https://example.com/story')")
            conn.execute("CREATE TABLE section_schedules (section TEXT PRIMARY KEY, schedule TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0)")
            conn.execute("INSERT INTO section_schedules VALUES ('Sports', '09:00', 1)")
        original_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_path
            db.initialize()
            with db.connect() as conn:
                row = conn.execute("SELECT name, kind FROM feeds").fetchone()
                self.assertEqual((row["name"], row["kind"]), ("Existing", "feed"))
                self.assertEqual(conn.execute("SELECT title FROM articles").fetchone()[0], "Old story")
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 13)
                self.assertEqual(conn.execute("SELECT image_url, source_description FROM articles").fetchone()[:], ("", ""))
                self.assertIsNone(conn.execute("SELECT front_rank FROM articles").fetchone()[0])
                self.assertEqual(conn.execute("SELECT title, frontpage_score FROM source_articles").fetchone()[:], ("Old story", 0))
                self.assertEqual(conn.execute("SELECT schedule, enabled, active FROM section_schedules WHERE section = 'Sports'").fetchone()[:], ("09:00", 1, 1))
        finally:
            db.DB_PATH = original_path

    def test_scoring_upgrade_imports_cached_unselected_sources_and_preserves_ranks(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("PRAGMA user_version = 10")
            conn.execute("UPDATE articles SET front_rank = 1 WHERE edition_id = ?", (edition_id,))
            conn.execute("INSERT INTO source_cache VALUES (?, 'feed', 10, ?, ?)",
                         ("https://example.com/feed", datetime.now(timezone.utc).isoformat(),
                          json.dumps([{"url": "https://example.com/unselected", "title": "Unselected", "description": "Original excerpt"}])))
        db.initialize()
        db.initialize()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT front_rank, frontpage_score FROM articles").fetchone()[:], (1, 100))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_articles").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT description, feed_url FROM source_articles WHERE title = 'Unselected'").fetchone()[:],
                             ("Original excerpt", "https://example.com/feed"))

    def test_source_text_origin_upgrade_preserves_existing_text(self):
        legacy_path = Path(self.directory.name) / "origin-upgrade.db"
        with sqlite3.connect(legacy_path) as conn:
            conn.execute("CREATE TABLE editions (id INTEGER PRIMARY KEY, date TEXT NOT NULL UNIQUE, title TEXT NOT NULL, intro TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'Previous', 'Intro')")
            conn.execute("""CREATE TABLE articles (id INTEGER PRIMARY KEY, edition_id INTEGER NOT NULL REFERENCES editions(id),
                            category TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, why_it_matters TEXT NOT NULL,
                            source_name TEXT NOT NULL, source_url TEXT NOT NULL, source_text TEXT NOT NULL DEFAULT '')""")
            conn.execute("INSERT INTO articles VALUES (1, 1, 'Science', 'Story', 'Summary', 'Impact', 'News', 'https://example.com/story', 'Retained text')")
            conn.execute("PRAGMA user_version = 12")
        original_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_path
            db.initialize()
            db.initialize()
            with db.connect() as conn:
                self.assertEqual(conn.execute("SELECT source_text, source_text_origin FROM articles").fetchone()[:],
                                 ("Retained text", ""))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 13)
        finally:
            db.DB_PATH = original_path

    def test_feeds_and_settings(self):
        self.assertEqual(self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"}).status_code, 303)
        self.assertIn("News", self.client.get("/admin", auth=self.auth).text)
        self.post("/admin/feeds", {"name": "Homepage", "url": "https://example.com/news", "kind": "webpage", "enabled": "on"})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT kind FROM feeds WHERE name = 'Homepage'").fetchone()[0], "webpage")
        with patch("app.services.fetch_feed", return_value=[{"title": "Preview", "url": "https://example.com/a"}]):
            self.assertIn("Preview", self.client.get("/admin/feeds/1/preview", auth=self.auth).text)
        self.post("/admin/feeds", {"id": "1", "name": "Updated", "url": "https://example.com/atom"})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT enabled FROM feeds").fetchone()[0], 0)
        settings = {"title": "Brief", "model": "gemini", "interests": "science", "tone": "short", "articles_per_feed": "5", "schedule": "14:30"}
        result = self.post("/admin/settings", {**settings, "exploration_enabled": "on"})
        self.assertEqual(result.status_code, 303)
        self.assertEqual(services.available_sections(), ["science"])
        self.assertEqual(db.settings()["exploration_enabled"], "1")
        self.post("/admin/settings", settings)
        self.assertEqual(db.settings()["exploration_enabled"], "0")
        self.assertEqual(self.post("/admin/feeds/1/delete", {}).status_code, 303)

    def test_webpage_source_fetch_and_preview(self):
        self.post("/admin/feeds", {"name": "Homepage", "url": "https://example.com/news", "kind": "webpage", "enabled": "on"})
        html = b'<html><head><title>News home</title><meta name="description" content="Latest news"></head><body><a href="/story">A detailed story headline</a><a href="/story">A duplicate story headline</a></body></html>'
        response = type("Response", (), {
            "url": "https://example.com/news", "encoding": "utf-8",
            "raise_for_status": lambda self: None,
            "iter_content": lambda self, size: iter([html]),
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
        })()
        with patch("app.services.requests.get", return_value=response):
            items = services.fetch_webpage("https://example.com/news", 5)
        self.assertEqual(items, [{"title": "A detailed story headline", "url": "https://example.com/story", "description": ""}])
        with patch("app.services.fetch_webpage", return_value=items):
            page = self.client.get("/admin/feeds/1/preview", auth=self.auth)
        self.assertIn("A detailed story headline", page.text)
        model_response = '{"intro":"Web briefing","stories":[{"source_index":0,"category":"News","title":"A detailed story headline","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_webpage", return_value=items), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = model_response
            self.assertIn("1 stories", services.generate())
        self.assertIn("A detailed story headline", self.client.get("/").text)

    def test_gemini_source_discovery(self):
        suggestion = '{"sources":[{"name":"Science News","url":"https://example.com/science/rss","kind":"feed","reason":"Covers science research"}]}'
        with patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = suggestion
            result = self.client.post("/admin/discover", auth=self.auth, headers=self.origin, follow_redirects=False)
        self.assertEqual(result.status_code, 200)
        self.assertIn("Science News", result.text)
        self.assertIn("Preview source", result.text)
        self.assertIn("Add source", result.text)
        self.post("/admin/feeds", {"name": "Science News", "url": "https://example.com/science/rss",
                                   "kind": "feed", "enabled": "on"})
        page = self.client.get("/admin", auth=self.auth).text
        self.assertIn("Covers science research", page)
        self.assertIn("Already added", page)
        self.post("/admin/feeds", {"name": "Duplicate", "url": "https://example.com/science/rss", "enabled": "on"})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0], 1)
        with patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = '{"sources":[{"name":"Bad","url":"file:///etc/passwd","kind":"feed","reason":"Bad"}]}'
            with self.assertRaises(ValueError):
                services.recommend_sources()

    def test_suggested_source_preview_before_add(self):
        items = [{"title": "Latest research article", "url": "https://example.com/story", "description": ""}]
        with patch("app.services.fetch_source", return_value=items):
            preview = self.post("/admin/sources/preview", {
                "name": "Science News", "url": "https://example.com/science", "kind": "webpage",
            })
        self.assertEqual(preview.status_code, 200)
        self.assertIn("Add this source", preview.text)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0], 0)

    def test_generation_archive_and_database(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        self.post("/admin/feeds", {"name": "Broken", "url": "https://example.com/broken", "enabled": "on"})
        feed = [{"title": "Original", "url": "https://example.com/story", "description": "News"}]
        model_response = '{"intro":"Welcome","stories":[{"source_index":0,"category":"Science","title":"A discovery","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_feed", side_effect=[feed, ValueError("unavailable")]), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = model_response
            self.assertIn("1 stories", services.generate())
        self.assertIn("A discovery", self.client.get("/").text)
        self.assertIn("Welcome", self.client.get("/archive?q=discovery").text)
        self.assertIn("Science", self.client.get("/admin/db?table=articles", auth=self.auth).text)
        self.assertEqual(self.client.get("/admin/db?table=not_a_table", auth=self.auth).status_code, 404)
        self.assertTrue(self.client.get("/admin/db/backup", auth=self.auth).content.startswith(b"SQLite format 3"))
        self.assertNotIn("gemini_api_key", self.client.get("/admin/db/export.json", auth=self.auth).text)
        self.assertEqual(self.post("/admin/db/vacuum", {}).status_code, 303)
        self.post("/admin/db/clear", {"before": "9999-12-31", "confirm": "yes"})
        self.assertIn("No edition yet", self.client.get("/").text)

    def test_invalid_model_output_does_not_replace_edition(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        item = [{"title": "Original", "url": "https://example.com/story", "description": ""}]
        with patch("app.services.fetch_feed", return_value=item), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = '{"intro":"ok","stories":[{"source_index":0,"category":"A","title":"Keep","summary":"S","why_it_matters":"W"}]}'
            services.generate()
            client.return_value.models.generate_content.return_value.text = '{"intro":"bad","stories":[{"source_index":9,"category":"A","title":"Bad","summary":"S","why_it_matters":"W"}]}'
            with self.assertRaises(ValueError):
                services.generate()
        self.assertIn("Keep", self.client.get("/").text)

    def test_gemini_unavailable_preserves_edition_and_releases_lock(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        item = [{"title": "Original", "url": "https://example.com/story", "description": ""}]
        response = '{"intro":"Welcome","stories":[{"source_index":0,"category":"News","title":"Keep this edition","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_feed", return_value=item), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = response
            services.generate()
            client.return_value.models.generate_content.side_effect = errors.ServerError(
                503, {"error": {"message": "High demand", "status": "UNAVAILABLE"}})
            job = self.create_job()
            self.run_job(job)
        self.assertIn("temporarily unavailable or busy", services.status["message"])
        self.assertFalse(services.status["running"])
        self.assertFalse(services.lock.locked())
        self.assertIn("Keep this edition", self.client.get("/").text)
        with db.connect() as conn:
            retry = conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job["id"],)).fetchone()
            self.assertEqual(retry["attempts"], 1)
            self.assertEqual(retry["state"], "retry")
            job = dict(retry)
        with patch("app.services.generate", return_value="Published"):
            self.run_job(job)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM generation_jobs WHERE id = ?", (job["id"],)).fetchone()[0], "done")

    def test_transient_failure_in_section_does_not_replace_edition(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        item = [{"title": "Original", "url": "https://example.com/story", "description": ""}]
        response = '{"intro":"Welcome","stories":[{"source_index":0,"category":"News","title":"Keep","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_feed", return_value=item), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = response
            services.generate()
            with patch("app.services.section_candidates", side_effect=services.TransientGenerationError("Busy")):
                with self.assertRaises(services.TransientGenerationError):
                    services.generate()
        self.assertIn("Keep", self.client.get("/").text)

    def test_retry_resumes_validated_model_and_source_checkpoints(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        item = [{"title": "Original", "url": "https://example.com/story", "description": "Details"}]
        digest = '{"intro":"Welcome","stories":[{"source_index":0,"category":"News","title":"Saved","summary":"Summary","why_it_matters":"Impact"}]}'
        job = self.create_job()
        with patch("app.services.fetch_source", return_value=item) as fetch, patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = digest
            with patch("app.services.section_candidates", side_effect=services.TransientGenerationError("Busy")):
                self.run_job(job)
            with db.connect() as conn:
                retry = dict(conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (job["id"],)).fetchone())
                self.assertEqual(retry["state"], "retry")
                self.assertGreater(conn.execute("SELECT COUNT(*) FROM generation_checkpoints").fetchone()[0], 0)
                conn.execute("DELETE FROM source_cache")
            client.return_value.models.generate_content.side_effect = AssertionError("Should reuse checkpoint")
            self.run_job(retry)
            self.assertEqual(client.return_value.models.generate_content.call_count, 1)
            self.assertEqual(fetch.call_count, 1)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM generation_jobs WHERE id = ?", (job["id"],)).fetchone()[0], "done")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM generation_checkpoints").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT source_text FROM articles").fetchone()[0], "Full source text.")
        self.assertIn("Saved", self.client.get("/").text)

    def test_completed_digest_reused_only_for_matching_inputs(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        item = [{"title": "Original", "url": "https://example.com/story", "description": "Details"}]
        digest = '{"intro":"Welcome","stories":[{"source_index":0,"category":"News","title":"Saved","summary":"Summary","why_it_matters":"Impact"}],"front_page":[0]}'
        with patch("app.services.fetch_source", return_value=item), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = digest
            self.run_job(self.create_job())
            self.run_job(self.create_job())
            self.assertEqual(client.return_value.models.generate_content.call_count, 1)
            with db.connect() as conn:
                conn.execute("UPDATE settings SET value = 'A different tone' WHERE key = 'tone'")
            self.run_job(self.create_job())
            self.assertEqual(client.return_value.models.generate_content.call_count, 2)

    def test_section_replacement_preserves_other_sections_and_clears_reader_cache(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("""INSERT INTO articles (edition_id, category, title, summary, why_it_matters, source_name, source_url)
                            VALUES (?, 'Sports', 'Old sports', 'S', 'W', 'News', 'https://example.com/old')""", (edition_id,))
            conn.execute("INSERT INTO reader_content VALUES (?, 'translate:nl', '{}')", (edition_id,))
        item = {"title": "Sport", "url": "https://example.com/new", "description": "Detail", "source": "News"}
        story = services.Story(source_index=0, category="Sports", title="New sports", summary="S", why_it_matters="W")
        with patch("app.services.cached_source", return_value=[item]), patch("app.services.fill_section", return_value=[(story, item)]):
            services.generate_section("Sports", "2026-01-01")
        with db.connect() as conn:
            titles = [row[0] for row in conn.execute("SELECT title FROM articles WHERE edition_id = ?", (edition_id,))]
            self.assertIn("Discovery", titles)
            self.assertIn("New sports", titles)
            self.assertNotIn("Old sports", titles)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reader_content").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT source_text FROM articles WHERE title = 'New sports'").fetchone()[0], "Full source text.")
        with patch("app.services.cached_source", return_value=[]), patch("app.services.fill_section", return_value=[]):
            with self.assertRaises(services.GenerationError):
                services.generate_section("Sports", "2026-01-01")
        self.assertIn("New sports", self.client.get("/archive/2026-01-01/sections?section=Sports").text)

    def test_job_overview(self):
        self.assertEqual(self.client.get("/admin/jobs").status_code, 401)
        self.assertIn("No jobs are queued", self.client.get("/admin/jobs", auth=self.auth).text)
        with patch("app.services.dispatch_generation"):
            self.assertTrue(services.start_generation("Sports"))
        with db.connect() as conn:
            jobs = conn.execute("SELECT section, created_at FROM generation_jobs ORDER BY id").fetchall()
            self.assertEqual([row["section"] for row in jobs], ["Sports", services.WEATHER_JOB, services.FRONT_PAGE_JOB])
            self.assertTrue(all(row["created_at"] for row in jobs))
            now = datetime.now(timezone.utc).isoformat()
            conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at, message, started_at, finished_at)
                            VALUES ('', '2026-01-01', 'failed', ?, 'Boom happened', ?, ?)""", (now, now, now))
        page = self.client.get("/admin/jobs", auth=self.auth).text
        self.assertIn("Sports", page)
        self.assertIn("Front page", page)
        self.assertNotIn(services.FRONT_PAGE_JOB, page)
        self.assertIn("queued", page)
        self.assertIn("Boom happened", page)
        self.assertIn("/admin/jobs", self.client.get("/admin", auth=self.auth).text)

    def test_section_schedules_and_job_cancellation(self):
        result = self.post("/admin/sections/Sports/schedule", {"schedule": "09:45", "enabled": "on"})
        self.assertEqual(result.status_code, 303)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT schedule, enabled FROM section_schedules WHERE section = 'Sports'").fetchone()[:], ("09:45", 1))
            now = datetime.now(timezone.utc)
            job_id = conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at)
                                     VALUES ('Sports', ?, 'retry', ?)""",
                                  (now.date().isoformat(), (now + timedelta(hours=1)).isoformat())).lastrowid
        self.assertFalse(services.dispatch_generation())
        cancelled = self.post(f"/admin/jobs/{job_id}/cancel", {})
        self.assertEqual(cancelled.status_code, 303)
        self.assertTrue(cancelled.headers["location"].startswith("/admin/jobs?"))
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM generation_jobs WHERE id = ?", (job_id,)).fetchone()[0], "cancelled")
        self.assertEqual(self.post("/admin/sections/Unknown/generate", {}).status_code, 404)
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("UPDATE articles SET category = 'Science & Tech' WHERE edition_id = ?", (edition_id,))
            conn.execute("UPDATE settings SET value = value || ', Science & Tech' WHERE key = 'interests'")
        self.post("/admin/sections/schedule", {"section": "Science & Tech", "schedule": "10:00", "enabled": "on"})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT schedule FROM section_schedules WHERE section = 'Science & Tech'").fetchone()[0], "10:00")

    def test_scheduled_sections_queue_front_page_once_after_all_sections(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'Science, Sports' WHERE key = 'interests'")
            conn.execute("DELETE FROM section_schedules")
            conn.executemany("INSERT INTO section_schedules (section, schedule, enabled) VALUES (?, ?, 1)",
                             [("Science", "01:00"), ("Sports", "02:00")])
        with patch("app.services.dispatch_generation"):
            services.start_scheduled_section("Science")
            with db.connect() as conn:
                self.assertEqual([row["section"] for row in conn.execute(
                    "SELECT section FROM generation_jobs ORDER BY id")], ["Science"])
            services.start_scheduled_section("Sports")
            services.start_scheduled_section("Sports")
        with db.connect() as conn:
            jobs = conn.execute("SELECT section, scheduled FROM generation_jobs ORDER BY id").fetchall()
            self.assertEqual([tuple(row) for row in jobs],
                             [("Science", 1), ("Sports", 1), (services.WEATHER_JOB, 1), (services.FRONT_PAGE_JOB, 1)])
            self.assertTrue(all(row["created_at"] for row in conn.execute("SELECT created_at FROM generation_jobs")))
            conn.execute("UPDATE settings SET value = 'Science, Sports, Art' WHERE key = 'interests'")
            conn.execute("INSERT INTO section_schedules (section, schedule, enabled) VALUES ('Art', '03:00', 1)")
        with patch("app.services.dispatch_generation"):
            services.start_scheduled_section("Art")
        with db.connect() as conn:
            self.assertEqual([row["section"] for row in conn.execute(
                "SELECT section FROM generation_jobs ORDER BY id")],
                ["Science", "Sports", services.WEATHER_JOB, services.FRONT_PAGE_JOB, "Art", services.WEATHER_JOB, services.FRONT_PAGE_JOB])
        from app.main import scheduler, schedule_job
        schedule_job()
        self.assertIsNone(scheduler.get_job("daily"))
        self.assertIsNone(scheduler.get_job("section:Politics"))
        self.assertIsNotNone(scheduler.get_job("section:Science"))

    def test_existing_interests_and_schedules_migrate_once(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'Science' WHERE key = 'interests'")
            conn.execute("UPDATE settings SET value = '06:15' WHERE key = 'schedule'")
            conn.execute("DELETE FROM section_schedules")
            conn.execute("INSERT INTO section_schedules (section, schedule, enabled) VALUES ('Sports', '02:30', 0)")
            conn.execute("PRAGMA user_version = 8")
        db.initialize()
        self.assertEqual(services.available_sections(), ["Science", "Sports"])
        with db.connect() as conn:
            rows = {row["section"]: (row["schedule"], row["enabled"])
                    for row in conn.execute("SELECT * FROM section_schedules")}
            self.assertEqual(rows, {"Science": ("06:15", 1), "Sports": ("02:30", 0)})
            conn.execute("UPDATE settings SET value = 'Science' WHERE key = 'interests'")
        db.initialize()
        self.assertEqual(services.available_sections(), ["Science"])

    def test_base_version_nine_migrates_active_sections_once(self):
        with db.connect() as conn:
            conn.execute("ALTER TABLE generation_jobs DROP COLUMN scheduled")
            conn.execute("UPDATE settings SET value = 'science, Sport' WHERE key = 'interests'")
            conn.execute("UPDATE settings SET value = '06:15' WHERE key = 'schedule'")
            conn.execute("DELETE FROM section_schedules")
            conn.execute("INSERT INTO section_schedules VALUES ('Sports', '02:30', 0, 0)")
            conn.execute("INSERT INTO section_schedules VALUES ('Science', '01:30', 0, 1)")
            conn.execute("INSERT INTO section_schedules VALUES ('Art', '03:30', 1, 1)")
            conn.execute("PRAGMA user_version = 9")
        db.initialize()
        self.assertEqual(services.available_sections(), ["science", "Art"])
        with db.connect() as conn:
            rows = {row["section"]: (row["schedule"], row["enabled"], row["active"])
                    for row in conn.execute("SELECT * FROM section_schedules")}
            self.assertEqual(rows, {"Science": ("01:30", 0, 1), "Sports": ("02:30", 0, 0),
                                    "Art": ("03:30", 1, 1)})
            conn.execute("UPDATE settings SET value = 'Science' WHERE key = 'interests'")
        db.initialize()
        self.assertEqual(services.available_sections(), ["Science"])

    def test_manual_edition_queues_each_topic_then_front_page(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'Science, Sports' WHERE key = 'interests'")
        with patch("app.services.dispatch_generation"):
            self.post("/admin/generate", {})
        with db.connect() as conn:
            self.assertEqual([row["section"] for row in conn.execute(
                "SELECT section FROM generation_jobs ORDER BY id")], ["Science", "Sports", services.WEATHER_JOB, services.FRONT_PAGE_JOB])
            self.assertTrue(all(row["created_at"] for row in conn.execute("SELECT created_at FROM generation_jobs")))

    def test_schedule_survives_topic_capitalization_change(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'science' WHERE key = 'interests'")
            conn.execute("DELETE FROM section_schedules")
            conn.execute("INSERT INTO section_schedules (section, schedule, enabled) VALUES ('Science', '03:15', 1)")
        from app.main import scheduler, schedule_job
        schedule_job()
        self.assertIsNotNone(scheduler.get_job("section:science"))
        self.assertIn('value="03:15"', self.client.get("/admin", auth=self.auth).text)
        with patch("app.services.dispatch_generation"):
            services.start_scheduled_section("science")
        with db.connect() as conn:
            self.assertEqual([row["section"] for row in conn.execute(
                "SELECT section FROM generation_jobs ORDER BY id")], ["science", services.WEATHER_JOB, services.FRONT_PAGE_JOB])

    def test_front_page_ranks_saved_sections_without_replacing_stories(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("""INSERT INTO articles
                            (edition_id, category, title, summary, why_it_matters, source_name, source_url)
                            VALUES (?, 'Sports', 'Match', 'Summary', 'Impact', 'News', 'https://example.com/b')""",
                         (edition_id,))
            ids = [row["id"] for row in conn.execute("SELECT id FROM articles ORDER BY id")]
            conn.execute("UPDATE articles SET frontpage_score = 90 WHERE id = ?", (ids[1],))
            conn.execute("UPDATE settings SET value = '' WHERE key = 'gemini_api_key'")
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
            services.generate_front_page("2026-01-01")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT intro FROM editions WHERE id = ?", (edition_id,)).fetchone()[0],
                             "Match / Discovery")
            self.assertEqual([row["id"] for row in conn.execute(
                "SELECT id FROM articles WHERE edition_id = ? ORDER BY front_rank", (edition_id,))], ids[::-1])
            conn.execute("UPDATE articles SET language = 'nl' WHERE id = ?", (ids[0],))
            conn.execute("UPDATE articles SET frontpage_score = 95 WHERE id = ?", (ids[0],))
        with patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
            services.generate_front_page("2026-01-01")
        with db.connect() as conn:
            self.assertEqual([row["id"] for row in conn.execute(
                "SELECT id FROM articles WHERE edition_id = ? ORDER BY front_rank", (edition_id,))], ids)
        with self.assertRaises(services.GenerationError):
            services.generate_front_page("2025-01-01")

    def test_front_page_top_three_scores_ties_and_duplicate_sources(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("DELETE FROM articles WHERE edition_id = ?", (edition_id,))
            conn.executemany(
                """INSERT INTO articles (edition_id, category, title, summary, why_it_matters,
                   source_name, source_url, frontpage_score) VALUES (?, 'Science', ?, 'S', 'W', 'News', ?, ?)""",
                [(edition_id, title, "https://example.com/" + url, score) for title, url, score in (
                    ("Low story", "low", 10), ("First tie", "first", 80), ("Second tie", "second", 80),
                    ("Lead story", "lead", 95), ("Duplicate lead", "lead", 90))])
        with patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
            services.generate_front_page("2026-01-01")
            page = self.client.get("/archive/2026-01-01").text
        self.assertLess(page.index("<h3 data-field=\"title\">Lead story"), page.index("<h3 data-field=\"title\">First tie"))
        self.assertLess(page.index("<h3 data-field=\"title\">First tie"), page.index("<h3 data-field=\"title\">Second tie"))
        self.assertNotIn("<h3 data-field=\"title\">Low story", page)
        self.assertNotIn("<h3 data-field=\"title\">Duplicate lead", page)
        with db.connect() as conn:
            conn.execute("DELETE FROM articles WHERE title NOT IN ('Lead story', 'Duplicate lead')")
        services.generate_front_page("2026-01-01")
        page = self.client.get("/archive/2026-01-01").text
        self.assertNotIn("ranking unavailable", page)
        self.assertNotIn("<h3 data-field=\"title\">Duplicate lead", page)

    def test_frontpage_job_bypasses_deferred_gemini_and_refreshes_after_retry(self):
        self.insert_reader_edition()
        now = datetime.now(timezone.utc)
        with db.connect() as conn:
            retry_id = conn.execute(
                """INSERT INTO generation_jobs (section, edition_date, state, next_at)
                   VALUES ('Science', '2026-01-01', 'retry', ?)""",
                ((now + timedelta(hours=1)).isoformat(),)).lastrowid
            front_id = conn.execute(
                """INSERT INTO generation_jobs (section, edition_date, state, next_at)
                   VALUES (?, '2026-01-01', 'queued', ?)""", (services.FRONT_PAGE_JOB, now.isoformat())).lastrowid
        with patch("app.services.threading.Thread") as thread:
            self.assertTrue(services.dispatch_generation())
            selected = thread.call_args.kwargs["args"][0]
            self.assertEqual(selected["id"], front_id)
        try:
            with patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
                services.run_generation(selected)
            with db.connect() as conn:
                self.assertEqual(conn.execute("SELECT state FROM generation_jobs WHERE id = ?", (retry_id,)).fetchone()[0], "retry")
                retry = dict(conn.execute("SELECT * FROM generation_jobs WHERE id = ?", (retry_id,)).fetchone())
            with patch("app.services.generate_section", return_value="Published"):
                self.run_job(retry)
            with db.connect() as conn:
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM generation_jobs WHERE section = ? AND state = 'queued'",
                    (services.FRONT_PAGE_JOB,)).fetchone()[0], 1)
        finally:
            services.status["running"] = False

    def test_frontpage_uses_current_location_not_gemini_checkpoint(self):
        edition_id = self.insert_reader_edition()
        today = datetime.now(timezone.utc).date().isoformat()
        self.post("/admin/locations", {"name": "Brasschaat, Belgium", "latitude": 51.29, "longitude": 4.49})
        with db.connect() as conn:
            conn.execute("UPDATE editions SET date = ? WHERE id = ?", (today, edition_id))
        forecast = {"timezone": "Europe/Brussels", "days": [
            {"date": today, "high": 8, "low": 3, "rain": 20, "condition": "Overcast"}], "hours": []}
        with patch("app.services.generation_inputs", side_effect=AssertionError("Must not use Gemini inputs")), \
                patch("app.services.genai.Client", side_effect=AssertionError("No AI")), \
                patch("app.weather.fetch_forecast", return_value=forecast) as fetch:
            services.generate_weather(today)
        with patch("app.services.genai.Client", side_effect=AssertionError("No AI")), \
                patch("app.weather.fetch_forecast", side_effect=AssertionError("Frontpage must use the database")):
            services.generate_front_page(today)
        saved = fetch.call_args.args[0]
        self.assertEqual((saved["name"], saved["latitude"], saved["longitude"]), ("Brasschaat, Belgium", 51.29, 4.49))
        with patch("app.weather.fetch_forecast", side_effect=AssertionError("Reader must use the database")):
            page = self.client.get("/").text
        self.assertIn("<h3>Brasschaat, Belgium</h3>", page)
        self.assertIn("Time zone: Europe/Brussels (timekeeping region, not the forecast location)", page)

    def test_admin_prioritizes_settings_sections_and_keeps_logs_on_jobs_page(self):
        with db.connect() as conn:
            conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at, message)
                            VALUES ('Sports', '2026-01-01', 'failed', '', 'Detailed provider diagnostic')""")
        page = self.client.get("/admin", auth=self.auth).text
        self.assertLess(page.index("<h2>Newsletter settings"), page.index("<h2>Section generation"))
        self.assertNotIn("Detailed provider diagnostic", page)
        self.assertIn("Detailed provider diagnostic", self.client.get("/admin/jobs", auth=self.auth).text)
        with patch("app.services.dispatch_generation"):
            result = self.post("/admin/frontpage/generate", {})
        self.assertEqual(result.status_code, 303)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT section FROM generation_jobs ORDER BY id DESC LIMIT 1").fetchone()[0],
                             services.FRONT_PAGE_JOB)

    def test_discovery_is_separate_from_frontpage_and_preserves_saved_data(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '1' WHERE key = 'exploration_enabled'")
        with patch("app.services.dispatch_generation"):
            services.start_edition_generation()
        with db.connect() as conn:
            sections = [row["section"] for row in conn.execute("SELECT section FROM generation_jobs ORDER BY id")]
        self.assertEqual(sections[-3:], [services.DISCOVERY_JOB, services.WEATHER_JOB, services.FRONT_PAGE_JOB])
        story = services.Story(source_index=0, category="Gardening", title="Garden", summary="S",
                               why_it_matters="W", frontpage_score=25)
        item = {"url": "https://example.com/garden", "title": "Garden", "topic": "Gardening",
                "feed_url": "https://example.com/garden-feed"}
        db.archive_sources([item])
        with patch("app.services.explore_articles", return_value=[(story, item)]):
            services.generate_discovery("2026-01-01")
        services.generate_front_page("2026-01-01")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT title, frontpage_score FROM exploration_articles").fetchone()[:], ("Garden", 25))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM articles WHERE edition_id = ?", (edition_id,)).fetchone()[0], 1)
            discovery_id = conn.execute("SELECT id FROM exploration_articles").fetchone()[0]
        self.assertEqual(self.client.post(f"/reader/{edition_id}/expand/x{discovery_id}", headers=self.origin).json(),
                         {"text": "Full source text."})

    def test_scheduled_edition_builds_sections_then_front_page(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'Science, Sports' WHERE key = 'interests'")
            conn.execute("DELETE FROM section_schedules")
            conn.executemany("INSERT INTO section_schedules (section, schedule, enabled) VALUES (?, '02:00', 1)", [("Science",), ("Sports",)])
        with patch("app.services.dispatch_generation"):
            services.start_scheduled_section("Science")
            services.start_scheduled_section("Sports")
        with db.connect() as conn:
            jobs = [dict(row) for row in conn.execute("SELECT * FROM generation_jobs ORDER BY id")]

        def selected(_client, _config, section, _candidates):
            story = services.Story(source_index=0, category=section, title=section + " story",
                                   summary="Summary", why_it_matters="Impact")
            return [(story, {"url": "https://example.com/" + section, "source": "News"})]

        with patch("app.services.fill_section", side_effect=selected):
            for job in jobs[:2]:
                self.run_job(job)
        with db.connect() as conn:
            ids = [row["id"] for row in conn.execute("SELECT id FROM articles ORDER BY id")]
            self.assertEqual(len(ids), 2)
        with patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
            self.run_job(jobs[2])
            self.run_job(jobs[3])
        page = self.client.get("/").text
        self.assertIn("Science story / Sports story", page)
        self.assertIn("Science story", page)
        self.assertIn("Sports story", page)
        with db.connect() as conn:
            self.assertEqual([row["state"] for row in conn.execute(
                "SELECT state FROM generation_jobs ORDER BY id")], ["done", "done", "done", "done"])
    def test_all_section_schedules_save_at_once(self):
        sections = services.available_sections()
        data = {f"schedule_{name}": "11:30" for name in sections}
        data[f"enabled_{sections[0]}"] = "on"
        self.post("/admin/sections/schedules", data)
        with db.connect() as conn:
            rows = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
                "SELECT section, schedule, enabled, active FROM section_schedules")}
        self.assertEqual(set(rows), set(sections))
        self.assertEqual(rows[sections[0]], ("11:30", 1, 1))

    def test_admin_can_add_and_remove_sections(self):
        page = self.client.get("/admin", auth=self.auth).text
        self.assertIn('action="/admin/sections/add#sections"', page)
        self.assertIn('action="/admin/sections/remove#sections"', page)
        self.assertEqual(self.post("/admin/sections/add", {"section": " Science & Tech "}).status_code, 303)
        self.assertIn("Science & Tech", services.available_sections())
        with patch("app.services.start_generation", return_value=True) as start:
            self.assertEqual(self.post("/admin/sections/generate", {"section": "Science & Tech"}).status_code, 303)
            start.assert_called_once_with("Science & Tech")
        self.assertEqual(self.post("/admin/sections/Science%20%26%20Tech/schedule",
                                   {"schedule": "10:30", "enabled": "on"}).status_code, 303)
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("""INSERT INTO articles (edition_id, category, title, summary, why_it_matters, source_name, source_url)
                            VALUES (?, 'Science & Tech', 'Old story', 'S', 'W', 'News', 'https://example.com/old')""",
                         (edition_id,))
        self.assertEqual(self.post("/admin/sections/remove", {"section": "Science & Tech"}).status_code, 303)
        self.assertNotIn("Science & Tech", services.available_sections())
        self.assertEqual(self.post("/admin/sections/Science%20%26%20Tech/generate", {}).status_code, 404)
        with db.connect() as conn:
            saved = conn.execute("SELECT schedule, enabled, active FROM section_schedules WHERE section = 'Science & Tech'").fetchone()
            self.assertEqual(tuple(saved), ("10:30", 0, 0))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM articles WHERE title = 'Old story'").fetchone()[0], 1)
        self.assertIn("Old story", self.client.get("/archive/2026-01-01/sections?section=Science%20%26%20Tech").text)
        self.assertEqual(self.post("/admin/sections/add", {"section": "Science & Tech"}).status_code, 303)
        self.assertIn("Science & Tech", services.available_sections())
        self.assertEqual(self.post("/admin/sections/add", {"section": "   "}).status_code, 303)
        self.assertNotIn("Other News", {section for section in services.available_sections() if section not in services.STANDARD_SECTIONS})
        self.assertEqual(self.post("/admin/sections/add", {"section": "Sports"}).status_code, 303)
        self.assertEqual(self.post("/admin/sections/add", {"section": "x" * 101}).status_code, 303)
        self.assertEqual(self.post("/admin/sections/add", {"section": "One, Two"}).status_code, 303)
        self.assertNotIn("One", services.available_sections())

    def test_removing_and_readding_section_preserves_schedule_with_different_case(self):
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = 'science' WHERE key = 'interests'")
            conn.execute("DELETE FROM section_schedules")
            conn.execute("INSERT INTO section_schedules (section, schedule, enabled) VALUES ('Science', '03:15', 1)")
        self.post("/admin/sections/remove", {"section": "science"})
        self.assertEqual(services.available_sections(), [])
        self.post("/admin/sections/add", {"section": "science"})
        self.assertEqual(services.available_sections(), ["science"])
        with db.connect() as conn:
            self.assertEqual(tuple(conn.execute("SELECT schedule, enabled, active FROM section_schedules").fetchone()),
                             ("03:15", 0, 1))

    def test_fifo_deferred_jobs_block_later_jobs_until_cancelled(self):
        now = datetime.now(timezone.utc)
        with db.connect() as conn:
            first = conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at)
                                    VALUES ('', ?, 'retry', ?)""",
                                 (now.date().isoformat(), (now + timedelta(hours=1)).isoformat())).lastrowid
            second = conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at)
                                     VALUES ('Sports', ?, 'queued', ?)""", (now.date().isoformat(), now.isoformat())).lastrowid
        self.assertFalse(services.dispatch_generation())
        with patch("app.services.dispatch_generation"):
            self.post(f"/admin/jobs/{first}/cancel", {})
        with patch("app.services.threading.Thread") as thread:
            self.assertTrue(services.dispatch_generation())
            thread.return_value.start.assert_called_once()
            job = thread.call_args.kwargs["args"][0]
        self.assertEqual(job["id"], second)
        with patch("app.services.generate_section", return_value="Published"):
            services.run_generation(job)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM generation_jobs WHERE id = ?", (second,)).fetchone()[0], "done")

    def test_gemini_transport_timeout_is_retryable(self):
        client = MagicMock()
        client.models.generate_content.side_effect = httpx2.ReadTimeout("timed out")
        with self.assertRaises(services.TransientGenerationError):
            services.generate_content(client, model="test", contents="prompt")

    def test_market_history_cache_and_admin_tracking(self):
        self.assertEqual(self.post("/admin/instruments", {"symbol": "../BAD", "name": "Bad"}).status_code, 303)
        with patch("app.finance.fetch_prices", return_value=[{"date": "2026-01-01", "close": 1.0}]) as validate:
            self.post("/admin/instruments", {"symbol": "aapl.us", "name": "Apple"})
        validate.assert_called_once_with("AAPL.US")
        with db.connect() as conn:
            conn.execute("DELETE FROM price_cache")
        today = datetime.now(timezone.utc).date()
        recent = (today - timedelta(days=3)).isoformat()
        old = (today - timedelta(days=100)).isoformat()
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([f"Date,Open,High,Low,Close,Volume\n{old},1,2,1,1.5,20\n{recent},2,3,2,2.5,30\n".encode()])
        with patch("app.finance.requests.get", return_value=response) as fetch:
            self.assertEqual(finance.history("AAPL.US", "1m"), [{"date": recent, "close": 2.5}])
            self.assertEqual(len(finance.history("AAPL.US", "1y")), 2)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.client.get("/finance/history?symbol=OTHER.US").status_code, 400)
        self.insert_reader_edition()
        page = self.client.get("/sections?section=Finance").text
        self.assertIn('data-symbol="AAPL.US"', page)
        self.assertIn("not investment advice", page)
        self.post("/admin/instruments/AAPL.US/delete", {})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM price_cache").fetchone()[0], 0)

    def test_instrument_search_filters_and_maps_only_known_us_exchanges(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([json.dumps({"quotes": [
            {"symbol": "AAPL", "shortname": "Apple Inc.", "quoteType": "EQUITY", "exchange": "NMS", "exchDisp": "NASDAQ"},
            {"symbol": "VWCE.DE", "shortname": "Vanguard ETF", "quoteType": "ETF", "exchange": "GER", "exchDisp": "Xetra"},
            {"symbol": "ASML.AS", "shortname": "ASML", "quoteType": "EQUITY", "exchange": "AMS", "exchDisp": "Amsterdam"},
            {"symbol": "ABC.BR", "shortname": "Belgian Company", "quoteType": "EQUITY", "exchange": "BRU", "exchDisp": "Brussels"},
            {"symbol": "^INDEX", "shortname": "Index", "quoteType": "INDEX", "exchange": "NYQ"},
            {"symbol": "BAD", "quoteType": "EQUITY", "exchange": "NMS"},
        ]}).encode()])
        with patch("app.finance.requests.get", return_value=response) as get:
            matches = finance.search_instruments("Apple")
        self.assertEqual([match["symbol"] for match in matches], ["AAPL", "VWCE.DE", "ASML.AS", "ABC.BR"])
        self.assertEqual(matches[0]["suggested"], "AAPL.US")
        self.assertEqual(matches[1]["suggested"], "VWCE.DE")
        self.assertEqual(matches[2]["suggested"], "ASML.NL")
        self.assertEqual(matches[3]["suggested"], "")
        self.assertEqual(get.call_args.kwargs["params"]["q"], "Apple")
        with patch("app.finance.search_instruments", return_value=matches):
            page = self.post("/admin/instruments/search", {"query": "Apple"})
        self.assertEqual(page.status_code, 200)
        self.assertIn('value="AAPL.US"', page.text)
        self.assertIn("Vanguard ETF", page.text)
        self.assertIn("may differ from ABC.BR", page.text)
        with patch("app.finance.fetch_prices", return_value=[{"date": "2026-01-01", "close": 5.0}]):
            self.post("/admin/instruments", {"symbol": "AAPL.US", "name": "Apple Inc."})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT symbol, name FROM instruments").fetchone()[:], ("AAPL.US", "Apple Inc."))

    def test_instrument_search_empty_invalid_and_unavailable(self):
        with patch("app.finance.search_instruments", return_value=[]) as search:
            self.assertIn("No stocks or ETFs found", self.post("/admin/instruments/search", {"query": "unknown"}).text)
            self.assertIn("Enter 2 to 100 characters", self.post("/admin/instruments/search", {"query": "x"}).text)
            self.assertEqual(search.call_count, 1)
        with patch("app.finance.search_instruments", side_effect=requests.Timeout()):
            self.assertIn("Instrument search is unavailable", self.post("/admin/instruments/search", {"query": "Apple"}).text)
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([b'{"unexpected": true}'])
        with patch("app.finance.requests.get", return_value=response), self.assertRaises(ValueError):
            finance.search_instruments("Apple")
        self.assertEqual(self.client.post("/admin/instruments/search", data={"query": "Apple"}, headers=self.origin).status_code, 401)

    def test_invalid_or_unavailable_instruments_are_not_saved(self):
        response = MagicMock()
        response.__enter__.return_value = response
        for content in (b"No data", b"Date,Close\n2026-01-01,nan\n", b"Date,Close\n2026-01-01,-1\n"):
            response.iter_content.return_value = iter([content])
            with patch("app.finance.requests.get", return_value=response):
                result = self.post("/admin/instruments", {"symbol": "TYPO.US", "name": "Typo"})
            self.assertIn("error=", result.headers["location"])
        with patch("app.finance.requests.get", side_effect=requests.Timeout()):
            result = self.post("/admin/instruments", {"symbol": "AAPL.US", "name": "Apple"})
        self.assertIn("unavailable", result.headers["location"])
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM instruments").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM price_cache").fetchone()[0], 0)

    def test_all_fetched_articles_survive_ai_failure_cache_expiry_and_edition_deletion(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        items = [{"url": "https://example.com/" + str(i), "title": "Source " + str(i), "description": "Detail"}
                 for i in range(3)]
        with patch("app.services.fetch_feed", return_value=items), \
                patch("app.services.generate_content", side_effect=services.TransientGenerationError("Busy")):
            with self.assertRaises(services.TransientGenerationError):
                services.generate_section("Sports", "2026-01-01")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_articles").fetchone()[0], 3)
            conn.execute("DELETE FROM source_cache")
        story = services.Story(source_index=0, category="Sports", title="Selected", summary="S",
                               why_it_matters="W", frontpage_score=87)
        with patch("app.services.fetch_feed", return_value=items), \
                patch("app.services.fill_section", return_value=[(story, {**items[0], "source": "News"})]):
            services.generate_section("Sports", "2026-01-01")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT title, frontpage_score FROM articles").fetchone()[:], ("Selected", 87))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_articles").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT frontpage_score FROM source_articles WHERE source_url = ?", (items[0]["url"],)).fetchone()[0], 87)
            conn.execute("DELETE FROM editions")
            conn.execute("DELETE FROM source_cache")
        db.initialize()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM source_articles").fetchone()[0], 3)
        exported = self.client.get("/admin/db/export.json", auth=self.auth).json()
        self.assertEqual(len(exported["source_articles"]), 3)

    def test_invalid_gemini_score_keeps_published_section(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("UPDATE articles SET category = 'Sports' WHERE edition_id = ?", (edition_id,))
        item = {"url": "https://example.com/new", "title": "New", "source": "News"}
        response = {"intro": "Intro", "stories": [{"source_index": 0, "category": "Sports",
                    "title": "Invalid", "summary": "S", "why_it_matters": "W", "frontpage_score": 101}]}
        with patch("app.services.generate_content", return_value=SimpleNamespace(text=json.dumps(response))), \
                patch("app.services.cached_source", return_value=[item]):
            self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
            with self.assertRaises(ValueError):
                services.generate_section("Sports", "2026-01-01")
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT title FROM articles").fetchone()[0], "Discovery")

    def test_gemini_section_scores_drive_frontpage_from_saved_articles(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        items = [{"url": "https://example.com/" + str(i), "title": "Source " + str(i)} for i in range(2)]
        response = {"intro": "Intro", "stories": [
            {"source_index": i, "category": "Sports", "title": title, "summary": "S",
             "why_it_matters": "W", "frontpage_score": score}
            for i, (title, score) in enumerate((("Routine", 20), ("Important", 95)))]}
        with patch("app.services.fetch_feed", return_value=items), \
                patch("app.services.generate_content", return_value=SimpleNamespace(text=json.dumps(response))) as gemini:
            services.generate_section("Sports", "2026-01-01")
        self.assertIn("same scale across sections", gemini.call_args.kwargs["contents"])
        with patch("app.services.genai.Client", side_effect=AssertionError("No AI")):
            services.generate_front_page("2026-01-01")
        with db.connect() as conn:
            self.assertEqual([row[:] for row in conn.execute(
                "SELECT title, frontpage_score FROM articles ORDER BY front_rank")], [("Important", 95), ("Routine", 20)])

    def test_finance_news_queries_tracked_fund(self):
        with patch("app.finance.fetch_prices", return_value=[{"date": "2026-01-01", "close": 1.0}]):
            self.post("/admin/instruments", {"symbol": "VWCE.DE", "name": "Vanguard FTSE All-World"})
        self.fill.stop()
        found = [{"title": "Fund news", "url": "https://example.com/fund", "description": "Fund details"}]
        with patch("app.services.genai.Client") as client, patch("app.services.cached_source", return_value=found) as fetch:
            client.return_value.models.generate_content.return_value.text = '{"sources":[]}'
            items = services.section_candidates(client.return_value, db.settings(), "Finance", [], set())
        self.assertEqual(items[0]["url"], "https://example.com/fund")
        self.assertTrue(any("Vanguard" in call.args[0] for call in fetch.call_args_list))

    def test_source_cache_and_publication_date(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([
            b'<rss version="2.0"><channel><title>News</title><item><title>A report</title>'
            b'<link>https://example.com/story</link><pubDate>Wed, 16 Dec 2026 23:30:00 -0200</pubDate>'
            b'</item></channel></rss>'
        ])
        with patch("app.services.requests.get", return_value=response) as fetch:
            first = services.cached_source("https://example.com/rss", "feed", 5)
            self.assertEqual(services.cached_source("https://example.com/rss", "feed", 5), first)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(first[0]["source_date"], "2026-12-17")
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        digest = '{"intro":"Intro","stories":[{"source_index":0,"category":"News","title":"Report","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.cached_source", return_value=first), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = digest
            services.generate()
        self.assertIn('datetime="2026-12-17"', self.client.get("/").text)

    def test_direct_webpage_publication_date(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.url = "https://example.com/article"
        response.encoding = "utf-8"
        response.iter_content.return_value = iter([
            b'<title>Article</title><meta property="article:published_time" content="2026-12-16T23:30:00-02:00">'
            b'<a href="/news">A link to other news</a>'
        ])
        with patch("app.services.requests.get", return_value=response):
            self.assertEqual(services.fetch_webpage("https://example.com/article", 5)[0]["source_date"], "2026-12-17")

    def test_gemini_discovery_errors_are_actionable(self):
        for code, expected in ((503, "temporarily unavailable"), (429, "quota"),
                               (403, "denied access"), (404, "model was not found")):
            with self.subTest(code=code), patch("app.services.genai.Client") as client:
                error_type = errors.ServerError if code >= 500 else errors.ClientError
                client.return_value.models.generate_content.side_effect = error_type(
                    code, {"error": {"message": "Do not expose provider details"}})
                response = self.post("/admin/discover", {})
                self.assertIn(expected, response.text)
                self.assertNotIn("Do not expose provider details", response.text)

    def test_missing_api_key_is_an_actionable_setup_error(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.run_job(self.create_job())
            self.assertEqual(services.status["message"], "Configure a Gemini API key before generating.")
            self.assertFalse(services.status["running"])
            self.assertFalse(services.lock.locked())
            response = self.post("/admin/discover", {})
            self.assertIn("Configure a Gemini API key before discovering sources.", response.text)

    def test_source_connection_errors_are_actionable(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        for error, expected in ((requests.ConnectionError("DNS failed"), "DNS and network access"),
                                (requests.Timeout("Too slow"), "source timed out")):
            with self.subTest(error=type(error).__name__), patch("app.services.fetch_source", side_effect=error):
                response = self.client.get("/admin/feeds/1/preview", auth=self.auth)
                self.assertIn(expected, response.text)
                with self.assertRaisesRegex(services.GenerationError, expected):
                    services.generate()

    def test_blocked_source_has_actionable_preview_and_does_not_stop_generation(self):
        self.post("/admin/feeds", {"name": "Blocked", "url": "https://example.com/blocked", "enabled": "on"})
        self.post("/admin/feeds", {"name": "Working", "url": "https://example.com/rss", "enabled": "on"})
        blocked_response = requests.Response()
        blocked_response.status_code = 403
        blocked = requests.HTTPError("Forbidden", response=blocked_response)
        with patch("app.services.fetch_source", side_effect=blocked):
            preview = self.client.get("/admin/feeds/1/preview", auth=self.auth)
            self.assertIn("HTTP 403", preview.text)
            self.assertIn("official RSS/Atom", preview.text)
        item = [{"title": "News", "url": "https://example.com/story", "description": ""}]
        response = '{"intro":"Welcome","stories":[{"source_index":0,"category":"News","title":"Working story","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_source", side_effect=[blocked, item]), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = response
            message = services.generate()
        self.assertIn("Blocked: HTTP 403", message)
        self.assertIn("Working story", self.client.get("/").text)

    def test_generation_reports_actionable_feed_errors(self):
        with self.assertRaisesRegex(services.GenerationError, "No feeds are enabled"):
            services.generate()

        self.post("/admin/feeds", {"name": "Empty feed", "url": "https://example.com/rss", "enabled": "on"})
        with patch("app.services.fetch_feed", return_value=[]):
            with self.assertRaisesRegex(services.GenerationError, "Empty feed"):
                services.generate()

        with patch("app.services.generate", side_effect=services.GenerationError("Check feed previews.")):
            self.run_job(self.create_job())
        self.assertEqual(services.status["message"], "Check feed previews.")
        self.assertFalse(services.status["running"])

    def test_exploration_generation_and_profile_feedback(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '1' WHERE key = 'exploration_enabled'")
            conn.execute("UPDATE settings SET value = 'Science' WHERE key = 'interests'")
            conn.execute("INSERT INTO exploration_feedback VALUES (?, ?, 0)", ("https://old.example/article", "Old topic"))
        regular = [{"title": "Science story", "url": "https://example.com/science", "description": "Science news",
                    "feed_text": "Regular full feed content"}]
        discovery = [{"title": "City gardening", "url": "https://news.google.com/articles/garden", "description": "A garden",
                      "feed_text": "Discovery full feed content"}]
        responses = [
            SimpleNamespace(text='{"intro":"Hello","stories":[{"source_index":0,"category":"Science","title":"Science story","summary":"Summary","why_it_matters":"Impact"}]}'),
            SimpleNamespace(text='{"topics":["Science","Old topic","Urban gardening","Urban gardening"]}'),
            SimpleNamespace(text='{"intro":"Explore","stories":[{"source_index":0,"category":"Gardening","title":"City gardening","summary":"Plants in cities","why_it_matters":"More green space"},{"source_index":9,"category":"Bad","title":"Invalid","summary":"No","why_it_matters":"No"}]}'),
        ]
        with patch("app.services.genai.Client") as client, patch("app.services.fetch_feed", side_effect=[regular, discovery]) as fetch:
            client.return_value.models.generate_content.side_effect = responses
            result = services.generate()
            prompts = [call.kwargs["contents"] for call in client.return_value.models.generate_content.call_args_list]
            self.assertTrue(all("full feed content" not in prompt for prompt in prompts))
        self.assertNotIn("Exploration failed", result)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(fetch.call_args_list[1].args[0].startswith("https://news.google.com/rss/search?"))
        self.assertNotIn("Urban gardening", self.client.get("/").text)
        self.assertIn("City gardening", self.client.get("/").text)
        self.assertIn("Explore something new", self.client.get("/").text)
        self.assertIn('value="not_interested"', self.client.get("/").text)
        self.assertNotIn("Invalid", self.client.get("/").text)
        self.assertEqual(self.client.post("/admin/exploration/1/feedback", data={"vote": "interested"}, headers=self.origin).status_code, 401)
        self.assertEqual(self.client.post("/admin/exploration/1/feedback", data={"vote": "interested"}, auth=self.auth).status_code, 403)
        self.assertEqual(self.post("/admin/exploration/1/feedback", {"vote": "invalid"}).status_code, 400)
        self.assertEqual(self.post("/admin/exploration/999/feedback", {"vote": "interested"}).status_code, 404)
        self.assertEqual(self.post("/admin/exploration/999/follow", {}).status_code, 404)
        self.assertEqual(self.post("/admin/exploration/1/feedback", {"vote": "interested"}).status_code, 303)
        self.assertEqual(db.settings()["interests"], "Science, Urban gardening")
        self.assertEqual(self.post("/admin/exploration/1/feedback", {"vote": "interested"}).status_code, 303)
        self.assertEqual(db.settings()["interests"], "Science, Urban gardening")
        self.assertIn("Feedback: interesting", self.client.get("/").text)
        self.assertIn("Feedback: interesting", self.client.get("/admin", auth=self.auth).text)
        self.assertEqual(self.post("/admin/exploration/1/follow", {}).status_code, 303)
        self.assertEqual(self.post("/admin/exploration/1/follow", {}).status_code, 303)
        with db.connect() as conn:
            followed = conn.execute("SELECT * FROM feeds WHERE name = 'Google News: Urban gardening'").fetchall()
            self.assertEqual(len(followed), 1)
            self.assertEqual(followed[0]["kind"], "feed")
            self.assertEqual(followed[0]["enabled"], 1)
        self.assertNotIn("Follow this topic feed", self.client.get("/").text)
        self.assertIn("Topic feed already added", self.client.get("/admin", auth=self.auth).text)

    def test_negative_feedback_survives_edition_replacement(self):
        with db.connect() as conn:
            edition_id = conn.execute("INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'Test', 'Intro')").lastrowid
            conn.execute("""INSERT INTO exploration_articles
                (edition_id, topic, title, summary, why_it_matters, source_url, feed_name, feed_url)
                VALUES (?, 'Ocean farming', 'A story', 'Summary', 'Impact', 'https://example.com/story',
                        'Google News: Ocean farming', 'https://news.google.com/rss/search?q=Ocean+farming')""", (edition_id,))
        self.assertEqual(self.post("/admin/exploration/1/feedback", {"vote": "not_interested"}).status_code, 303)
        self.assertNotIn("Ocean farming", db.settings()["interests"])
        self.assertIn("Feedback: not interesting", self.client.get("/archive/2026-01-01").text)
        with db.connect() as conn:
            conn.execute("DELETE FROM editions WHERE id = ?", (edition_id,))
            self.assertEqual(conn.execute("SELECT interested FROM exploration_feedback WHERE topic = 'Ocean farming'").fetchone()[0], 0)
            new_edition = conn.execute("INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'New', 'Intro')").lastrowid
            conn.execute("""INSERT INTO exploration_articles
                (edition_id, topic, title, summary, why_it_matters, source_url, feed_name, feed_url)
                VALUES (?, 'Forests', 'Another story', 'Summary', 'Impact', 'https://example.com/new',
                        'Google News: Forests', 'https://news.google.com/rss/search?q=forests')""", (new_edition,))
        self.assertEqual(self.post("/admin/exploration/1/feedback", {"vote": "interested"}).status_code, 404)
        with patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = '{"topics":["Ocean farming"]}'
            with self.assertRaisesRegex(ValueError, "No usable articles"):
                services.explore_articles(client.return_value, db.settings(), set())
            prompt = client.return_value.models.generate_content.call_args_list[0].kwargs["contents"]
            self.assertIn("Ocean farming", prompt)

    def test_exploration_failure_still_publishes_regular_edition(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '1' WHERE key = 'exploration_enabled'")
        item = [{"title": "News", "url": "https://example.com/story", "description": ""}]
        response = '{"intro":"Hello","stories":[{"source_index":0,"category":"News","title":"Regular","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.fetch_feed", return_value=item), patch("app.services.genai.Client") as client, \
                patch("app.services.explore_articles", side_effect=ValueError("Unavailable")):
            client.return_value.models.generate_content.return_value.text = response
            self.assertIn("Exploration failed", services.generate())
        self.assertIn("Regular", self.client.get("/").text)

    def test_exploration_limits_failed_feed_requests(self):
        response = '{"topics":["Topic one","Topic two","Topic three","Topic four"]}'
        with patch("app.services.genai.Client") as client, patch("app.services.fetch_feed", side_effect=ValueError("Unavailable")) as fetch:
            client.return_value.models.generate_content.return_value.text = response
            with self.assertRaisesRegex(ValueError, "No usable articles"):
                services.explore_articles(client.return_value, db.settings(), set())
        self.assertEqual(fetch.call_count, 3)

    def insert_reader_edition(self):
        with db.connect() as conn:
            edition_id = conn.execute(
                "INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'The Daily', 'An introduction')"
            ).lastrowid
            conn.execute(
                """INSERT INTO articles
                   (edition_id, category, title, summary, why_it_matters, source_name, source_url, source_description)
                   VALUES (?, 'Science', 'Discovery', 'A finding', 'Its impact', 'News', 'https://example.com/a',
                   'Scientists report a finding in an initial study.')""", (edition_id,))
        return edition_id

    def test_locations_search_add_remove_and_validation(self):
        places = [{"name": "Antwerp, Belgium", "latitude": 51.22, "longitude": 4.4}]
        with patch("app.weather.search_locations", return_value=places):
            page = self.post("/admin/locations/search", {"query": "Antwerp"})
        self.assertIn("Antwerp, Belgium", page.text)
        self.assertEqual(self.post("/admin/locations", places[0]).status_code, 303)
        self.post("/admin/locations", {"name": "Brussels", "latitude": 50.85, "longitude": 4.35})
        duplicate = self.post("/admin/locations", places[0])
        self.assertIn("already", duplicate.headers["location"])
        for latitude in ("nan", "inf", "91", "bad"):
            result = self.post("/admin/locations", {"name": "Invalid", "latitude": latitude, "longitude": 4})
            self.assertIn("error=", result.headers["location"])
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0], 2)
        self.assertEqual(self.client.post("/admin/locations/1/delete", headers=self.origin).status_code, 401)
        self.post("/admin/locations/1/delete", {})
        self.assertNotIn("Antwerp, Belgium", self.client.get("/admin", auth=self.auth).text)
        with patch("app.weather.search_locations", side_effect=requests.Timeout()):
            result = self.post("/admin/locations/search", {"query": "Antwerp"})
        self.assertIn("error=", result.headers["location"])
        for index in range(9):
            self.post("/admin/locations", {"name": f"Place {index}", "latitude": index, "longitude": 5})
        result = self.post("/admin/locations", {"name": "Too many", "latitude": 20, "longitude": 5})
        self.assertIn("error=", result.headers["location"])
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0], 10)

    def test_weather_seven_day_shape_and_missing_data(self):
        daily = {"time": [f"2026-01-0{i}" for i in range(1, 8)], "weather_code": [0] * 7,
                 "temperature_2m_max": [12.4] * 7, "temperature_2m_min": [3.2] * 7,
                 "precipitation_probability_max": [20] * 7}
        hourly = {"time": [f"2026-01-01T{i:02}:00" for i in range(24)] + ["2026-01-02T00:00"],
                  "weather_code": [0] * 25, "temperature_2m": [6.4] * 25,
                  "precipitation_probability": [30] * 25}
        response = SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"daily": daily, "hourly": hourly, "timezone": "Europe/Brussels"})
        with patch("app.weather.requests.get", return_value=response) as get:
            forecast = weather.fetch_forecast({"latitude": 51, "longitude": 4})
            self.assertEqual(len(forecast["days"]), 7)
            self.assertEqual(forecast["days"][0], {"date": "2026-01-01", "condition": "Clear sky",
                                                 "high": 12, "low": 3, "rain": 20})
            self.assertEqual(len(forecast["hours"]), 24)
            self.assertEqual(forecast["hours"][0],
                             {"time": "00:00", "condition": "Clear sky", "temperature": 6, "rain": 30})
            self.assertEqual(forecast["hours"][-1]["time"], "23:00")
            self.assertIn("temperature_2m", get.call_args.kwargs["params"]["hourly"])
            self.assertEqual(get.call_args.kwargs["params"]["timezone"], "auto")
            daily["temperature_2m_max"][0] = None
            with self.assertRaisesRegex(ValueError, "missing temperatures"):
                weather.fetch_forecast({"latitude": 51, "longitude": 4})

    def test_hourly_forecast_partial_or_invalid_data_preserves_week(self):
        daily = {"time": [f"2026-01-0{i}" for i in range(1, 8)], "weather_code": [0] * 7,
                 "temperature_2m_max": [12] * 7, "temperature_2m_min": [3] * 7,
                 "precipitation_probability_max": [20] * 7}
        hourly = {"time": [f"2026-01-01T{i:02}:00" for i in range(24)],
                  "weather_code": [0] * 24, "temperature_2m": [6] * 24,
                  "precipitation_probability": [30] * 24}
        response = SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"daily": daily, "hourly": hourly, "timezone": "UTC"})
        with patch("app.weather.requests.get", return_value=response):
            hourly["temperature_2m"][0] = None
            hourly["precipitation_probability"][0] = None
            forecast = weather.fetch_forecast({"latitude": 51, "longitude": 4})
            self.assertIsNone(forecast["hours"][0]["temperature"])
            self.assertIsNone(forecast["hours"][0]["rain"])
            hourly["time"] = hourly["time"][:10]
            forecast = weather.fetch_forecast({"latitude": 51, "longitude": 4})
            self.assertEqual(forecast["hours"], [])
            self.assertEqual(len(forecast["days"]), 7)
            hourly["time"] = [f"2026-01-01T{i:02}:00" for i in range(24)]
            hourly["precipitation_probability"][1] = 120
            self.assertEqual(weather.fetch_forecast({"latitude": 51, "longitude": 4})["hours"], [])

    def test_hourly_forecast_accepts_daylight_saving_days(self):
        def samples(times):
            return {"time": [f"2026-03-29T{hour:02}:00" for hour in times],
                    "weather_code": [0] * len(times), "temperature_2m": [6] * len(times),
                    "precipitation_probability": [0] * len(times)}
        self.assertEqual(len(weather.hourly_forecast(samples([i for i in range(24) if i != 2]), "2026-03-29")), 23)
        self.assertEqual(len(weather.hourly_forecast(samples([0, 1, 2, 2] + list(range(3, 24))), "2026-03-29")), 25)
        with self.assertRaisesRegex(ValueError, "unordered"):
            weather.hourly_forecast(samples([0, 2, 1] + list(range(3, 24))), "2026-03-29")

    def test_weather_matrix_sun_times_and_chart(self):
        daily = {"time": [f"2026-01-0{i}" for i in range(1, 8)], "weather_code": [0] * 7,
                 "temperature_2m_max": [12.4] * 7, "temperature_2m_min": [3.2] * 7,
                 "precipitation_probability_max": [20] * 7,
                 "sunrise": [f"2026-01-0{i}T08:40" for i in range(1, 8)],
                 "sunset": [f"2026-01-0{i}T16:37" for i in range(1, 8)]}
        hourly = {"time": [f"2026-01-01T{i:02}:00" for i in range(24)], "weather_code": [3] * 24,
                  "temperature_2m": [i / 2 for i in range(24)], "precipitation_probability": [10] * 24,
                  "apparent_temperature": [5.4] * 24, "wind_speed_10m": [14] * 24,
                  "wind_direction_10m": [180] * 24, "precipitation": [0.25] * 24,
                  "sunshine_duration": [1800] * 24}
        response = SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"daily": daily, "hourly": hourly, "timezone": "Europe/Brussels"})
        with patch("app.weather.requests.get", return_value=response):
            forecast = weather.fetch_forecast({"latitude": 51, "longitude": 4})
        self.assertEqual((forecast["days"][0]["sunrise"], forecast["days"][0]["sunset"]), ("08:40", "16:37"))
        self.assertEqual(forecast["hours"][0], {"time": "00:00", "condition": "Overcast", "temperature": 0, "rain": 10,
                                                "feels_like": 5, "wind_kmh": 14, "wind_beaufort": 3,
                                                "wind_degrees": 180, "precipitation_mm": 0.2, "sun": 50})
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("INSERT INTO edition_weather VALUES (?, 1, 'Town', ?)", (edition_id, json.dumps(forecast)))
        page = self.client.get("/archive/2026-01-01").text
        for text in ("Sunrise 08:40", "Sunset 16:37", "Feels like", "Showers", "S 3", "0.2 mm", "50%",
                     'class="week-chart"', 'class="forecast-day weekend"', "Thu", "01-01"):
            self.assertIn(text, page)

    def test_hourly_snapshot_rendering_and_legacy_archive(self):
        edition_id = self.insert_reader_edition()
        days = [{"date": f"2026-01-0{i}", "condition": "Rain", "high": 10, "low": 3, "rain": 20}
                for i in range(1, 8)]
        hours = [{"time": f"{i:02}:00", "condition": "Rain", "temperature": i if i != 0 else None,
                  "rain": 30 if i != 0 else None} for i in range(24)]
        with db.connect() as conn:
            conn.execute("INSERT INTO edition_weather VALUES (?, 1, 'Town', ?)",
                         (edition_id, json.dumps({"timezone": "Europe/Brussels", "days": days, "hours": hours})))
            conn.execute("INSERT INTO edition_weather VALUES (?, 2, 'Legacy', ?)",
                         (edition_id, json.dumps({"timezone": "UTC", "days": days})))
        with patch("app.weather.requests.get", side_effect=AssertionError("Archives must not refresh")):
            page = self.client.get("/archive/2026-01-01").text
        self.assertEqual(page.count('class="forecast-hour"'), 24)
        self.assertEqual(page.count('class="forecast-day'), 14)
        self.assertIn("Hourly forecast · 2026-01-01", page)
        self.assertIn("23:00", page)
        self.assertIn("Temperature unavailable", page)
        self.assertIn("Rain chance unavailable", page)
        self.assertIn("Hourly forecast unavailable for this edition.", page)
        self.assertIn("Europe/Brussels", page)

    def test_front_page_sections_preserve_existing_stories_and_empty_sections(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            for category, title in (("Business", "Market report"), ("sport", "Match report"),
                                    ("local news", "City report"), ("Politics", "Council report")):
                conn.execute(
                    """INSERT INTO articles (edition_id, category, title, summary, why_it_matters, source_name, source_url)
                       VALUES (?, ?, ?, 'Summary', 'Impact', 'News', 'https://example.com/a')""",
                    (edition_id, category, title))
        page = self.client.get("/archive/2026-01-01").text
        self.assertEqual(page.count('data-story="a'), 3)
        self.assertIn("Front-page ranking unavailable", page)
        for heading, title in (("Local News", "City report"), ("Sports", "Match report"),
                               ("Politics", "Council report"), ("Finance", "Market report"),
                               ("Science", "Discovery")):
            self.assertIn(f">{heading}</a>", page)
            section = self.client.get("/archive/2026-01-01/sections", params={"section": heading})
            self.assertEqual(section.status_code, 200)
            self.assertIn(f">{heading}</h2>", section.text)
            self.assertIn(title, section.text)
            self.assertIn('href="/archive/2026-01-01"', section.text)
        self.assertIn('href="/archive/2026-01-01/sections?section=Local%20News"', page)
        self.assertEqual(self.client.get("/sections?section=Unknown").status_code, 404)
        with db.connect() as conn:
            conn.execute("DELETE FROM articles WHERE category = 'sport'")
        self.assertIn("No stories in this section in this edition.", self.client.get("/sections?section=Sports").text)

    def test_front_page_ranking_and_invalid_fallback(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        feed = [{"title": f"Source {i}", "url": f"https://example.com/{i}", "description": ""} for i in range(5)]
        stories = [{"source_index": i, "category": "News", "title": f"Story {i}", "summary": "Summary",
                    "why_it_matters": "Impact"} for i in range(5)]
        response = {"intro": "Intro", "stories": stories, "front_page": [4, 1, 3]}
        with patch("app.services.fetch_source", return_value=feed), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = json.dumps(response)
            self.assertNotIn("ranking unavailable", services.generate())
            prompt = client.return_value.models.generate_content.call_args_list[0].kwargs["contents"]
            self.assertIn("distinct news topics", prompt)
            page = self.client.get("/").text
            self.assertLess(page.index("Story 4"), page.index("Story 1"))
            self.assertLess(page.index("Story 1"), page.index("Story 3"))
            self.assertNotIn("Story 0", page)
            self.assertNotIn("Story 2", page)
            self.assertNotIn("ranking unavailable", page)
            with db.connect() as conn:
                date = conn.execute("SELECT date FROM editions").fetchone()[0]
            archive = self.client.get(f"/archive/{date}").text
            self.assertLess(archive.index("Story 4"), archive.index("Story 1"))
            self.assertNotIn("Story 2", archive)
            section = self.client.get("/sections?section=News").text
            self.assertIn("Story 0", section)
            self.assertIn("Story 2", section)
            response["front_page"] = [4, 4, 99]
            client.return_value.models.generate_content.return_value.text = json.dumps(response)
            self.assertIn("ranking unavailable", services.generate())
            page = self.client.get("/").text
            self.assertIn("Front-page ranking unavailable", page)
            self.assertIn("Story 0", page)
            self.assertNotIn("Story 4", page)
            response["front_page"] = [4, 1]
            client.return_value.models.generate_content.return_value.text = json.dumps(response)
            self.assertIn("ranking unavailable", services.generate())
            response["stories"] = stories[:2]
            response["front_page"] = [1, 0]
            client.return_value.models.generate_content.return_value.text = json.dumps(response)
            self.assertNotIn("ranking unavailable", services.generate())
            self.assertEqual(self.client.get("/").text.count('data-story="a'), 2)

    def test_reader_vote_redirects_to_original_edition(self):
        edition_id = self.insert_reader_edition()
        with db.connect() as conn:
            conn.execute("""INSERT INTO exploration_articles
                (edition_id, topic, title, summary, why_it_matters, source_url, feed_name, feed_url)
                VALUES (?, 'Forests', 'Trees', 'Summary', 'Impact', 'https://example.com/explore',
                        'Google News: Forests', 'https://news.google.com/rss/search?q=forests')""", (edition_id,))
        page = self.client.get("/archive/2026-01-01").text
        self.assertIn('action="/admin/exploration/1/feedback#section-explore"', page)
        self.assertIn("Admin sign-in required.", page)
        self.assertNotIn("Forests", page)
        response = self.post("/admin/exploration/1/feedback", {"vote": "interested", "return_to_edition": "1"})
        self.assertTrue(response.headers["location"].startswith("/archive/2026-01-01?"))
        self.assertIn("Feedback: interesting", self.client.get(response.headers["location"]).text)
        self.assertIn("Forests", db.settings()["interests"])
        self.post("/admin/exploration/1/feedback", {"vote": "not_interested", "return_to_edition": "1"})
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT interested FROM exploration_feedback").fetchone()[0], 1)

    def test_weather_icons_for_saved_forecasts_and_unknown_conditions(self):
        edition_id = self.insert_reader_edition()
        days = [{"date": f"2026-01-0{i}", "condition": condition, "high": 10, "low": 3, "rain": 20}
                for i, condition in enumerate(("Clear sky", "Partly cloudy", "Overcast", "Rain",
                                               "Snow", "Thunderstorms", "Unknown"), 1)]
        with db.connect() as conn:
            conn.execute("INSERT INTO edition_weather VALUES (?, 1, 'Town', ?)",
                         (edition_id, json.dumps({"timezone": "UTC", "days": days})))
        page = self.client.get("/archive/2026-01-01").text
        for icon in ("☀️", "🌤️", "☁️", "🌧️", "🌨️", "⛈️", "🌡️"):
            self.assertIn(icon, page)
        self.assertEqual(page.count('class="weather-icon'), 8)
        self.assertIn("Unknown", page)

    def test_generation_preserves_weather_snapshots_and_images(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        self.post("/admin/locations", {"name": "Antwerp", "latitude": 51, "longitude": 4})
        self.post("/admin/locations", {"name": "Brussels", "latitude": 50, "longitude": 4})
        self.post("/admin/locations", {"name": "Antwerp", "latitude": 52, "longitude": 4})
        feed = [{"title": "Original", "url": "https://example.com/a", "description": "Original details",
                 "image_url": "https://example.com/photo.jpg"}]
        result = '{"intro":"Welcome","stories":[{"source_index":0,"category":"Science","title":"Discovery","summary":"Summary","why_it_matters":"Impact"}]}'
        forecast = {"timezone": "Europe/Brussels", "days": [
            {"date": f"2026-01-0{i}", "condition": "Rain", "high": 10, "low": 3, "rain": 20}
            for i in range(1, 8)]}
        with patch("app.services.fetch_source", return_value=feed), patch("app.services.genai.Client") as client, \
                patch("app.weather.fetch_forecast", side_effect=[forecast, requests.Timeout(), forecast]):
            client.return_value.models.generate_content.return_value.text = result
            self.assertIn("Weather unavailable for: Brussels", services.generate())
            prompt = client.return_value.models.generate_content.call_args_list[0].kwargs["contents"]
            self.assertIn("Antwerp", prompt)
            self.assertIn("Brussels", prompt)
        page = self.client.get("/")
        self.assertIn("https://example.com/photo.jpg", page.text)
        self.assertIn("Weather unavailable for this edition.", page.text)
        self.assertEqual(page.text.count('class="forecast-day'), 14)
        self.assertIn("Expand", page.text)
        self.assertNotIn("Topics and interests", page.text)
        self.post("/admin/locations/1/delete", {})
        with patch("app.weather.fetch_forecast", side_effect=AssertionError("Reader must not refresh old weather")):
            self.assertIn("Antwerp", self.client.get("/").text)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT source_description FROM articles").fetchone()[0], "Original details")
            conn.execute("DELETE FROM editions")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM edition_weather").fetchone()[0], 0)

    def test_feed_images_reject_unsafe_urls_and_find_media(self):
        self.assertEqual(services.source_image({"media_thumbnail": [{"url": "/photo.jpg"}]}, "https://example.com/rss"),
                         "https://example.com/photo.jpg")
        self.assertEqual(services.source_image({"summary": '<img src="javascript:alert(1)">'}, "https://example.com"), "")
        self.assertEqual(services.source_image({"summary": '<img src="https://example.com/photo.jpg">'},
                                              "https://example.com"), "https://example.com/photo.jpg")
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([
            b'<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>News</title>'
            b'<item><title>A report</title><link>https://example.com/story</link>'
            b'<description>Source detail</description><media:thumbnail url="https://example.com/photo.jpg"/>'
            b'</item></channel></rss>'
        ])
        with patch("app.services.requests.get", return_value=response):
            items = services.fetch_feed("https://example.com/rss", 5)
        self.assertEqual(items[0]["image_url"], "https://example.com/photo.jpg")
        self.assertEqual(items[0]["description"], "Source detail")

    def test_translation_is_cached_and_restores_original_data(self):
        edition_id = self.insert_reader_edition()
        translated = {"intro": "Introductie", "stories": [
            {"key": "a1", "title": "Ontdekking", "summary": "Een bevinding", "why_it_matters": "De impact"}]}
        url = f"/reader/{edition_id}/translate/nl"
        self.assertEqual(self.client.post(url).status_code, 403)
        with patch("app.reader.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = json.dumps(translated)
            response = self.client.post(url, headers=self.origin)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), translated)
            self.assertEqual(self.client.post(url, headers=self.origin).json(), translated)
            self.assertEqual(client.return_value.models.generate_content.call_count, 1)
        self.assertIn("Discovery", self.client.get("/archive/2026-01-01").text)
        self.assertEqual(self.client.post(f"/reader/{edition_id}/translate/invalid", headers=self.origin).status_code, 400)
        with db.connect() as conn:
            conn.execute("UPDATE editions SET created_at = 'new-version' WHERE id = ?", (edition_id,))
        self.assertEqual(self.client.post(url + "?version=old-version", headers=self.origin).status_code, 400)

    def test_expand_returns_saved_source_not_legacy_ai_cache(self):
        edition_id = self.insert_reader_edition()
        url = f"/reader/{edition_id}/expand/a1?language=nl"
        with db.connect() as conn:
            conn.execute("UPDATE articles SET source_text = ? WHERE edition_id = ?", ("Original\n\nFull article.", edition_id))
            conn.execute("INSERT INTO reader_content VALUES (?, 'expand:a1:nl', ?)", (edition_id, '{"text":"AI text"}'))
        with patch("app.reader.genai.Client") as client:
            response = self.client.post(url, headers=self.origin)
            self.assertEqual(response.json(), {"text": "Original\n\nFull article."})
            client.assert_not_called()
        self.assertEqual(self.client.post(url + "&version=old", headers=self.origin).status_code, 400)
        self.assertEqual(self.client.post(f"/reader/{edition_id}/expand/a999", headers=self.origin).status_code, 400)
        with db.connect() as conn:
            conn.execute("DELETE FROM editions")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reader_content").fetchone()[0], 0)
        self.assertEqual(self.client.post(url, headers=self.origin).status_code, 400)

    def test_unavailable_expansion_does_not_use_ai_or_fetch(self):
        edition_id = self.insert_reader_edition()
        page = self.client.get("/archive/2026-01-01").text
        self.assertIn('data-story="a1" data-source-available="false"', page)
        self.assertIn("Source text unavailable for this edition; use the source link.", page)
        self.assertIn('aria-controls="expanded-a1" disabled', page)
        with patch("app.reader.genai.Client") as client:
            result = self.client.post(f"/reader/{edition_id}/expand/a1", headers=self.origin)
            self.assertEqual(result.status_code, 400)
            self.assertIn("unavailable", result.text)
            client.assert_not_called()
        self.source_text_mock.assert_not_called()

    def test_article_extraction_and_failure(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.url = "https://example.com/story"
        response.headers = {"Content-Type": "text/html"}
        response.encoding = "utf-8"
        response.iter_content.return_value = iter([b'<nav>Menu</nav><article><h2>Heading</h2>'
                                                   b'<p>First <b>paragraph</b>.</p><aside>Ads</aside>'
                                                   b'<script>bad()</script><p>Second paragraph.</p></article>'])
        with patch("app.services.requests.get", return_value=response):
            text = self.real_fetch_article_text("https://example.com/story")
        self.assertEqual(text, "Heading\n\nFirst paragraph.\n\nSecond paragraph.")
        response.iter_content.return_value = iter([
            b'<script type="application/ld+json">{"@graph":[{"articleBody":"Full structured body."}]}</script>'])
        with patch("app.services.requests.get", return_value=response):
            self.assertEqual(self.real_fetch_article_text("https://example.com/story"), "Full structured body.")
        with patch("app.services.fetch_article_text", side_effect=requests.ConnectionError("offline")):
            item = {"url": "https://example.com/story"}
            services.cache_selected_text([item])
            self.assertEqual(item["source_text"], "")

    def test_feed_body_fallback_is_saved_with_provenance_without_sending_it_to_gemini(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([
            b'<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
            b'<item><title>News</title><link>https://example.com/story</link><description>Summary only</description>'
            b'<content:encoded><![CDATA[<p>First unique feed paragraph.</p><p>Second paragraph.</p>]]></content:encoded>'
            b'</item></channel></rss>'])
        result = '{"intro":"Intro","stories":[{"source_index":0,"category":"Sports","title":"Story","summary":"Summary","why_it_matters":"Impact"}]}'
        with patch("app.services.requests.get", return_value=response), \
                patch("app.services.fetch_article_text", side_effect=requests.Timeout("offline")), \
                patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = result
            services.generate_section("Sports", "2026-01-01")
            prompt = client.return_value.models.generate_content.call_args.kwargs["contents"]
            self.assertNotIn("First unique feed paragraph", prompt)
            self.assertIn("Summary only", prompt)
        with db.connect() as conn:
            story = conn.execute("SELECT id, edition_id, source_text, source_text_origin FROM articles").fetchone()
            self.assertEqual(story["source_text"], "First unique feed paragraph.\n\nSecond paragraph.")
            self.assertEqual(story["source_text_origin"], "feed")
        page = self.client.get("/archive/2026-01-01/sections?section=Sports").text
        self.assertIn("Text supplied by the source feed", page)
        expanded = self.client.post(f"/reader/{story['edition_id']}/expand/a{story['id']}", headers=self.origin)
        self.assertEqual(expanded.json(), {"text": story["source_text"]})

    def test_feed_fallback_uses_only_inline_content_and_page_text_takes_precedence(self):
        self.assertEqual(services.feed_article_text({"summary": "Only a summary"}), "")
        self.assertEqual(services.feed_article_text({"content": [{"src": "https://example.com/body",
                                                                  "type": "text/html", "value": "Not inline"}]}), "")
        self.assertEqual(services.feed_article_text({"content": [{"type": "text/plain", "value": "One\nTwo"}]}),
                         "One\n\nTwo")
        self.assertEqual(services.feed_article_text({"content": [{"type": "text/html",
            "value": "<p>Body</p><script>hidden</script><p>More</p>"}]}), "Body\n\nMore")
        items = [{"url": "https://example.com/story", "feed_text": "First feed"},
                 {"url": "https://example.com/story", "feed_text": "Second feed"}]
        with patch("app.services.fetch_article_text", side_effect=requests.Timeout()) as fetch:
            services.cache_selected_text(items)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual([(item["source_text"], item["source_text_origin"]) for item in items],
                         [("First feed", "feed"), ("Second feed", "feed")])
        with patch("app.services.fetch_article_text", return_value="Publisher page"):
            services.cache_selected_text(items)
        self.assertEqual([(item["source_text"], item["source_text_origin"]) for item in items],
                         [("Publisher page", "page"), ("Publisher page", "page")])

    def test_extracts_primary_article_without_related_or_hidden_content(self):
        html = """<html><body>
        <article><h2>Related story</h2><p>Unrelated facts.</p></article>
        <article><h1>Main headline</h1><p>First <b>real</b> paragraph.</p>
        <div hidden><p>Hidden promotion.</p></div><div aria-hidden="true">Hidden controls</div>
        <div role="navigation">Links</div><article><h2>Embedded related story</h2><p>Not the article.</p></article>
        <p>Final paragraph.</p></article></body></html>"""
        self.assertEqual(services.extract_article_text(html, "https://example.com/story"),
                         "Main headline\n\nFirst real paragraph.\n\nFinal paragraph.")
        html = ('<article><h1>Main headline</h1><p>Main report.</p></article>'
                '<article><div itemprop="articleBody"><p>Related report.</p></div></article>')
        self.assertEqual(services.extract_article_text(html, "https://example.com/story"),
                         "Main headline\n\nMain report.")

    def test_extraction_selects_semantic_or_matching_structured_article(self):
        body = """<main><div itemprop="articleBody"><p>Body first.</p><p>Body second.</p></div>
                  <article><h2>Related</h2><p>Unrelated.</p></article></main>"""
        self.assertEqual(services.extract_article_text(body, "https://example.com/story"), "Body first.\n\nBody second.")
        data = {"@graph": [
            {"@type": "NewsArticle", "url": "https://example.com/other", "articleBody": "Wrong story."},
            {"@type": "NewsArticle", "mainEntityOfPage": {"@id": "https://example.com/story#page"},
             "articleBody": "Correct story."}]}
        html = '<script type="application/ld+json">' + json.dumps(data) + '</script>'
        self.assertEqual(services.extract_article_text(html, "https://example.com/story"), "Correct story.")
        self.assertEqual(services.extract_article_text("<main><p>One.</p><p>Two.</p></main>",
                                                       "https://example.com/story"), "One.\n\nTwo.")

    def test_ambiguous_related_articles_are_not_presented_as_source(self):
        html = "<article><p>First story.</p></article><article><p>Second story.</p></article>"
        with self.assertRaisesRegex(ValueError, "unambiguous"):
            services.extract_article_text(html, "https://example.com/story")
        html = ('<script type="application/ld+json">'
                '{"url":"https://example.com/other","articleBody":"Other story."}</script>')
        with self.assertRaisesRegex(ValueError, "unambiguous"):
            services.extract_article_text(html, "https://example.com/story")

    def test_source_page_decodes_declared_charset_instead_of_http_default(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.url = "https://example.com/story"
        response.headers = {"Content-Type": "text/html"}
        response.encoding = "ISO-8859-1"
        response.iter_content.return_value = iter(['<meta charset="utf-8"><article><p>Nieuws uit België</p></article>'.encode()])
        with patch("app.services.requests.get", return_value=response):
            self.assertEqual(self.real_fetch_article_text(response.url), "Nieuws uit België")

    def test_incomplete_translation_and_regeneration_do_not_cache(self):
        edition_id = self.insert_reader_edition()
        url = f"/reader/{edition_id}/translate/nl"
        with patch("app.reader.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = '{"intro":"Intro","stories":[]}'
            response = self.client.post(url, headers=self.origin)
            self.assertEqual(response.status_code, 400)
            self.assertIn("incomplete", response.text)
        reader.last_request = 0

        def regenerate(**kwargs):
            with db.connect() as conn:
                conn.execute("UPDATE articles SET summary = 'New facts' WHERE edition_id = ?", (edition_id,))
            return SimpleNamespace(text='{"intro":"Intro","stories":[{"key":"a1","title":"T","summary":"S","why_it_matters":"W"}]}')

        with patch("app.reader.genai.Client") as client:
            client.return_value.models.generate_content.side_effect = regenerate
            response = self.client.post(url, headers=self.origin)
            self.assertEqual(response.status_code, 400)
            self.assertIn("changed", response.text)
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reader_content").fetchone()[0], 0)

    def test_reader_provider_failure_is_visible_and_throttled(self):
        edition_id = self.insert_reader_edition()
        with patch("app.reader.genai.Client") as client:
            client.return_value.models.generate_content.side_effect = errors.ServerError(503, {"error": {"message": "busy"}})
            response = self.client.post(f"/reader/{edition_id}/translate/nl", headers=self.origin)
            self.assertEqual(response.status_code, 503)
            self.assertIn("temporarily unavailable", response.text)
            self.assertFalse(reader.content_lock.locked())
            response = self.client.post(f"/reader/{edition_id}/translate/nl", headers=self.origin)
            self.assertEqual(response.status_code, 400)
            self.assertIn("five seconds", response.text)
            self.assertEqual(client.return_value.models.generate_content.call_count, 1)

    def test_preferred_language_setting(self):
        self.assertEqual(db.settings()["preferred_language"], "nl")
        self.assertIn('<option value="nl" selected>', self.client.get("/admin", auth=self.auth).text)
        base = {"title": "T", "interests": "i", "tone": "t", "model": "m", "articles_per_feed": "5", "schedule": "07:00"}
        self.assertEqual(self.post("/admin/settings", {**base, "preferred_language": "xx"}).status_code, 303)
        self.assertEqual(db.settings()["preferred_language"], "nl")
        self.post("/admin/settings", {**base, "preferred_language": "de"})
        self.assertEqual(db.settings()["preferred_language"], "de")

    def test_dutch_articles_stay_dutch_and_come_first(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        feed = [{"title": f"S{i}", "url": f"https://example.com/{i}", "description": ""} for i in range(3)]
        stories = [{"source_index": i, "category": "News", "title": title, "summary": "x", "why_it_matters": "y",
                    "language": lang} for i, (title, lang) in enumerate((("English one", "en"), ("Nederlands twee", "nl"), ("Nederlands drie", "nl")))]
        response = {"intro": "Intro", "stories": stories, "front_page": [0, 1, 2]}
        with patch("app.services.fetch_source", return_value=feed), patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.return_value.text = json.dumps(response)
            services.generate()
            prompt = client.return_value.models.generate_content.call_args_list[0].kwargs["contents"]
        self.assertIn("never translate a Dutch article", prompt)
        page = self.client.get("/").text
        self.assertLess(page.index("Nederlands twee"), page.index("English one"))
        with db.connect() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT language FROM articles ORDER BY id")], ["nl", "nl", "en"])
            self.assertEqual([r[0] for r in conn.execute("SELECT title FROM articles WHERE front_rank IS NOT NULL ORDER BY front_rank")][-1], "English one")

    def test_empty_sections_are_filled_from_recommended_feeds_and_search(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        self.post("/admin/locations", {"name": "Utrecht, Netherlands", "latitude": 52, "longitude": 5})
        self.fill.stop()
        main = [{"title": "S", "url": "https://example.com/main", "description": ""}]
        found = [{"title": "Sport nieuws", "url": "https://example.com/sport", "description": "d"}]
        fed = {"intro": "Hi", "stories": [{"source_index": 0, "category": "Science", "title": "Lokaal", "summary": "x",
                                            "why_it_matters": "y", "language": "nl"}]}
        fill = {"intro": "", "stories": [{"source_index": 0, "category": "whatever", "title": "Voetbal", "summary": "x",
                                           "why_it_matters": "y", "language": "nl"}]}
        suggestions = {"sources": [{"name": "Sportsite", "url": "https://sport.example/feed", "kind": "feed", "reason": "r"}]}

        def generate_content(**kwargs):
            prompt = kwargs["contents"]
            if prompt.startswith("Recommend"):
                return SimpleNamespace(text=json.dumps(suggestions if "Sports" in prompt else {"sources": []}))
            if "'Sports'" in prompt:
                return SimpleNamespace(text=json.dumps(fill))
            if "newspaper section" in prompt:
                return SimpleNamespace(text='{"intro":"","stories":[]}')
            return SimpleNamespace(text=json.dumps(fed))

        def fetch(url, limit):
            if url.startswith("https://example.com/rss") or url == "https://example.com/rss":
                return main
            if "sport.example" in url:
                return found
            return []

        with patch("app.services.fetch_source", side_effect=lambda url, kind, limit: fetch(url, limit)), patch("app.services.fetch_feed", side_effect=fetch) as feeds, \
                patch("app.services.genai.Client") as client:
            client.return_value.models.generate_content.side_effect = generate_content
            self.assertIn("2 stories", services.generate())
        with db.connect() as conn:
            cached_urls = [row["url"] for row in conn.execute("SELECT url FROM source_cache")]
        self.assertTrue(any("sport.example" in url for url in cached_urls))
        sports = self.client.get("/sections?section=Sports").text
        self.assertIn("Voetbal", sports)


if __name__ == "__main__":
    unittest.main()
