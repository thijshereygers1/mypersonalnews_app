"""SQLite persistence for settings, feeds and published editions."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.environ.get("DATABASE_PATH", "/data/newsletter.db"))
DEFAULTS = {
    "title": "Daily Newsletter",
    "interests": "Local News, Sports, Politics, Finance, Technology, science and world news",
    "tone": "Clear and concise",
    "model": "gemini-2.5-flash",
    "articles_per_feed": "10",
    "schedule": "07:00",
    "gemini_api_key": "",
    "exploration_enabled": "1",
    "preferred_language": "nl",
}
FALLBACK_LANGUAGE = "en"
SECTION_ALIASES = {
    "local": "Local News", "local news": "Local News",
    "sport": "Sports", "sports": "Sports",
    "politics": "Politics", "political": "Politics",
    "finance": "Finance", "financial": "Finance", "business": "Finance",
}


def canonical_section(category):
    category = category.strip() or "Other News"
    return SECTION_ALIASES.get(category.casefold(), category)


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize():
    with connect() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS feeds (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1, kind TEXT NOT NULL DEFAULT 'feed'
            );
            CREATE TABLE IF NOT EXISTS editions (
                id INTEGER PRIMARY KEY, date TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL, intro TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY, edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
                category TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
                why_it_matters TEXT NOT NULL, source_name TEXT NOT NULL, source_url TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exploration_articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT, edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
                topic TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
                why_it_matters TEXT NOT NULL, source_url TEXT NOT NULL,
                feed_name TEXT NOT NULL, feed_url TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exploration_feedback (
                source_url TEXT PRIMARY KEY, topic TEXT NOT NULL,
                interested INTEGER NOT NULL CHECK (interested IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS locations (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                latitude REAL NOT NULL, longitude REAL NOT NULL,
                UNIQUE(latitude, longitude)
            );
            CREATE TABLE IF NOT EXISTS edition_weather (
                edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
                location_id INTEGER NOT NULL,
                location_name TEXT NOT NULL, forecast TEXT NOT NULL,
                PRIMARY KEY (edition_id, location_id)
            );
            CREATE TABLE IF NOT EXISTS reader_content (
                edition_id INTEGER NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
                content_key TEXT NOT NULL, content TEXT NOT NULL,
                PRIMARY KEY (edition_id, content_key)
            );
            CREATE TABLE IF NOT EXISTS source_cache (
                url TEXT NOT NULL, kind TEXT NOT NULL, item_limit INTEGER NOT NULL,
                fetched_at TEXT NOT NULL, items TEXT NOT NULL,
                PRIMARY KEY (url, kind, item_limit)
            );
            CREATE TABLE IF NOT EXISTS source_articles (
                source_url TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                source_name TEXT NOT NULL DEFAULT '', feed_url TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT '',
                source_date TEXT NOT NULL DEFAULT '', first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                frontpage_score INTEGER NOT NULL DEFAULT 0 CHECK(frontpage_score BETWEEN 0 AND 100)
            );
            CREATE TABLE IF NOT EXISTS source_suggestions (
                url TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS generation_retry (
                id INTEGER PRIMARY KEY CHECK (id = 1), edition_date TEXT NOT NULL,
                next_at TEXT NOT NULL, attempts INTEGER NOT NULL, message TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS instruments (
                symbol TEXT PRIMARY KEY, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS price_cache (
                symbol TEXT PRIMARY KEY REFERENCES instruments(symbol) ON DELETE CASCADE,
                fetched_at TEXT NOT NULL, prices TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS generation_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, section TEXT NOT NULL DEFAULT '',
                edition_date TEXT NOT NULL, state TEXT NOT NULL, next_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS generation_checkpoints (
                job_id INTEGER NOT NULL REFERENCES generation_jobs(id) ON DELETE CASCADE,
                cache_key TEXT NOT NULL, content TEXT NOT NULL,
                PRIMARY KEY (job_id, cache_key)
            );
            CREATE TABLE IF NOT EXISTS section_schedules (
                section TEXT PRIMARY KEY, schedule TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS expansion_cache (
                cache_key TEXT PRIMARY KEY, created_at TEXT NOT NULL, content TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS digest_cache (
                cache_key TEXT PRIMARY KEY, created_at TEXT NOT NULL, content TEXT NOT NULL
            );
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(feeds)")}
        if "kind" not in columns:
            conn.execute("ALTER TABLE feeds ADD COLUMN kind TEXT NOT NULL DEFAULT 'feed'")
        for table in ("articles", "exploration_articles"):
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for column in ("image_url", "source_description", "source_date", "source_text", "source_text_origin"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            if "frontpage_score" not in columns:
                conn.execute(f"""ALTER TABLE {table} ADD COLUMN frontpage_score INTEGER NOT NULL DEFAULT 0
                                 CHECK(frontpage_score BETWEEN 0 AND 100)""")
        if "front_rank" not in {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}:
            conn.execute("ALTER TABLE articles ADD COLUMN front_rank INTEGER")
        if "language" not in {row["name"] for row in conn.execute("PRAGMA table_info(articles)")}:
            conn.execute("ALTER TABLE articles ADD COLUMN language TEXT NOT NULL DEFAULT ''")
        job_columns = {row["name"] for row in conn.execute("PRAGMA table_info(generation_jobs)")}
        for column in ("created_at", "started_at", "finished_at"):
            if column not in job_columns:
                conn.execute(f"ALTER TABLE generation_jobs ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        has_scheduled = "scheduled" in job_columns
        if not has_scheduled:
            conn.execute("ALTER TABLE generation_jobs ADD COLUMN scheduled INTEGER NOT NULL DEFAULT 0")
        if "active" not in {row["name"] for row in conn.execute("PRAGMA table_info(section_schedules)")}:
            conn.execute("ALTER TABLE section_schedules ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        conn.executemany("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", DEFAULTS.items())
        if version < 9 or (version == 9 and not has_scheduled):
            interests = conn.execute("SELECT value FROM settings WHERE key = 'interests'").fetchone()[0]
            schedules = conn.execute("SELECT section, active FROM section_schedules").fetchall()
            inactive = {canonical_section(row["section"]).casefold() for row in schedules if not row["active"]}
            topics = [part.strip() for part in interests.split(",")
                      if part.strip() and canonical_section(part).casefold() not in inactive]
            names = {canonical_section(name).casefold() for name in topics}
            for row in schedules:
                if row["active"] and canonical_section(row["section"]).casefold() not in names:
                    topics.append(row["section"])
                    names.add(canonical_section(row["section"]).casefold())
            conn.execute("UPDATE settings SET value = ? WHERE key = 'interests'", (", ".join(topics),))
            schedule = conn.execute("SELECT value FROM settings WHERE key = 'schedule'").fetchone()[0]
            existing = {canonical_section(row["section"]).casefold() for row in schedules}
            conn.executemany("INSERT OR IGNORE INTO section_schedules (section, schedule, enabled) VALUES (?, ?, 1)",
                             [(topic, schedule) for topic in topics if canonical_section(topic).casefold() not in existing])
        conn.execute("""INSERT INTO generation_jobs (section, edition_date, state, next_at, attempts, message)
                        SELECT '', edition_date, 'retry', next_at, attempts, message FROM generation_retry""")
        conn.execute("DELETE FROM generation_retry")
        if version < 11:
            conn.execute("""UPDATE articles SET frontpage_score = 101 - front_rank
                            WHERE front_rank BETWEEN 1 AND 3""")
            for row in conn.execute("SELECT * FROM source_cache"):
                _archive_sources(conn, json.loads(row["items"]), row["url"])
            for table, source in (("articles", "source_name"), ("exploration_articles", "feed_name")):
                for row in conn.execute(f"SELECT * FROM {table}"):
                    _archive_sources(conn, [{
                        "url": row["source_url"], "title": row["title"], "description": row["source_description"],
                        "source": row[source], "source_date": row["source_date"], "image_url": row["image_url"],
                    }], "")
                    conn.execute("UPDATE source_articles SET frontpage_score = MAX(frontpage_score, ?) WHERE source_url = ?",
                                 (row["frontpage_score"], row["source_url"]))
        conn.execute("PRAGMA user_version = 13")


def _archive_sources(conn, items, feed_url):
    now = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        """INSERT INTO source_articles
           (source_url, title, description, source_name, feed_url, image_url, language, source_date, first_seen, last_seen)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source_url) DO UPDATE SET title = excluded.title,
           description = CASE WHEN excluded.description != '' THEN excluded.description ELSE description END,
           source_name = CASE WHEN excluded.source_name != '' THEN excluded.source_name ELSE source_name END,
           feed_url = CASE WHEN excluded.feed_url != '' THEN excluded.feed_url ELSE feed_url END,
           image_url = CASE WHEN excluded.image_url != '' THEN excluded.image_url ELSE image_url END,
           language = CASE WHEN excluded.language != '' THEN excluded.language ELSE language END,
           source_date = CASE WHEN excluded.source_date != '' THEN excluded.source_date ELSE source_date END,
           last_seen = excluded.last_seen""",
        [(item["url"], item["title"], item.get("description", ""), item.get("source", ""), feed_url,
          item.get("image_url", ""), item.get("language", ""), item.get("source_date", ""), now, now)
         for item in items])


def archive_sources(items, feed_url=""):
    """Keep every fetched article independently of caches, jobs and edition replacement."""
    with connect() as conn:
        _archive_sources(conn, items, feed_url)


def settings():
    with connect() as conn:
        return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}
