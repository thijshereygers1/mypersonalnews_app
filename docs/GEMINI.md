# Gemini usage

The app uses the Google Gen AI SDK to send prompts to the configured Gemini model and requests structured JSON responses. Gemini helps prepare news; it does not host the app or the SQLite database. The default model is `gemini-2.5-flash`, configurable in **Admin → Newsletter settings → Gemini connection and model**. Model availability, quotas and pricing depend on your Google account and chosen model.

## What Gemini does

| Feature | When it runs | Information sent to Gemini | Result |
| --- | --- | --- | --- |
| Section source recommendations | For each section generation, except Local News when no location is saved | Section name or local place names and preferred language | Up to four suggested RSS feeds. The app attempts to fetch usable feeds and also searches Google News. |
| Section stories | After candidates are collected, if any exist | Section name, configured tone and preferred language, candidate headlines, URLs, excerpts and available metadata; Finance also sends tracked instrument symbols and names | Up to five selected stories with summaries, why-it-matters notes, language codes, source indexes and frontpage scores. The prompt asks for the source language, preferring the configured language with English as fallback. |
| Discovery | When enabled and a full set of sections is generated or scheduled | First, configured interests and up to 50 rejected topics; then the selected Google News items, their metadata and configured tone | Up to three topic suggestions, followed by up to three summarized discovery stories. Google News is queried in the preferred language. |
| Source ideas | When an admin selects **Ask Gemini for source ideas** | Configured sections/topics | Up to six suggested feeds or webpages with reasons. An admin must review and add them. |
| Translation | When a reader selects an article language and no edition/language result is cached | The edition introduction and the titles, summaries, why-it-matters notes and identifiers of **all** regular and discovery stories in the edition | Translated text in the selected language. Source links and stored original stories are unchanged. |
| Expansion | When a reader expands a story and no matching result is cached | That story's title, summary, why-it-matters note and saved source excerpt, plus the requested language | An original explanation of at most three short paragraphs, not the publisher's full article. |

Section jobs can run manually or on their individual UTC schedules. **Generate all sections** queues each section and, if enabled, discovery; generating a single section does not queue discovery. Scheduled discovery is queued after all enabled section jobs for that day have been queued. Each section can involve multiple Gemini requests; discovery normally makes two. A source recommendation response does not itself fetch a feed: the app separately retrieves recommended feeds and Google News results.

The model is asked to give every selected section story a `frontpage_score` from 0 to 100 for newsworthiness, impact, timeliness and relevance. The app validates scores in that range; a missing score defaults to 0. Scores are subjective AI judgments. Discovery stories are scored and saved separately, but are not candidates for the regular top-three front page.

The response schemas validate structure and the app checks source indexes, duplicates and translation identifiers, but these checks do not establish factual accuracy or verify a suggested source. Prompts tell Gemini to treat source content as untrusted data and not invent facts; these instructions are not a guarantee. Review stories and follow their source links.

## What works without Gemini

The reader and archives display editions already saved in SQLite without contacting Gemini. A separate front-page job reads regular section stories and selects up to three distinct URLs by descending stored score; it builds an introduction from their headlines without external requests. The **Rebuild front page** action also queues a separate weather refresh, which contacts Open-Meteo, not Gemini. Market charts use Stooq, and ordinary source previews fetch the configured site directly.

Without a key or while Gemini is unavailable, existing editions and cached reader results remain accessible. New section stories, discovery, source ideas and uncached translations or expansions require Gemini. Older queued full-edition jobs use a legacy Gemini generation path that can also request an introduction and ranking; normal current generation uses separate section and front-page jobs.

## Setup, data and cost

Set `GEMINI_API_KEY` in the environment or save a key in the admin settings. A nonempty environment key takes precedence. A blank admin key field keeps the stored key; use the clear checkbox to remove it. The stored key is plaintext in SQLite: protect the data directory and backups. JSON exports omit the key, but SQLite backups include it.

Feed items and the configuration listed above can be transmitted to Google. The app sends the material it has fetched or saved, not an automatic copy of the publisher's full article. Avoid sensitive sources or topics, and review Google's applicable terms and data handling. Source fetching, Google News queries, Open-Meteo and Stooq are separate network requests to their respective providers.

Gemini requests may incur charges and are subject to model quotas. Request counts and token usage depend on sections, candidate volume, discovery, reader actions, retries and cache hits; the app does not set a spending limit. Translation and expansion endpoints can be invoked by anyone who can reach the reader, without admin sign-in. Restrict network access if billable public requests are undesirable.

## Caching and failures

- Generation jobs retain input snapshots, fetched sources and validated Gemini responses as checkpoints for retry; the API key is excluded from checkpoints. These snapshots can contain sensitive feed URLs and content. They are deleted after completion, cancellation or permanent failure.
- A transient Gemini failure, including rate limits, temporary server errors or network timeouts, defers the job with increasing delays from five minutes up to one hour. Later Gemini jobs wait; weather and front-page jobs can bypass a deferred job. Review errors and cancel queued or deferred jobs in **Admin → Job overview**. Permanent failures leave the previous section or discovery content intact.
- Translation results are cached per edition and language. Expansions are cached per edition, story and language, and identical expansion inputs and model can reuse a shared result for 30 days. Changing or deleting an edition clears its per-edition cache. Cached results can be served without a Gemini key.
- Only one uncached reader operation runs at a time, with at least five seconds between new Gemini reader requests. These controls and caches reduce repeat requests but are not a budget cap.
- Legacy full-edition jobs can reuse a matching successful digest for 15 minutes. Source lists are cached independently of Gemini for 15 minutes.

Implementation entry points are `app/services.py` for generation, recommendations, checkpoints and error handling; `app/reader.py` for translation and expansion; and `app/db.py` for model defaults and SQLite persistence.
