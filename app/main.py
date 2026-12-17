"""Web routes and scheduler for the self-hosted newsletter."""

import base64
import hmac
import json
import logging
import math
import os
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import db, finance, reader, services, weather

BASE = Path(__file__).parent
log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(BASE / "templates"))
scheduler = BackgroundScheduler(timezone="UTC")
TABLES = ("feeds", "settings", "editions", "articles", "exploration_articles", "exploration_feedback",
          "locations", "edition_weather", "reader_content", "instruments", "section_schedules", "source_articles")
COLUMNS = {
    "feeds": ("id", "name", "url", "kind", "enabled"),
    "settings": ("key", "value"),
    "editions": ("id", "date", "title", "intro", "created_at"),
    "articles": ("id", "edition_id", "category", "title", "summary", "why_it_matters", "source_name", "source_url", "image_url", "source_description", "source_text", "source_text_origin", "front_rank", "frontpage_score"),
    "exploration_articles": ("id", "edition_id", "topic", "title", "summary", "why_it_matters", "source_url", "feed_name", "feed_url", "image_url", "source_description", "source_text", "source_text_origin", "frontpage_score"),
    "source_articles": ("source_url", "title", "description", "source_name", "feed_url", "source_date", "frontpage_score", "first_seen", "last_seen"),
    "exploration_feedback": ("source_url", "topic", "interested"),
    "locations": ("id", "name", "latitude", "longitude"),
    "edition_weather": ("edition_id", "location_id", "location_name", "forecast"),
    "reader_content": ("edition_id", "content_key", "content"),
    "instruments": ("symbol", "name"),
    "section_schedules": ("section", "schedule", "enabled"),
}
SEARCH_QUERIES = {}
for name, columns in COLUMNS.items():
    condition = " OR ".join(f"CAST({col} AS TEXT) LIKE ?" for col in columns)
    if name == "settings":
        condition = f"key != 'gemini_api_key' AND ({condition})"
    SEARCH_QUERIES[name] = (
        f"SELECT COUNT(*) FROM {name} WHERE {condition}",
        f"SELECT * FROM {name} WHERE {condition} LIMIT 50 OFFSET ?",
    )

def newspaper_sections(articles):
    sections = {name: [] for name in services.available_sections()}
    for article in articles:
        category = article["category"].strip() or "Other News"
        name = services.canonical_section(category)
        sections.setdefault(name, []).append(article)
    return sections


def section_schedule_map(conn):
    saved = {services.canonical_section(row["section"]).casefold(): dict(row)
             for row in conn.execute("SELECT * FROM section_schedules")}
    return {section: saved[section.casefold()] for section in services.available_sections()
            if section.casefold() in saved}


def schedule_job():
    for job in scheduler.get_jobs():
        if job.id == "daily" or job.id.startswith("section:"):
            scheduler.remove_job(job.id)
    scheduler.add_job(services.dispatch_generation, "interval", seconds=10, id="dispatch", replace_existing=True)
    with db.connect() as conn:
        schedules = section_schedule_map(conn)
    for section in services.available_sections():
        job_id = "section:" + section
        saved = schedules.get(section)
        if saved and saved["enabled"]:
            hour, minute = map(int, saved["schedule"].split(":"))
            scheduler.add_job(services.start_scheduled_section, "cron", hour=hour, minute=minute,
                              args=[section], id=job_id, replace_existing=True)


@asynccontextmanager
async def lifespan(app):
    db.initialize()
    services.recover_generation()
    schedule_job()
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
app.mount("/images", StaticFiles(directory=str(BASE.parent / "images")), name="images")


