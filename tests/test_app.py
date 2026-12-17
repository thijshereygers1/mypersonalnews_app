import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.genai import errors
import requests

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
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '0' WHERE key = 'exploration_enabled'")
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
            conn.execute("CREATE TABLE editions (id INTEGER PRIMARY KEY, date TEXT NOT NULL UNIQUE, title TEXT NOT NULL, intro TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("INSERT INTO editions (date, title, intro) VALUES ('2026-01-01', 'Previous edition', 'Intro')")
            conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE, category TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, why_it_matters TEXT NOT NULL, source_name TEXT NOT NULL, source_url TEXT NOT NULL)")
            conn.execute("INSERT INTO articles VALUES (1, 1, 'Science', 'Old story', 'Summary', 'Impact', 'News', 'https://example.com/story')")
        original_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_path
            db.initialize()
            with db.connect() as conn:
                row = conn.execute("SELECT name, kind FROM feeds").fetchone()
                self.assertEqual((row["name"], row["kind"]), ("Existing", "feed"))
                self.assertEqual(conn.execute("SELECT title FROM articles").fetchone()[0], "Old story")
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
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
        self.assertEqual(db.settings()["schedule"], "14:30")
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
            self.assertTrue(services.lock.acquire(blocking=False))
            services.status["running"] = True
            services.run_generation()
        self.assertIn("temporarily unavailable or busy", services.status["message"])
        self.assertFalse(services.status["running"])
        self.assertFalse(services.lock.locked())
        self.assertIn("Keep this edition", self.client.get("/").text)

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
            self.assertTrue(services.lock.acquire(blocking=False))
            services.status["running"] = True
            services.run_generation()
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

    def test_exploration_generation_and_profile_feedback(self):
        self.post("/admin/feeds", {"name": "News", "url": "https://example.com/rss", "enabled": "on"})
        with db.connect() as conn:
            conn.execute("UPDATE settings SET value = '1' WHERE key = 'exploration_enabled'")
            conn.execute("UPDATE settings SET value = 'Science' WHERE key = 'interests'")
            conn.execute("INSERT INTO exploration_feedback VALUES (?, ?, 0)", ("https://old.example/article", "Old topic"))
        regular = [{"title": "Science story", "url": "https://example.com/science", "description": "Science news"}]
        discovery = [{"title": "City gardening", "url": "https://news.google.com/articles/garden", "description": "A garden"}]
        responses = [
            SimpleNamespace(text='{"intro":"Hello","stories":[{"source_index":0,"category":"Science","title":"Science story","summary":"Summary","why_it_matters":"Impact"}]}'),
            SimpleNamespace(text='{"topics":["Science","Old topic","Urban gardening","Urban gardening"]}'),
            SimpleNamespace(text='{"intro":"Explore","stories":[{"source_index":0,"category":"Gardening","title":"City gardening","summary":"Plants in cities","why_it_matters":"More green space"},{"source_index":9,"category":"Bad","title":"Invalid","summary":"No","why_it_matters":"No"}]}'),
        ]
        with patch("app.services.genai.Client") as client, patch("app.services.fetch_feed", side_effect=[regular, discovery]) as fetch:
            client.return_value.models.generate_content.side_effect = responses
            result = services.generate()
        self.assertNotIn("Exploration failed", result)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(fetch.call_args_list[1].args[0].startswith("https://news.google.com/rss/search?"))
        self.assertIn("Urban gardening", self.client.get("/").text)
        self.assertIn("City gardening", self.client.get("/").text)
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
        self.assertEqual(self.post("/admin/exploration/1/follow", {}).status_code, 303)
        self.assertEqual(self.post("/admin/exploration/1/follow", {}).status_code, 303)
        with db.connect() as conn:
            followed = conn.execute("SELECT * FROM feeds WHERE name = 'Google News: Urban gardening'").fetchall()
            self.assertEqual(len(followed), 1)
            self.assertEqual(followed[0]["kind"], "feed")
            self.assertEqual(followed[0]["enabled"], 1)
        self.assertIn("Topic feed already added", self.client.get("/").text)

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
            prompt = client.return_value.models.generate_content.call_args.kwargs["contents"]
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


if __name__ == "__main__":
    unittest.main()
