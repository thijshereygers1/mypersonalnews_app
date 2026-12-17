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
    "model": "gemini-2.0-flash",
    "articles_per_feed": "10",
    "schedule": "07:00",
    "gemini_api_key": "",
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
                enabled INTEGER NOT NULL DEFAULT 1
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
        """)
        conn.executemany("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", DEFAULTS.items())
        conn.execute("PRAGMA user_version = 1")


def settings():
    with connect() as conn:
        return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}