@app.middleware("http")
async def protect_admin(request, call_next):
    if request.url.path == "/admin" or request.url.path.startswith("/admin/"):
        password = os.environ.get("ADMIN_PASSWORD", "")
        if not password:
            return Response("Set ADMIN_PASSWORD to enable the admin portal.", status_code=503)
        try:
            scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
            username, supplied = base64.b64decode(encoded, validate=True).decode("utf-8").split(":", 1)
        except (ValueError, UnicodeError):
            scheme, username, supplied = "", "", ""
        if (scheme.lower() != "basic"
                or not hmac.compare_digest(username.encode(), os.environ.get("ADMIN_USERNAME", "admin").encode())
                or not hmac.compare_digest(supplied.encode(), password.encode())):
            return Response("Authentication required", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Newsletter admin"'})
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin") or request.headers.get("referer", "")
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or parsed.netloc != request.headers.get("host"):
                return Response("Invalid request origin", status_code=403)
    response = await call_next(request)
    if request.url.path.startswith("/admin"):
        response.headers["Cache-Control"] = "no-store"
    return response


def render(request, name, **context):
    with db.connect() as conn:
        locations = conn.execute("SELECT * FROM locations ORDER BY id").fetchall()
        instruments = conn.execute("SELECT * FROM instruments ORDER BY symbol").fetchall()
        discovery_articles = conn.execute(
            """SELECT a.*, f.interested, EXISTS(SELECT 1 FROM feeds WHERE url = a.feed_url) AS followed
               FROM exploration_articles a LEFT JOIN exploration_feedback f ON a.source_url = f.source_url
               JOIN editions e ON e.id = a.edition_id ORDER BY e.date DESC, a.id DESC LIMIT 20"""
        ).fetchall() if name == "admin.html" else []
        section_counts = {services.canonical_section(row["category"]): row["total"] for row in conn.execute(
            """SELECT category, COUNT(*) AS total FROM articles
               WHERE edition_id = (SELECT id FROM editions ORDER BY date DESC LIMIT 1) GROUP BY category"""
        )} if name == "admin.html" else {}
        job_counts = dict(conn.execute("SELECT state, COUNT(*) FROM generation_jobs GROUP BY state")) if name == "admin.html" else {}
        schedules = section_schedule_map(conn) if name == "admin.html" else {}
    return templates.TemplateResponse(request=request, name=name, context={
        "config": db.settings(), "locations": locations, "instruments": instruments,
        "languages": reader.LANGUAGES, "discovery_articles": discovery_articles,
        "job_counts": job_counts, "section_counts": section_counts, "schedules": schedules,
        "standard_sections": services.available_sections(), **context})


def redirect(message, error=False, path="/admin"):
    from urllib.parse import urlencode
    return RedirectResponse(path + "?" + urlencode({"error" if error else "message": message}), status_code=303)


@app.get("/health")
def health():
    with db.connect() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/finance/history")
def finance_history(symbol: str, timeframe: str = "1y"):
    try:
        return {"symbol": symbol, "timeframe": timeframe, "prices": finance.history(symbol, timeframe)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except requests.RequestException as exc:
        log.warning("Market data unavailable for %s: %s", symbol, exc)
        raise HTTPException(503, "Market data is unavailable. Try again later.") from exc


def edition_page(request, day=None, section=None):
    with db.connect() as conn:
        conn.execute("BEGIN")
        edition = conn.execute("SELECT * FROM editions " + ("WHERE date = ?" if day else "ORDER BY date DESC LIMIT 1"), (day,) if day else ()).fetchone()
        if day and not edition:
            raise HTTPException(404, "Edition not found")
        articles = conn.execute("SELECT * FROM articles WHERE edition_id = ? ORDER BY id", (edition["id"],)).fetchall() if edition else []
        exploration = conn.execute(
            """SELECT a.*, f.interested, EXISTS(SELECT 1 FROM feeds WHERE url = a.feed_url) AS followed
               FROM exploration_articles a LEFT JOIN exploration_feedback f ON f.source_url = a.source_url
               WHERE a.edition_id = ? ORDER BY a.id""", (edition["id"],)
        ).fetchall() if edition else []
        dates = [row["date"] for row in conn.execute("SELECT date FROM editions ORDER BY date DESC")]
        forecasts = [{"name": row["location_name"], **weather.present(json.loads(row["forecast"]))} for row in conn.execute(
            "SELECT * FROM edition_weather WHERE edition_id = ? ORDER BY location_name",
            (edition["id"],))] if edition else []
    sections = newspaper_sections(articles)
    if section is not None and section not in sections:
        raise HTTPException(404, "Section not found")
    ranked = [article for article in articles if article["front_rank"] is not None]
    ranking_available = len(ranked) == min(3, len({article["source_url"] for article in articles})) and bool(ranked)
    front_stories = sorted(ranked, key=lambda article: article["front_rank"]) if ranking_available else articles[:3]
    return render(request, "edition.html", edition=edition, articles=articles, exploration=exploration,
                  dates=dates, forecasts=forecasts, languages=reader.LANGUAGES,
                  sections=sections, section=section, front_stories=front_stories,
                  ranking_available=ranking_available, archive_view=bool(day), weather_icon=weather.icon_for_condition)


@app.post("/reader/{edition_id}/{kind}/{value}")
def reader_content(request: Request, edition_id: int, kind: str, value: str,
                   language: str = "original", version: str = ""):
    origin = urlparse(request.headers.get("origin", ""))
    if origin.scheme not in ("http", "https") or origin.netloc != request.headers.get("host"):
        raise HTTPException(403, "Invalid request origin")
    try:
        return JSONResponse(reader.content(edition_id, kind, value, language, version),
                            headers={"Cache-Control": "no-store"})
    except reader.ReaderError as exc:
        raise HTTPException(400, str(exc)) from exc
    except services.GenerationError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception:
        log.exception("Reader content generation failed")
        raise HTTPException(502, "Could not generate reader content. Try again later; the original article is unchanged.")


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return edition_page(request)


@app.get("/sections", response_class=HTMLResponse)
def section_page(request: Request, section: str):
    return edition_page(request, section=section)


@app.get("/archive", response_class=HTMLResponse)
def archive(request: Request, q: str = ""):
    with db.connect() as conn:
        editions = conn.execute(
            """SELECT * FROM editions e WHERE e.date LIKE ? OR e.title LIKE ? OR e.intro LIKE ?
               OR EXISTS (SELECT 1 FROM articles a WHERE a.edition_id = e.id AND
                  (a.title LIKE ? OR a.category LIKE ? OR a.summary LIKE ?))
               ORDER BY e.date DESC""", tuple([f"%{q}%"] * 6),
        ).fetchall()
    return render(request, "archive.html", editions=editions, q=q)


@app.get("/archive/{day}", response_class=HTMLResponse)
def archive_day(request: Request, day: str):
    try:
        date.fromisoformat(day)
    except ValueError:
        raise HTTPException(404, "Edition not found")
    return edition_page(request, day)


@app.get("/archive/{day}/sections", response_class=HTMLResponse)
def archive_section(request: Request, day: str, section: str):
    try:
        date.fromisoformat(day)
    except ValueError:
        raise HTTPException(404, "Edition not found")
    return edition_page(request, day, section)


def admin_page(request: Request, **context):
    with db.connect() as conn:
        feeds = conn.execute("SELECT * FROM feeds ORDER BY id").fetchall()
        discovered = conn.execute("""SELECT s.*, EXISTS(SELECT 1 FROM feeds f WHERE f.url = s.url) AS added
                                   FROM source_suggestions s ORDER BY rowid""").fetchall()
        schedules = section_schedule_map(conn)
    return render(request, "admin.html", feeds=feeds, status=services.status,
                  key_from_env=bool(os.environ.get("GEMINI_API_KEY")),
                  schedules=schedules, standard_sections=services.available_sections(),
                  **{"discovered": discovered, **context})


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    return admin_page(request)


@app.get("/admin/jobs", response_class=HTMLResponse)
def job_overview(request: Request):
    with db.connect() as conn:
        queued = conn.execute("""SELECT * FROM generation_jobs WHERE state IN ('queued', 'running', 'retry')
                                 ORDER BY id""").fetchall()
        history = conn.execute("""SELECT * FROM generation_jobs WHERE state NOT IN ('queued', 'running', 'retry')
                                  ORDER BY id DESC LIMIT 100""").fetchall()
    return render(request, "jobs.html", queued=queued, history=history)


@app.post("/admin/locations/search", response_class=HTMLResponse)
async def search_locations(request: Request):
    form = await request.form()
    query = str(form.get("query", "")).strip()
    if not 2 <= len(query) <= 100:
        return redirect("Enter a location name between 2 and 100 characters.", True)
    try:
        matches = await run_in_threadpool(weather.search_locations, query)
    except (requests.RequestException, ValueError, KeyError, TypeError):
        log.exception("Location lookup failed")
        return redirect("Location lookup is unavailable. Please try again later.", True)
    return admin_page(request, location_matches=matches)


@app.post("/admin/instruments/search", response_class=HTMLResponse)
async def search_instruments(request: Request):
    form = await request.form()
    query = str(form.get("query", "")).strip()
    if not 2 <= len(query) <= 100:
        return admin_page(request, instrument_query=query, instrument_error="Enter 2 to 100 characters to search.")
    try:
        matches = await run_in_threadpool(finance.search_instruments, query)
    except (requests.RequestException, ValueError):
        log.exception("Instrument search failed")
        return admin_page(request, instrument_query=query,
                          instrument_error="Instrument search is unavailable. Try again or enter a Stooq ticker manually.")
    return admin_page(request, instrument_query=query, instrument_matches=matches)


@app.post("/admin/instruments")
async def add_instrument(request: Request):
    form = await request.form()
    symbol = str(form.get("symbol", "")).strip().upper()
    name = str(form.get("name", "")).strip()
    if not finance.valid_symbol(symbol) or not name or len(name) > 100:
        return redirect("Enter a valid ticker and a name of up to 100 characters.", True)
    try:
        prices = await run_in_threadpool(finance.fetch_prices, symbol)
    except ValueError as exc:
        return redirect(str(exc) + " Instrument was not added.", True)
    except requests.RequestException:
        log.exception("Instrument validation failed for %s", symbol)
        return redirect("Market provider unavailable. Instrument was not added; try again later.", True)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM instruments WHERE symbol = ?", (symbol,)).fetchone():
            return redirect("This ticker is already tracked.", True)
        if conn.execute("SELECT COUNT(*) FROM instruments").fetchone()[0] >= 20:
            return redirect("You can track up to 20 instruments.", True)
        conn.execute("INSERT INTO instruments (symbol, name) VALUES (?, ?)", (symbol, name))
        conn.execute("INSERT INTO price_cache VALUES (?, ?, ?)",
                     (symbol, datetime.now(timezone.utc).isoformat(), json.dumps(prices)))
    return redirect(f"Validated {symbol}: latest available close {prices[-1]['close']} on {prices[-1]['date']}. Instrument added.")


@app.post("/admin/instruments/{symbol}/delete")
def delete_instrument(symbol: str):
    with db.connect() as conn:
        conn.execute("DELETE FROM instruments WHERE symbol = ?", (symbol,))
    return redirect("Instrument removed.")


@app.post("/admin/locations")
async def add_location(request: Request):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    try:
        latitude, longitude = float(str(form.get("latitude", ""))), float(str(form.get("longitude", "")))
        if (not name or len(name) > 250 or not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            raise ValueError()
    except ValueError:
        return redirect("Select a valid location from the search results.", True)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0] >= 10:
            return redirect("You can save up to 10 locations. Remove one before adding another.", True)
        if conn.execute("SELECT 1 FROM locations WHERE latitude = ? AND longitude = ?", (latitude, longitude)).fetchone():
            return redirect("That location is already saved.", True)
        conn.execute("INSERT INTO locations (name, latitude, longitude) VALUES (?, ?, ?)", (name, latitude, longitude))
    return redirect("Location added. Rebuild the front page for its weather; regenerate Local News for local relevance.")


@app.post("/admin/locations/{location_id}/delete")
def delete_location(location_id: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM locations WHERE id = ?", (location_id,))
    return redirect("Location removed. Archived weather is unchanged.")


@app.post("/admin/discover")
def discover_sources(request: Request):
    try:
        discovered = services.recommend_sources()
        message = None
    except services.GenerationError as exc:
        discovered = []
        message = str(exc)
    except Exception:
        log.exception("Source discovery failed")
        discovered = []
        message = "Source discovery failed. Check your Gemini settings and server logs."
    with db.connect() as conn:
        if discovered:
            conn.execute("DELETE FROM source_suggestions")
            conn.executemany("INSERT INTO source_suggestions (url, name, kind, reason) VALUES (:url, :name, :kind, :reason)", discovered)
            discovered = conn.execute("""SELECT s.*, EXISTS(SELECT 1 FROM feeds f WHERE f.url = s.url) AS added
                                       FROM source_suggestions s ORDER BY rowid""").fetchall()
        feeds = conn.execute("SELECT * FROM feeds ORDER BY id").fetchall()
    return render(request, "admin.html", feeds=feeds, status=services.status,
                  key_from_env=bool(os.environ.get("GEMINI_API_KEY")),
                  discovered=discovered, discovery_message=message)


@app.post("/admin/settings")
async def save_settings(request: Request):
    form = await request.form()
    values = {key: str(form.get(key, "")).strip() for key in ("title", "interests", "tone", "model", "articles_per_feed")}
    try:
        count = int(values["articles_per_feed"])
        topics = [part.strip() for part in values["interests"].split(",")]
        if not (1 <= count <= 50 and all(values.values()) and all(topics)
                and all(len(topic) <= 100 and topic not in services.SYSTEM_JOBS for topic in topics)):
            raise ValueError()
    except ValueError:
        return redirect("Enter valid settings, sections of up to 100 characters and 1–50 articles per feed.", True)
    values["exploration_enabled"] = "1" if form.get("exploration_enabled") else "0"
    language = str(form.get("preferred_language", "")).strip()
    if language:
        if language not in reader.LANGUAGES:
            return redirect("Choose a supported article language.", True)
        values["preferred_language"] = language
    if str(form.get("gemini_api_key", "")).strip():
        values["gemini_api_key"] = str(form["gemini_api_key"]).strip()
    if form.get("clear_key"):
        values["gemini_api_key"] = ""
    with db.connect() as conn:
        conn.executemany("UPDATE settings SET value = ? WHERE key = ?", [(value, key) for key, value in values.items()])
    schedule_job()
    return redirect("Settings saved.")


@app.post("/admin/exploration/{article_id}/feedback")
async def exploration_feedback(request: Request, article_id: int):
    form = await request.form()
    vote = str(form.get("vote", ""))
    if vote not in ("interested", "not_interested"):
        raise HTTPException(400, "Invalid feedback.")
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        article = conn.execute(
            """SELECT a.*, e.date FROM exploration_articles a
               JOIN editions e ON e.id = a.edition_id WHERE a.id = ?""", (article_id,)
        ).fetchone()
        if not article:
            raise HTTPException(404, "Exploration article not found.")
        existing = conn.execute("SELECT 1 FROM exploration_feedback WHERE source_url = ?", (article["source_url"],)).fetchone()
        if existing:
            message = "Feedback was already recorded for this article."
        else:
            interested = int(vote == "interested")
            conn.execute("INSERT INTO exploration_feedback (source_url, topic, interested) VALUES (?, ?, ?)",
                         (article["source_url"], article["topic"], interested))
            if interested:
                interests = conn.execute("SELECT value FROM settings WHERE key = 'interests'").fetchone()[0]
                if article["topic"].casefold() not in {part.strip().casefold() for part in interests.split(",")}:
                    conn.execute("UPDATE settings SET value = ? WHERE key = 'interests'",
                                 (interests.rstrip(" ,") + ", " + article["topic"],))
                message = "Thanks! The topic was added to your interests."
            else:
                message = "Thanks! We will avoid this topic in future explorations."
    return redirect(message, path="/archive/" + article["date"] if form.get("return_to_edition") == "1" else "/admin")


@app.post("/admin/exploration/{article_id}/follow")
def follow_exploration_feed(article_id: int):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        article = conn.execute(
            """SELECT a.*, e.date FROM exploration_articles a
               JOIN editions e ON e.id = a.edition_id WHERE a.id = ?""", (article_id,)
        ).fetchone()
        if not article:
            raise HTTPException(404, "Exploration article not found.")
        if conn.execute("SELECT 1 FROM feeds WHERE url = ?", (article["feed_url"],)).fetchone():
            message = "This topic feed is already in your source list."
        else:
            conn.execute("INSERT INTO feeds (name, url, kind, enabled) VALUES (?, ?, 'feed', 1)",
                         (article["feed_name"], article["feed_url"]))
            message = "Topic feed added to your sources."
    return redirect(message)


@app.post("/admin/feeds")
async def save_feed(request: Request):
    form = await request.form()
    name, url = str(form.get("name", "")).strip(), str(form.get("url", "")).strip()
    kind = str(form.get("kind", "feed"))
    if not name or not services.valid_url(url) or kind not in ("feed", "webpage"):
        return redirect("Enter a name, source type and valid HTTP(S) URL.", True)
    feed_id = str(form.get("id", ""))
    if feed_id and not feed_id.isdecimal():
        return redirect("Invalid feed ID.", True)
    with db.connect() as conn:
        if feed_id:
            conn.execute("UPDATE feeds SET name = ?, url = ?, enabled = ?, kind = ? WHERE id = ?",
                         (name, url, int(bool(form.get("enabled"))), kind, int(feed_id)))
        else:
            if conn.execute("SELECT 1 FROM feeds WHERE url = ?", (url,)).fetchone():
                return redirect("This source is already in your source list.", True)
            conn.execute("INSERT INTO feeds (name, url, enabled, kind) VALUES (?, ?, ?, ?)",
                         (name, url, int(bool(form.get("enabled"))), kind))
    return redirect("Feed saved.")


@app.post("/admin/sources/preview", response_class=HTMLResponse)
async def preview_suggested_source(request: Request):
    form = await request.form()
    name = str(form.get("name", "")).strip()
    url = str(form.get("url", "")).strip()
    kind = str(form.get("kind", ""))
    if not name or not services.valid_url(url) or kind not in ("feed", "webpage"):
        return redirect("Enter a name, source type and valid HTTP(S) URL.", True)
    try:
        items = services.fetch_source(url, kind, 5)
        return render(request, "preview.html", feed={"name": name, "url": url, "kind": kind},
                      items=items, can_add=True)
    except requests.RequestException as exc:
        log.warning("Suggested source preview failed: %s", exc)
        return redirect(services.source_error(exc), True)
    except Exception:
        log.exception("Suggested source preview failed")
        return redirect("Source preview failed. Check the URL and server logs.", True)


@app.post("/admin/feeds/{feed_id}/delete")
def delete_feed(feed_id: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))
    return redirect("Feed deleted.")


@app.get("/admin/feeds/{feed_id}/preview", response_class=HTMLResponse)
def preview_feed(request: Request, feed_id: int):
    with db.connect() as conn:
        feed = conn.execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
    if not feed:
        raise HTTPException(404)
    try:
        items = services.fetch_source(feed["url"], feed["kind"], 5)
        return render(request, "preview.html", feed=feed, items=items)
    except requests.RequestException as exc:
        log.warning("Source preview failed for %s: %s", feed["name"], exc)
        return redirect(services.source_error(exc), True)
    except Exception:
        return redirect("Feed preview failed. Check the URL and server logs.", True)


@app.post("/admin/generate")
def generate_now():
    services.start_edition_generation()
    return redirect("Generation jobs queued. Open Job overview for progress.")


@app.post("/admin/frontpage/generate")
def generate_frontpage_now():
    services.start_generation(services.FRONT_PAGE_JOB)
    return redirect("Weather refresh and front page queued from saved data. No Gemini calls are needed.")


@app.post("/admin/sections/{section}/generate")
def generate_section_now(section: str):
    if not services.start_generation(section):
        raise HTTPException(404, "Unknown section.")
    return redirect(f"{section} generation queued.")


@app.post("/admin/sections/generate")
async def generate_section_form(request: Request):
    form = await request.form()
    return generate_section_now(str(form.get("section", "")))


@app.post("/admin/sections/add")
async def add_section(request: Request):
    form = await request.form()
    raw_section = str(form.get("section", "")).strip()
    if (not raw_section or len(raw_section) > 100 or "," in raw_section
            or raw_section in services.SYSTEM_JOBS or any(ord(char) < 32 for char in raw_section)):
        return redirect("Enter a section name of 1 to 100 printable characters.", True)
    section = services.canonical_section(raw_section)
    if section.casefold() in {name.casefold() for name in services.available_sections()}:
        return redirect("That section already exists.", True)
    with db.connect() as conn:
        interests = conn.execute("SELECT value FROM settings WHERE key = 'interests'").fetchone()[0]
        conn.execute("UPDATE settings SET value = ? WHERE key = 'interests'",
                     (", ".join(filter(None, [interests.strip(" ,"), section])),))
        saved = next((row["section"] for row in conn.execute("SELECT section FROM section_schedules")
                      if services.canonical_section(row["section"]).casefold() == section.casefold()), section)
        conn.execute("""INSERT INTO section_schedules (section, schedule, enabled, active)
                        VALUES (?, '08:00', 0, 1)
                        ON CONFLICT(section) DO UPDATE SET enabled = 0, active = 1""", (saved,))
    return redirect(f"{section} section added.")


@app.post("/admin/sections/remove")
async def remove_section(request: Request):
    form = await request.form()
    raw_section = str(form.get("section", "")).strip()
    section = services.canonical_section(raw_section)
    available = {name.casefold(): name for name in services.available_sections()}
    section = available.get(section.casefold())
    if not raw_section or section is None:
        raise HTTPException(404, "Unknown section.")
    with db.connect() as conn:
        interests = conn.execute("SELECT value FROM settings WHERE key = 'interests'").fetchone()[0]
        topics = [topic.strip() for topic in interests.split(",") if topic.strip()
                  and services.canonical_section(topic).casefold() != section.casefold()]
        conn.execute("UPDATE settings SET value = ? WHERE key = 'interests'", (", ".join(topics),))
        saved = next((row["section"] for row in conn.execute("SELECT section FROM section_schedules")
                      if services.canonical_section(row["section"]).casefold() == section.casefold()), section)
        conn.execute("""INSERT INTO section_schedules (section, schedule, enabled, active)
                        VALUES (?, '08:00', 0, 0)
                        ON CONFLICT(section) DO UPDATE SET enabled = 0, active = 0""", (saved,))
    schedule_job()
    return redirect(f"{section} section removed.")


@app.post("/admin/jobs/{job_id}/cancel")
def cancel_generation(job_id: int):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = conn.execute("""UPDATE generation_jobs SET state = 'cancelled', message = 'Cancelled by admin.', finished_at = datetime('now')
                                 WHERE id = ? AND state IN ('queued', 'retry')""", (job_id,))
        if not result.rowcount:
            return redirect("Only queued or deferred jobs can be cancelled.", True, "/admin/jobs")
        conn.execute("DELETE FROM generation_checkpoints WHERE job_id = ?", (job_id,))
    services.dispatch_generation()
    return redirect("Generation job cancelled.", path="/admin/jobs")


@app.post("/admin/sections/{section}/schedule")
async def save_section_schedule(request: Request, section: str):
    if section not in services.available_sections():
        raise HTTPException(404, "Unknown section.")
    form = await request.form()
    try:
        hour, minute = map(int, str(form.get("schedule", "")).split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError()
    except ValueError:
        return redirect("Enter a valid UTC time.", True)
    with db.connect() as conn:
        for row in conn.execute("SELECT section FROM section_schedules").fetchall():
            if services.canonical_section(row["section"]).casefold() == section.casefold() and row["section"] != section:
                conn.execute("DELETE FROM section_schedules WHERE section = ?", (row["section"],))
        conn.execute("""INSERT INTO section_schedules (section, schedule, enabled, active)
                        VALUES (?, ?, ?, 1)
                        ON CONFLICT(section) DO UPDATE SET schedule = excluded.schedule,
                        enabled = excluded.enabled, active = 1""",
                     (section, f"{hour:02d}:{minute:02d}", int(bool(form.get("enabled")))))
    schedule_job()
    return redirect(f"{section} schedule saved.")


@app.post("/admin/sections/schedules")
async def save_all_section_schedules(request: Request):
    form = await request.form()
    rows = []
    for section in services.available_sections():
        try:
            hour, minute = map(int, str(form.get(f"schedule_{section}", "")).split(":"))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError()
        except ValueError:
            return redirect(f"Enter a valid UTC time for {section}.", True)
        rows.append((section, f"{hour:02d}:{minute:02d}", int(bool(form.get(f"enabled_{section}")))))
    with db.connect() as conn:
        conn.executemany("""INSERT INTO section_schedules (section, schedule, enabled, active)
                            VALUES (?, ?, ?, 1)
                            ON CONFLICT(section) DO UPDATE SET schedule = excluded.schedule,
                            enabled = excluded.enabled, active = 1""", rows)
    schedule_job()
    return redirect("All section schedules saved.")


@app.post("/admin/sections/schedule")
async def save_section_schedule_form(request: Request):
    form = await request.form()
    return await save_section_schedule(request, str(form.get("section", "")))


@app.get("/admin/db", response_class=HTMLResponse)
def database_browser(request: Request, table: str = "feeds", q: str = "", page: int = 1):
    if table not in TABLES:
        raise HTTPException(404)
    page = max(1, page)
    with db.connect() as conn:
        counts = {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in TABLES}
        columns = COLUMNS[table]
        count_query, rows_query = SEARCH_QUERIES[table]
        count = conn.execute(count_query, [f"%{q}%"] * len(columns)).fetchone()[0]
        rows = conn.execute(rows_query, [f"%{q}%"] * len(columns) + [(page - 1) * 50]).fetchall()
    return render(request, "db.html", tables=TABLES, table=table, columns=columns, rows=rows, counts=counts, count=count, page=page, q=q, size=db.DB_PATH.stat().st_size)


@app.get("/admin/db/export.json")
def export_json():
    with db.connect() as conn:
        data = {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in TABLES}
    data["settings"] = [row for row in data["settings"] if row["key"] != "gemini_api_key"]
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="newsletter.json"'})


@app.get("/admin/db/backup")
def backup():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "backup.db"
        with db.connect() as source, sqlite3.connect(path) as target:
            source.backup(target)
        data = path.read_bytes()
    return Response(data, media_type="application/vnd.sqlite3", headers={"Content-Disposition": 'attachment; filename="newsletter.db"'})


@app.post("/admin/db/vacuum")
def vacuum():
    with db.connect() as conn:
        conn.execute("VACUUM")
    return redirect("Database compacted.", path="/admin/db")


@app.post("/admin/db/clear")
async def clear_editions(request: Request):
    form = await request.form()
    try:
        before = date.fromisoformat(str(form.get("before", ""))).isoformat()
        if form.get("confirm") != "yes":
            raise ValueError()
    except ValueError:
        return redirect("Choose a date and confirm deletion.", True, "/admin/db")
    with db.connect() as conn:
        conn.execute("DELETE FROM editions WHERE date < ?", (before,))
    return redirect("Older editions deleted.", path="/admin/db")
