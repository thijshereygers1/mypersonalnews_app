"""SQLite persistence for settings, feeds and published editions."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("DATABASE_PATH", "/data/newsletter.db"))
DEFAULTS = {
    "title": "Daily Newsletter",
    "interests": "Technology, science and world news",
    "tone": "Clear and concise",
    "model": "gemini-2.5-flash",
    "articles_per_feed": "10",
    "schedule": "07:00",
    "gemini_api_key": "",
    "exploration_enabled": "1",
}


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
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(feeds)")}
        if "kind" not in columns:
            conn.execute("ALTER TABLE feeds ADD COLUMN kind TEXT NOT NULL DEFAULT 'feed'")
        conn.executemany("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", DEFAULTS.items())
        conn.execute("PRAGMA user_version = 3")


def settings():
    with connect() as conn:
        return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}
