# Daily Newsletter

A self-hosted web briefing built from your RSS/Atom feeds. FastAPI serves the reader and password-protected admin portal; SQLite stores feeds, settings, editions and articles; APScheduler runs one daily job; and the official Google Gen AI SDK asks Gemini for structured, deduplicated stories. The reader has an archive and search, and the admin includes feed previews and a database browser.

## Web interface

The reader displays your daily edition (shown here with example stories):

![Daily newsletter reader with example stories](images/reader.png)

The admin portal lets you configure the newsletter and manage feeds:

![Newsletter settings in the admin portal](images/admin.png)

## Releases

Production-ready releases use `YYYY-MM-DD`; development releases use `YYYY-MM-DD-betaN`, starting at `beta1` and incrementing for each beta on that UTC date (`beta2`, `beta3`, and so on). The date is the release date. Keep release notes alongside each version and mark beta releases as pre-releases when publishing on GitHub.

### 2026-12-17-beta3

- Show actionable Gemini availability, quota, permission, and model errors without replacing the previous edition.
- Explain blocked sources, connection failures, timeouts, and missing API keys in the admin portal.
- Keep production DNS inherited from the Docker host. Live generation remains unverified because the test environment refused external DNS queries.

### 2026-12-17-beta2

- Added webpage sources and Gemini source recommendations, with previews before adding a source.
- Added exploratory articles, feedback that builds the shared interest profile, and an option to follow a suggested topic feed.

### 2026-12-17

- Made generation failures actionable by distinguishing disabled feeds from feeds with no usable articles and showing which feeds need attention.

### 2026-12-17-beta1

- Added RSS/Atom feed management and Gemini-generated daily editions, with scheduling and an archive.
- Added a password-protected admin portal and SQLite database browser, backups, and maintenance actions.
- Added Docker Compose and CasaOS configuration, a favicon, and a phone-friendly interface.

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

2. Edit `.env` and replace `ADMIN_PASSWORD` with a long, unique password. Optionally set `ADMIN_USERNAME`, `GEMINI_API_KEY`, `PORT` (host port, default `8080`), `DATA_DIR` (host directory, default `./data`) and `APP_VERSION` (image tag, default `2026-12-17-beta3`). The data directory must be writable by the container. Alternatively, enter the Gemini key in the admin portal after installation. Keep `.env` private.
3. Pull the selected image and start the app from the repository directory:

   ```sh
   docker compose pull
   docker compose up -d
   ```

