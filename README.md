# Daily Newsletter

A self-hosted web briefing built from your RSS/Atom feeds. FastAPI serves the reader and password-protected admin portal; SQLite stores feeds, settings, editions and articles; APScheduler runs one daily job; and the official Google Gen AI SDK asks Gemini for structured, deduplicated stories. The reader has an archive and search, and the admin includes feed previews and a database browser.

## Web interface

The reader displays your daily edition (shown here with example stories):

![Daily newsletter reader with example stories](images/reader.png)

The admin portal lets you configure the newsletter and manage feeds:

![Newsletter settings in the admin portal](images/admin.png)

## Releases

Production-ready releases use `YYYY-MM-DD`; development releases use `YYYY-MM-DD-beta1`. The date is the release date. Keep release notes alongside each version and mark beta releases as pre-releases when publishing on GitHub.

### 2026-12-17-beta1 (draft)

- Added RSS/Atom feed management and Gemini-generated daily editions, with scheduling and an archive.
- Added a password-protected admin portal and SQLite database browser, backups, and maintenance actions.
- Added Docker Compose and CasaOS configuration, a favicon, and a phone-friendly interface.

These are draft notes for the current development version; no GitHub release or tag has been published by this change.

## Requirements

An amd64 or arm64 machine, [Docker Engine and the Compose plugin](https://docs.docker.com/engine/install/), Git, a [Gemini API key](https://aistudio.google.com/apikey), and a persistent writable directory. Feed content is sent to Google for processing; review the provider's terms and avoid feeds containing sensitive information. Gemini usage may incur charges.

## Install with Docker Compose

1. Clone the repository and create your configuration:

   ```sh
   git clone https://github.com/thijshereygers1/mypersonalnews_app.git
   cd mypersonalnews_app
   cp .env.example .env
   chmod 600 .env
   ```

2. Edit `.env` and replace `ADMIN_PASSWORD` with a long, unique password. Optionally set `ADMIN_USERNAME`, `GEMINI_API_KEY`, `PORT` (host port, default `8080`) and `DATA_DIR` (host directory, default `./data`). The data directory must be writable by the container. Alternatively, enter the Gemini key in the admin portal after installation. Keep `.env` private.
3. Build and start the app from the repository directory:

   ```sh
   docker compose up -d --build
   ```

4. Open `http://localhost:8080/` on the host, or `http://<host-ip>:8080/` from another device. Substitute your configured `PORT` if changed. Continue with [first-time setup](#first-time-setup).

## Install as a custom CasaOS app

Choose this method **instead of** the Docker Compose installation above; do not run both on the same port or data directory. CasaOS and Docker must already be installed on the host. There is no published image: first build it locally on the CasaOS host, for example over SSH:

```sh
git clone https://github.com/thijshereygers1/mypersonalnews_app.git
cd mypersonalnews_app
docker build -t daily-newsletter:local .
```

In the CasaOS dashboard:

1. Open **App Store → Custom Install** (the wording may vary by CasaOS version). Set the app name to `Daily Newsletter` and the image to `daily-newsletter:local`.
2. Add a TCP port mapping: host `8080` to container `8080`. Choose a different unused host port if needed, and set the dashboard web UI port to that host port.
3. Add a volume mapping: host `/DATA/AppData/daily-newsletter` to container `/data`. Ensure the host directory is writable by the container; this is where the database persists.
4. Add environment variables `ADMIN_USERNAME=admin` and `ADMIN_PASSWORD` with a long, unique password. Optionally add `GEMINI_API_KEY`, or enter the key later in the admin portal. Do not use the example password from `.env.example`.
5. Install the app and open it from the dashboard, or browse to `http://<casaos-host-ip>:8080/` (using your chosen host port). Continue with [first-time setup](#first-time-setup).

If your CasaOS version insists on pulling the image and cannot use a locally built image, use the [Docker Compose installation](#install-with-docker-compose) on the CasaOS host instead. For CasaOS-managed storage, set `DATA_DIR=/DATA/AppData/daily-newsletter` in `.env` before starting Compose. The Compose file contains CasaOS metadata, but importing it requires access to the repository as its build context.

To update a custom-installed app, pull the desired repository changes and rebuild `daily-newsletter:local` with the `docker build` command above, then recreate the app/container in CasaOS using the same volume and settings. Do not delete the data directory.

## First-time setup

Open **Admin** and sign in with `ADMIN_USERNAME` (default `admin`) and your password. Add and test RSS or Atom feeds, set your interests and Gemini model, then choose **Generate now**. If the key is not in the environment, enter it in settings. A blank key field preserves the stored value; use the checkbox to clear it. An environment key takes precedence. The schedule and edition dates are UTC, and regenerating on the same UTC day replaces that day's edition.

The database is `/data/newsletter.db` in the container. The database browser offers search, counts, JSON export, SQLite backup, vacuum and confirmed deletion of editions before a chosen date. SQLite backups include any stored API key; JSON exports omit it. Protect backups as carefully as credentials. `/health` is available for monitoring.

## Security and operations

Admin access is disabled until `ADMIN_PASSWORD` is set. HTTP Basic authentication does **not** encrypt credentials: use HTTPS via a trusted reverse proxy or VPN, and preserve the original `Host` header for form-origin checks. Do not expose the app directly to the public internet over HTTP. Restrict access to the data directory and backups; stored Gemini keys are plaintext in SQLite. Feed URLs are fetched by the server, so give admin credentials only to trusted users. The reader and archive are public to anyone who can reach the app.

Use one app instance and one Uvicorn worker: the scheduler and generation lock are in-process. Scheduled runs require the container to be running at the scheduled time. Check `docker compose logs -f` for feed or generation errors. Feed failures do not stop other feeds; no edition is written when no valid stories are returned. Requests have timeouts and a feed size limit. The current schema is initialized on startup with SQLite `user_version=1`.

Back up `/data/newsletter.db` using the database browser, especially before upgrades. To upgrade a Compose installation, pull the desired changes, then run `docker compose up -d --build`; keep the same data directory. To stop a Compose installation use `docker compose down` (the data directory remains).

## Local development and GitHub

Create a Python 3.12 virtual environment, install `pip install -r requirements.txt`, set `DATABASE_PATH` to a writable local file and set `ADMIN_PASSWORD`, then run `uvicorn app.main:app --reload`. Run focused tests with `python -m unittest discover -s tests`. The scheduler runs in the web process; avoid multiple development workers.

For your own repository, create an empty GitHub repository, clone it, copy these project files, review `.env.example`, and commit the source without `.env`, databases, or backups. Push your branch and use pull requests to review changes. Keep dependencies updated, rebuild the image after changes, and never commit API keys.
