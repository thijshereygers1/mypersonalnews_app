import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, services
from app.main import app


class NewsletterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_path = db.DB_PATH
        db.DB_PATH = Path(self.directory.name) / "newsletter.db"
        self.env = patch.dict(os.environ, {"ADMIN_PASSWORD": "test-password", "GEMINI_API_KEY": "test-key"})
        self.env.start()
        self.client = TestClient(app)
        self.client.__enter__()
        self.auth = ("admin", "test-password")
        self.origin = {"Origin": "http://testserver"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.env.stop()
        db.DB_PATH = self.old_path
        self.directory.cleanup()

    def post(self, url, data):
        return self.client.post(url, data=data, auth=self.auth, headers=self.origin, follow_redirects=False)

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
        original_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_path
            db.initialize()
            with db.connect() as conn:
                row = conn.execute("SELECT name, kind FROM feeds").fetchone()
                self.assertEqual((row["name"], row["kind"]), ("Existing", "feed"))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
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
        result = self.post("/admin/settings", {"title": "Brief", "model": "gemini", "interests": "science", "tone": "short", "articles_per_feed": "5", "schedule": "14:30"})
        self.assertEqual(result.status_code, 303)
        self.assertEqual(db.settings()["schedule"], "14:30")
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

    def test_generation_reports_actionable_feed_errors(self):
        with self.assertRaisesRegex(services.GenerationError, "No feeds are enabled"):
            services.generate()

        self.post("/admin/feeds", {"name": "Empty feed", "url": "https://example.com/rss", "enabled": "on"})
        with patch("app.services.fetch_feed", return_value=[]):
            with self.assertRaisesRegex(services.GenerationError, "Empty feed"):
                services.generate()

        self.assertTrue(services.lock.acquire(blocking=False))
        try:
            with patch("app.services.generate", side_effect=services.GenerationError("Check feed previews.")):
                services.run_generation()
            self.assertEqual(services.status["message"], "Check feed previews.")
            self.assertFalse(services.status["running"])
        finally:
            services.status.update(running=False, message="")
            if services.lock.locked():
                services.lock.release()


if __name__ == "__main__":
    unittest.main()