4. Open `http://localhost:8080/` on the host, or `http://<host-ip>:8080/` from another device. Substitute your configured `PORT` if changed. Continue with [first-time setup](#first-time-setup).

## Install as a custom CasaOS app

Choose this method **instead of** the Docker Compose installation above; do not run both on the same port or data directory. CasaOS and Docker must already be installed on the host. The tag-publish workflow creates multi-architecture images at `ghcr.io/thijshereygers1/mypersonalnews_app`; choose a published tag such as `2026-12-17-beta3` in the image field to install that version.

In the CasaOS dashboard, import the CasaOS-specific Compose file from:

```text
https://raw.githubusercontent.com/thijshereygers1/mypersonalnews_app/main/docker-compose.casaos.yml
```

This file uses literal image, port, and volume values because CasaOS's Compose importer does not resolve Docker Compose variable interpolation in those fields. The regular `docker-compose.yml` remains configurable with `.env` for Docker Compose users.

1. Open **App Store → Custom Install** (the wording may vary by CasaOS version) and import the URL above. The template uses image tag `2026-12-17-beta3`; change the tag in CasaOS to select another published version.
2. Add a TCP port mapping: host `8080` to container `8080`. Choose a different unused host port if needed, and set the dashboard web UI port to that host port.
3. Add a volume mapping: host `/DATA/AppData/daily-newsletter` to container `/data`. Ensure the host directory is writable by the container; this is where the database persists.
4. The CasaOS template defaults to `ADMIN_USERNAME=admin` and `ADMIN_PASSWORD=admin`. Change the password to a long, unique value before installing, especially if the app will be reachable by other devices. Optionally set `GEMINI_API_KEY`, or enter the key later in the admin portal.
5. Install the app and open it from the dashboard, or browse to `http://<casaos-host-ip>:8080/` (using your chosen host port). Continue with [first-time setup](#first-time-setup).

The first GHCR package is private by default. After its first publish, make it public from the package's settings in GitHub if CasaOS should pull without registry credentials. For Docker Compose users who want CasaOS-managed storage, set `DATA_DIR=/DATA/AppData/daily-newsletter` in `.env` before starting Compose.

To update a custom-installed app, change the image tag in CasaOS to the desired version and recreate the app/container using the same volume and settings. Do not delete the data directory.

## First-time setup

Open **Admin** and sign in with `ADMIN_USERNAME` (default `admin`) and your password. Add and test RSS/Atom feeds or webpages, set your interests and Gemini model, or ask Gemini to recommend sources that you can review and add individually. During generation, Gemini selects and summarizes articles from enabled sources to match your interests. If the key is not in the environment, enter it in settings. A blank key field preserves the stored value; use the checkbox to clear it. An environment key takes precedence. The schedule and edition dates are UTC, and regenerating on the same UTC day replaces that day's edition.

Each edition can also include **Explore something new**: Gemini proposes topics outside your saved interests, selects articles from English-language Google News topic-search feeds (US edition), and summarizes them. Choose **Interesting** after reading to add the topic to the shared interest list, or **Not interesting** to discourage that topic in later discovery. Feedback is recorded once per article and survives edition replacement. **Follow this topic feed** separately adds the corresponding Google News search feed to your sources; it does not follow the original publisher. These actions require admin sign-in. Disable discovery in newsletter settings if unwanted. Discovery sends your interests and rejected topics to Gemini, makes additional Gemini and Google News requests, and may incur extra charges; unavailable discovery does not prevent publishing the regular edition. Gemini may suggest imperfect topics or summaries, so review original articles.

The database is `/data/newsletter.db` in the container. The database browser offers search, counts, JSON export, SQLite backup, vacuum and confirmed deletion of editions before a chosen date. SQLite backups include any stored API key; JSON exports omit it. Protect backups as carefully as credentials. `/health` is available for monitoring.

## Security and operations

If Gemini reports HTTP 503, the selected model is temporarily busy: try again later or choose another available model in settings. HTTP 429 indicates a rate limit or quota issue; check Gemini quota and billing. Failed generation leaves the previous edition intact. A source returning HTTP 403 is refusing server access; use its official RSS/Atom feed or another accessible source rather than trying to bypass the restriction. Other working sources continue to be processed.

Admin access is disabled until `ADMIN_PASSWORD` is set. HTTP Basic authentication does **not** encrypt credentials: use HTTPS via a trusted reverse proxy or VPN, and preserve the original `Host` header for form-origin checks. Do not expose the app directly to the public internet over HTTP. Restrict access to the data directory and backups; stored Gemini keys are plaintext in SQLite. Feed URLs are fetched by the server, so give admin credentials only to trusted users. The reader and archive are public to anyone who can reach the app; the interest profile and discovery feedback are shared, not per-user.

Use one app instance and one Uvicorn worker: the scheduler and generation lock are in-process. Scheduled runs require the container to be running at the scheduled time. Check `docker compose logs -f` for source or generation errors. Source failures do not stop other sources; no edition is written when no valid stories are returned. Requests have timeouts and a 2 MB source size limit. The current schema is initialized on startup with SQLite `user_version=3`.

Back up `/data/newsletter.db` using the database browser, especially before upgrades. The app upgrades existing databases automatically to the current schema. To upgrade a Compose installation, pull the desired changes, then run `docker compose up -d --build`; keep the same data directory. To stop a Compose installation use `docker compose down` (the data directory remains).

## Local development and GitHub

Create a Python 3.12 virtual environment, install `pip install -r requirements.txt`, set `DATABASE_PATH` to a writable local file and set `ADMIN_PASSWORD`, then run `uvicorn app.main:app --reload`. Run focused tests with `python -m unittest discover -s tests`. The scheduler runs in the web process; avoid multiple development workers.

For your own repository, create an empty GitHub repository, clone it, copy these project files, review `.env.example`, and commit the source without `.env`, databases, or backups. Push your branch and use pull requests to review changes. Keep dependencies updated, rebuild the image after changes, and never commit API keys.
