# Daily Newsletter

A self-hosted daily newspaper built from your RSS/Atom feeds. FastAPI serves the reader and password-protected admin portal; SQLite stores feeds, settings, editions and articles; APScheduler runs section jobs; and the official Google Gen AI SDK asks Gemini for structured, deduplicated stories. The classic broadsheet reader includes on-demand article translation and expansion, source images when available, local weather, tracked market charts, an archive and search. The admin includes feed previews and a database browser.

## Web interface

The reader displays your daily edition with a serif masthead, ruled sections and responsive newspaper columns. The screenshot below shows the earlier card-based reader with example stories:

Gemini assigns each selected article a **frontpage score from 0 to 100** while processing its section, assessing newsworthiness, impact, timeliness and relevance on the same scale across sections. A separate front-page job reads SQLite, selects up to three distinct source URLs by descending score (ties use publication order), and creates an introduction from their saved headlines. It makes no Gemini or other external requests. Scores are AI judgments, not an objective measure of importance. Discovery and weather have their own jobs; reading an edition uses stored articles and forecasts.

Scores and front-page ranks are saved with the edition. Existing ranked articles receive equivalent descending scores on upgrade; other older or unscored articles have score 0. Editions without a saved ranking retain a labeled publication-order fallback until rebuilt.

Each saved topic is a newspaper section; categories from existing editions remain accessible. Empty sections are labeled rather than filled with invented stories. Add local and subject-specific feeds to improve coverage. Section links preserve the date when browsing archived editions.

![Daily newsletter reader with example stories](images/reader.png)

The admin portal puts newsletter settings first, followed by section cards with story counts, generation controls and daily schedules. Navigation links jump to sources, stocks/ETFs and locations. Only job counts appear by default; detailed diagnostics, history and cancellation controls live on **Job overview**. **Rebuild front page** queues a weather refresh and a separate front-page build from saved scores without Gemini:

![Newsletter settings in the admin portal](images/admin.png)

With JavaScript enabled, submitting a form that returns to the same page restores the scroll position and open admin panels; status messages stay visible near the top of the viewport.

## Releases

Production-ready releases use `YYYY-MM-DD`; development releases use `YYYY-MM-DD-betaN`, starting at `beta1` and incrementing for each beta on that UTC date (`beta2`, `beta3`, and so on). The date is the release date. Keep release notes alongside each version and mark beta releases as pre-releases when publishing on GitHub.

### 2026-12-17-beta9

- Replace AI-generated expansions with source text cached during generation, including RSS/Atom content fallback and provenance.
- Improve article extraction, reject ambiguous pages and show when source text is unavailable.
- Add stock and ETF search and preserve page position after form submissions.
- Upgrade existing databases to schema 13 without discarding editions. Live publisher and market-provider access remains unverified in the development environment.

### 2026-12-17-beta8

- Redesign the admin portal around newsletter settings and section management, with job details on a separate page and market ticker validation before saving.
- Keep fetched source articles in a durable library and assign Gemini-generated front-page scores; a separate database-only job builds the front page without Gemini.
- Refresh weather from saved locations independently of Gemini, and clarify the difference between the selected town and its time zone.
- Document Gemini's data flows, configuration, caching, costs and privacy considerations. Live Gemini, weather and market-provider responses remain unverified in the development environment.

### 2026-12-17-beta7

- Manage newsletter sections and topics from the admin portal, with independent daily schedules and ordered section/front-page generation.
- View queued and recent generation jobs, review errors and cancel queued or deferred work; retries and checkpoints survive restarts.
- Preserve existing editions and schedules when upgrading to the configurable section model, and retain preferred-language stories in front-page rankings.

### 2026-12-17-beta6

- Preserve generation checkpoints and retry temporary Gemini failures through a durable queue; schedule or trigger sections individually.
- Show available source publication dates and cache fetched sources, matching generated digests, and reusable article expansions.
- Track configurable stocks and ETFs with historical charts and related news, and add recommended sources directly from the admin portal.
- Live Gemini and market-provider responses remain unverified in the development environment because outbound DNS was unavailable.

### 2026-12-17-beta5

