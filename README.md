# Daily Newsletter

A self-hosted web briefing built from your RSS/Atom feeds. FastAPI serves the reader and password-protected admin portal; SQLite stores feeds, settings, editions and articles; APScheduler runs one daily job; and the official Google Gen AI SDK asks Gemini for structured, deduplicated stories. The reader has an archive and search, and the admin includes feed previews and a database browser.

## Releases

Production-ready releases use `YYYY-MM-DD`; development releases use `YYYY-MM-DD-beta1`. The date is the release date. Keep release notes alongside each version and mark beta releases as pre-releases when publishing on GitHub.

### 2026-12-17-beta1 (draft)

- Added RSS/Atom feed management and Gemini-generated daily editions, with scheduling and an archive.
- Added a password-protected admin portal and SQLite database browser, backups, and maintenance actions.
- Added Docker Compose and CasaOS configuration, a favicon, and a phone-friendly interface.

These are draft notes for the current development version; no GitHub release or tag has been published by this change.

## Requirements

Docker with Compose, a [Gemini API key](https://aistudio.google.com/apikey), and a persistent writable directory. Feed content is sent to Google for processing; review the provider's terms and avoid feeds containing sensitive information. Gemini usage may incur charges.

## Run with Docker Compose

```sh
git clone https://github.com/thijshereygers1/mypersonalnews_app.git
cd mypersonalnews_app
cp .env.example .env
# Edit .env: set a strong ADMIN_PASSWORD and optionally GEMINI_API_KEY
docker compose up -d --build
```

Visit `http://localhost:8080/` and open **Admin**. Sign in with `ADMIN_USERNAME` (default `admin`) and your password. Add and test RSS or Atom feeds, set your interests and Gemini model, then choose **Generate now**. If the key is not in `.env`, enter it in settings. A blank key field preserves the stored value; use the checkbox to clear it. An environment key takes precedence. The schedule and edition dates are UTC, and regenerating on the same UTC day replaces that day's edition.

The database is `/data/newsletter.db` in the container, persisted to `./data` by default. Change `DATA_DIR` and `PORT` in `.env` if needed. The database browser offers search, counts, JSON export, SQLite backup, vacuum and confirmed deletion of editions before a chosen date. SQLite backups include any stored API key; JSON exports omit it. Protect backups as carefully as credentials. `/health` is available for monitoring.

## CasaOS

1. Install Docker, Compose and CasaOS on an amd64 or arm64 machine.
2. Clone this repository on the CasaOS host as above, copy `.env.example` to `.env`, and set a strong password. For a CasaOS-managed path set `DATA_DIR=/DATA/AppData/daily-newsletter`.
3. From the cloned directory run `docker compose up -d --build`. Open the host's port 8080, or add it to the CasaOS dashboard as a custom app.
4. Alternatively use CasaOS **App Store → Custom Install → Import** and paste `docker-compose.yml`. This compose file builds a local image: CasaOS must support Compose `build` and have the repository directory as its build context. Set the environment values and volume path in the import UI. If your CasaOS version cannot build imported Compose files, use the clone/CLI method above instead.

The `x-casaos` metadata describes the main service, architectures, icon, port and volume. If you change the host port, update the CasaOS port mapping/dashboard link accordingly.

## Security and operations

Admin access is disabled until `ADMIN_PASSWORD` is set. HTTP Basic authentication does **not** encrypt credentials: use HTTPS via a trusted reverse proxy or VPN, and preserve the original `Host` header for form-origin checks. Do not expose the app directly to the public internet over HTTP. Restrict access to the data directory and backups; stored Gemini keys are plaintext in SQLite. Feed URLs are fetched by the server, so give admin credentials only to trusted users. The reader and archive are public to anyone who can reach the app.

Use one app instance and one Uvicorn worker: the scheduler and generation lock are in-process. Scheduled runs require the container to be running at the scheduled time. Check `docker compose logs -f` for feed or generation errors. Feed failures do not stop other feeds; no edition is written when no valid stories are returned. Requests have timeouts and a feed size limit. The current schema is initialized on startup with SQLite `user_version=1`.

Back up `/data/newsletter.db` using the database browser, especially before upgrades. To upgrade a checkout, pull the desired changes, then run `docker compose up -d --build`; keep the same data directory. To stop the service use `docker compose down` (the data directory remains).

## Local development and GitHub

Create a Python 3.12 virtual environment, install `pip install -r requirements.txt`, set `DATABASE_PATH` to a writable local file and set `ADMIN_PASSWORD`, then run `uvicorn app.main:app --reload`. Run focused tests with `python -m unittest discover -s tests`. The scheduler runs in the web process; avoid multiple development workers.

For your own repository, create an empty GitHub repository, clone it, copy these project files, review `.env.example`, and commit the source without `.env`, databases, or backups. Push your branch and use pull requests to review changes. Keep dependencies updated, rebuild the image after changes, and never commit API keys.