- Add a preferred article language setting in the admin portal (default Dutch, English fallback). Articles keep their original language and preferred-language articles are prioritized.
- Fill empty Local News, Sports, Politics and Finance sections using Gemini feed recommendations and news search; ask for more stories per section.
- Redesign the weather section: a seven-day temperature chart, an hourly matrix (feels like, wind, showers, precipitation, sun) and sunrise/sunset times.
- Local News and weather use the same saved locations. Upgrade existing databases to schema 6.
- Live Gemini and weather-provider responses remain unverified in the development environment.

### 2026-12-17-beta4

- Introduce a classic newspaper front page with three ranked top stories and separate Local News, Sports, Politics, Finance and additional section views.
- Restore **Explore something new** with authenticated Interesting / Not interesting voting in the reader, without displaying the saved interest list.
- Add on-demand article translation in eight languages and Expand / Collapse explanations, with shared per-edition caching.
- Display source images where available and add a shared list of up to 10 locations for geographic news relevance.
- Include weather icons, a full local day's hourly forecast and a seven-day forecast per location, saved with each edition.
- Upgrade existing databases to schema 5 without losing editions; unranked editions show a labeled publication-order fallback.
- Live Gemini and weather-provider responses remain unverified in the development environment; external weather DNS resolution was unavailable.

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

2. Edit `.env` and replace `ADMIN_PASSWORD` with a long, unique password. Optionally set `ADMIN_USERNAME`, `GEMINI_API_KEY`, `PORT` (host port, default `8080`), `DATA_DIR` (host directory, default `./data`) and `APP_VERSION` (image tag, default `2026-12-17-beta8`). The data directory must be writable by the container. Alternatively, enter the Gemini key in the admin portal after installation. Keep `.env` private.
3. Pull the selected image and start the app from the repository directory:

   ```sh
   docker compose pull
   docker compose up -d
   ```

4. Open `http://localhost:8080/` on the host, or `http://<host-ip>:8080/` from another device. Substitute your configured `PORT` if changed. Continue with [first-time setup](#first-time-setup).

## Install as a custom CasaOS app

Choose this method **instead of** the Docker Compose installation above; do not run both on the same port or data directory. CasaOS and Docker must already be installed on the host. The tag-publish workflow creates multi-architecture images at `ghcr.io/thijshereygers1/mypersonalnews_app`; choose a published tag such as `2026-12-17-beta8` in the image field to install that version.

In the CasaOS dashboard, import the CasaOS-specific Compose file from:

```text
https://raw.githubusercontent.com/thijshereygers1/mypersonalnews_app/main/docker-compose.casaos.yml
```

This file uses literal image, port, and volume values because CasaOS's Compose importer does not resolve Docker Compose variable interpolation in those fields. The regular `docker-compose.yml` remains configurable with `.env` for Docker Compose users.

1. Open **App Store → Custom Install** (the wording may vary by CasaOS version) and import the URL above. The template uses image tag `2026-12-17-beta8`; change the tag in CasaOS to select another published version.
2. Add a TCP port mapping: host `8080` to container `8080`. Choose a different unused host port if needed, and set the dashboard web UI port to that host port.
3. Add a volume mapping: host `/DATA/AppData/daily-newsletter` to container `/data`. Ensure the host directory is writable by the container; this is where the database persists.
4. The CasaOS template defaults to `ADMIN_USERNAME=admin` and `ADMIN_PASSWORD=admin`. Change the password to a long, unique value before installing, especially if the app will be reachable by other devices. Optionally set `GEMINI_API_KEY`, or enter the key later in the admin portal.
5. Install the app and open it from the dashboard, or browse to `http://<casaos-host-ip>:8080/` (using your chosen host port). Continue with [first-time setup](#first-time-setup).

The first GHCR package is private by default. After its first publish, make it public from the package's settings in GitHub if CasaOS should pull without registry credentials. For Docker Compose users who want CasaOS-managed storage, set `DATA_DIR=/DATA/AppData/daily-newsletter` in `.env` before starting Compose.

To update a custom-installed app, change the image tag in CasaOS to the desired version and recreate the app/container using the same volume and settings. Do not delete the data directory.

## First-time setup

Open **Admin** and sign in with `ADMIN_USERNAME` (default `admin`) and your password. Add and test RSS/Atom feeds or webpages, set your comma-separated sections/topics and Gemini model, or ask Gemini to recommend sources that you can preview or add directly. Suggestions remain available after adding one; expand a saved source to edit it. During generation, Gemini selects and summarizes articles for each section. If the key is not in the environment, enter it in settings. A blank key field preserves the stored value; use the checkbox to clear it. An environment key takes precedence. Schedules and edition dates are UTC.

### How Gemini is used

Gemini recommends section sources, selects and summarizes candidate articles, and assigns their frontpage scores. Optional discovery, admin-requested source ideas and uncached reader translations also use Gemini. The default model is `gemini-2.5-flash`; change it in **Newsletter settings → Gemini connection and model**.

Prompts can include feed headlines, excerpts, URLs and metadata, section topics, language and tone, local place names, tracked investments and discovery feedback, depending on the action. This information is sent to Google and requests may incur charges. Anyone who can reach the reader can initiate billable uncached translations or expansions. Results can be inaccurate: check the original sources.

Reading saved editions and rebuilding the front page from saved scores do **not** call Gemini. Weather refreshes use Open-Meteo separately. For the complete request-by-request data flow, caching, privacy, retries and costs, see [Gemini usage](docs/GEMINI.md).

Each edition can also include **Explore something new**: Gemini proposes topics outside your saved interests, selects articles from Google News topic-search feeds in your preferred language, and summarizes them. Choose **Interesting** on a discovery article to add its topic to the shared section list, or **Not interesting** to discourage it in later discovery. Voting requires admin sign-in and returns you to the edition; section names are visible on the newspaper. Feedback is recorded once per article and survives edition replacement. In **Admin → Discovery feedback**, review the 20 most recent discovery articles; **Follow this topic feed** separately adds the corresponding Google News search feed to your sources, not the original publisher. These actions require admin sign-in. Disable discovery in newsletter settings if unwanted. Discovery sends your interests and rejected topics to Gemini, makes additional Gemini and Google News requests, and may incur extra charges; unavailable discovery does not prevent publishing the regular edition. Gemini may suggest imperfect topics or summaries, so review original articles.

### Reading, languages and expanded stories

Use **Article language** to translate the displayed article headlines, summaries, why-it-matters notes and edition introduction into Dutch, English, French, German, Spanish, Italian, Portuguese or Arabic without navigating away. **Original** restores the published text; source links and saved editions never change. Section names, weather and interface controls remain in English. Arabic article text uses right-to-left layout. Translation applies to this app's text, not the publisher's website.

Each story has an **Expand / Collapse** button showing source text saved when that story was generated. The text is displayed in the publisher's original language, even when the summary is translated. Extraction prefers an explicit article body or matching structured data, separates article elements from related-story cards, and falls back to a single main region where possible. If the page cannot be extracted, inline article content provided by the RSS/Atom feed is saved instead; ordinary feed summaries are not treated as full content. The reader identifies whether text came from the page or feed. Ambiguous pages are not presented as the article. The app cannot bypass paywalls or execute JavaScript, and either source may provide only part of an article. If no text is available, or for older editions without saved text, use the source link. Consult the publisher for the complete article.

Translation and expansion require JavaScript. Uncached translations require a Gemini key, send the edition's summaries to Gemini and may incur charges. Translations are shared and cached per edition and language; regenerating or deleting an edition removes its cached translations. Only one uncached translation runs at a time, with at least five seconds between starts. Expansion reads the saved source text directly, without AI or a new publisher request. Failures are shown inline. Reader endpoints are public, so restrict access if readers should not trigger billable Gemini requests; caching and throttling are not a spending limit.

Source images are taken from RSS/Atom media metadata or excerpt images, and from Open Graph/image metadata when a webpage is itself the source item. No image is invented or fetched from unrelated stories. Missing or broken images leave a text-only story; existing archived stories without image metadata remain text-only. Images are loaded directly from the source with no referrer; the image host still sees the reader's IP address. Attribution identifies the feed, not necessarily the photographer; only configure sources whose image usage terms permit display.

When a feed supplies a publication date, stories show that date in UTC. A directly configured article webpage can also supply `article:published_time` or `datePublished` metadata; timezone-aware values are converted to UTC, while dates without a timezone are shown as supplied. Dates are not inferred for linked pages or older editions. Fetched source lists, including inline feed content, are cached in SQLite for 15 minutes by URL, type and item limit and may also be retained in job checkpoints until completion; previews always fetch fresh content. Inline full feed content is not sent to Gemini. A successfully published full digest with a valid front-page ranking is also reused for 15 minutes only when the model, schema and entire input prompt match. Saved edition text and its origin are available in the `source_text` and `source_text_origin` columns of `articles` and `exploration_articles`, the admin database browser and exports; older editions may not record the origin.

All fetched source items are also retained in the durable **article library** (`source_articles`), before Gemini selection, including items that are not selected and items fetched before a generation failure. The library stores source URLs, headlines, supplied excerpts and metadata, not copies of full publisher articles or paywalled text. Re-fetching a URL updates its metadata rather than adding duplicates; selected stories also save their score there. Unselected items have score 0. Cache expiry, section replacement and edition deletion do not delete the library. It is searchable and included in database exports and backups. Upgrades import retained source caches and existing stories; previously expired or discarded source material cannot be recovered.

### Finance

In **Admin → Stocks and ETFs**, search by company or fund name or ticker, then check the exchange and enter or confirm the Stooq ticker. Search sends your query to Yahoo Finance; US, Xetra and Amsterdam results suggest a Stooq ticker, while other exchanges require a ticker entered manually. Suggestions do not verify identity, and Yahoo and Stooq may use different symbols or have different coverage. Manual entry remains available. Add up to 20 instruments; before saving, the app requests daily price history from Stooq and shows the latest close and date. Invalid symbols, missing history and provider outages leave the instrument unsaved with an explanation. The Finance page shows daily close charts for one month, three months, six months, one year or five years, including the first, last and range values. Charts display current available history even in archives; prices are delayed, may be unadjusted, and are not investment advice. The exchange determines the currency. Price history is cached in SQLite for one hour (including validation results) and removed when the instrument is deleted. Review [Stooq](https://stooq.com/) and Yahoo Finance terms and suitability for your use. Live provider connectivity was not available in the development environment.

During edition or Finance-section generation, the app searches Google News for the tracked names and asks Gemini to include relevant stories when suitable source material exists. This sends tracked names to Google News and Gemini and may add requests and cost. Gemini is instructed not to invent stories to fill missing results; review its output against the sources.

### Section generation and retries

Save the comma-separated **Sections / topics** in newsletter settings or add and remove them in **Section generation**, then enable and set a daily UTC time for each desired section. Removing a section preserves its existing stories, and it can be added again later. New topics, including those added by discovery feedback, start without a schedule. There is no separate full-edition schedule. Schedule all sections for the same UTC calendar date (for example, between 00:00 and 06:00 UTC): once all enabled sections have been queued, discovery (if enabled), weather and front-page jobs are queued after them. Only section processing and discovery require Gemini. If a section fails permanently or is cancelled, the front page uses the stories that remain; if no stories exist, the front-page job fails. If the app is stopped at a scheduled time, that section is missed and the automatic front page will not be queued that day.

**Generate all sections** queues all configured sections, followed by discovery (if enabled), weather and the front page. Generating one section manually also queues weather and a front-page refresh. **Rebuild front page** needs no Gemini key and queues only weather and the database-only front-page job for today's existing edition. A successful section job replaces only that day's section; other sections remain. If it is the first job for a day it creates an edition with that section. Updating a section clears the reader cache and temporarily resets the ranking to the labeled publication-order fallback. Existing editions and their categories are retained.

On upgrade, existing scheduled sections are added to the topic list. Existing per-section schedules are preserved; other existing topics inherit the former full-edition time as enabled section schedules. Review these times after upgrading: generating each section can require more Gemini and news-search requests than the former full-edition job.

Jobs run one at a time. Temporary Gemini errors defer the current AI job with increasing delays; later AI jobs wait until it succeeds or an admin cancels it. Weather and front-page jobs can bypass a deferred AI job and publish from available database content. When a deferred section later succeeds, a new weather/front-page refresh is queued if none remains pending. The job, its input settings, source results and validated Gemini responses are persisted for retry and survive restart. The Gemini API key is not copied into checkpoints, but source URLs and content may be sensitive. A retry continues for its original UTC edition date, even across midnight, and uses the then-current API key; weather is unavailable for an edition completed on a later day. Checkpoints are deleted after completion, cancellation or a permanent failure. **Job overview** shows detailed errors and cancellation controls. Changes to sources or settings apply to new AI jobs, not an already checkpointed retry; weather and front-page jobs use current settings independently of AI checkpoints.

### Locations and weather

In **Admin → Locations**, search for a city or town, select the matching region/country, and save up to 10 locations. The admin shows saved coordinates for verification. After changing locations, use **Rebuild front page** to refresh today's weather without Gemini; regenerate Local News separately for geographic news relevance. Weather jobs always use the currently saved locations, not an older Gemini job's location snapshot. Locations are shared across this installation, not personal accounts. They do not automatically add local feeds, so add suitable regional sources for local coverage.

The next generated edition includes an hour-by-hour forecast for the full local day and a seven-day forecast (including that day) for each saved location. Both include conditions, weather icons, temperatures in Celsius and precipitation chances. Hourly times use a 24-hour clock and the location's timezone; scroll horizontally to see the entire day. The forecast heading identifies the saved town; `Europe/Brussels` is explicitly labeled as the timekeeping region shared by Belgian towns, including Brasschaat, not the forecast city. A daylight-saving transition may have 23 or 25 hours. Forecasts are saved with the edition, not refreshed when an archive is opened; past hours are forecasts, not observations. Removing a location leaves historical forecasts intact. Existing editions without hourly data show it as unavailable; rebuild today's front page to add it. Unavailable hourly data does not prevent the weekly forecast or news from being published.

Search uses Open-Meteo's geocoding service and sends the search term; forecasts send saved coordinates to Open-Meteo. Saved location names are also sent to Gemini for news relevance. Weather data is attributed to [Open-Meteo](https://open-meteo.com/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); geocoding is based on [GeoNames](https://www.geonames.org/). The configured public Open-Meteo endpoints require no key and are intended for non-commercial use; review the provider's current terms and limits before deployment. Live weather/geocoding connectivity could not be verified in the development environment because external DNS resolution was unavailable.

The database is `/data/newsletter.db` in the container. The database browser offers search, counts, JSON export, SQLite backup, vacuum and confirmed deletion of editions before a chosen date. SQLite backups include any stored API key; JSON exports omit it. Protect backups as carefully as credentials. `/health` is available for monitoring.

## Security and operations

If Gemini reports HTTP 503, the selected model is temporarily busy. HTTP 429 indicates a rate limit or quota issue; check Gemini quota and billing. For temporary Gemini errors, jobs are deferred as described above. The previous edition or section remains intact until a replacement is ready. A source returning HTTP 403 is refusing server access; use its official RSS/Atom feed or another accessible source rather than trying to bypass the restriction. Other working sources continue to be processed.

Admin access is disabled until `ADMIN_PASSWORD` is set. HTTP Basic authentication does **not** encrypt credentials: use HTTPS via a trusted reverse proxy or VPN, and preserve the original `Host` header for form-origin checks. Do not expose the app directly to the public internet over HTTP. Restrict access to the data directory and backups; stored Gemini keys are plaintext in SQLite. Feed URLs are fetched by the server, so give admin credentials only to trusted users. The reader and archive are public to anyone who can reach the app; the interest profile and discovery feedback are shared, not per-user.

Use one app instance and one Uvicorn worker: the scheduler, generation lock and reader-request throttle are in-process. Scheduled runs require the container to be running at the scheduled time. Queued and deferred jobs resume when it restarts. Check `docker compose logs -f` for source or generation errors. Source failures do not stop other sources; no edition is written when no valid stories are returned. Requests have timeouts and a 2 MB source size limit. The current schema is initialized on startup with SQLite `user_version=13`; migration preserves existing editions and adds source-text provenance. Deleting old editions does not purge the article library; plan disk capacity and retention accordingly.

Back up `/data/newsletter.db` using the database browser, especially before upgrades. The app upgrades existing databases automatically to the current schema. To upgrade a Compose installation, pull the desired changes, then run `docker compose up -d --build`; keep the same data directory. To stop a Compose installation use `docker compose down` (the data directory remains).

## Local development and GitHub

Create a Python 3.12 virtual environment, install `pip install -r requirements.txt`, set `DATABASE_PATH` to a writable local file and set `ADMIN_PASSWORD`, then run `uvicorn app.main:app --reload`. Run focused tests with `python -m unittest discover -s tests`. The scheduler runs in the web process; avoid multiple development workers.

For your own repository, create an empty GitHub repository, clone it, copy these project files, review `.env.example`, and commit the source without `.env`, databases, or backups. Push your branch and use pull requests to review changes. Keep dependencies updated, rebuild the image after changes, and never commit API keys.
