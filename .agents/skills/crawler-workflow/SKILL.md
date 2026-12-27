---
name: crawler-workflow
description: >-
  Map of the novel crawl workflow across the React UI, NestJS API, and Python
  worker. Use when changing crawl jobs, chapter extraction, Playwright
  navigation, anti-bot or captcha recovery, pause, resume, retry, cancel, or
  crawl job status. Read this before opening crawl files.
---

# Crawl workflow

Project graph: `C-Users-ASUS-Desktop-workspace-project-novel-crawler`.

Use this map, then `search_graph` / `get_code_snippet` for the one symbol you will change. Do not open `worker/crawler.py` from the top.

## Flow

1. UI: `frontend/src/features/crawl/` — `CrawlPage`, `crawlApi`, `useCrawlQueries`.
2. API: `CrawlController` → `CrawlService` (`backend/src/crawl/`).
3. Process: `CrawlWorkerService` starts `worker/crawl_worker.py`, which runs `worker/crawl_job_runner.py`.
4. Extract: `crawl_novel` → `_crawl_novel` in `worker/crawler.py`.
5. Job rows: `worker/crawl_jobs.py`. Chapter text: `worker/db.py` (`upsert_chapter`).

`crawl_novel(..., run_tts=True)` can continue into TTS. TTS rules live in the `tts-workflow` skill.

## Contract

- Scopes: `missing`, `failed`, `chapters`, `refresh` (`CRAWL_SCOPES`). `refresh` syncs the site chapter list over plain HTTP inside `CrawlService.resolveTarget` (`NovelsService.syncChapters`), records the new chapters, stores their numbers on the job, then the worker crawls those chapters using the DB list. Legacy refresh jobs with no `chapter_numbers` still set `refresh_chapter_list` and fetch the list in the browser.
- Job statuses: `pending`, `running`, `paused`, `waiting_for_manual_action`, `completed`, `completed_with_errors`, `failed`, `cancelled`.
- Active jobs: `pending`, `running`, `paused`, `waiting_for_manual_action` (`CRAWL_ACTIVE_STATUSES`).
- One active crawl at a time. Respect `crawl_worker.lock` and `crawl_runner.pid`.
- Resume keeps the same job. `paused` returns to `running`. `cancelled`, `failed`, `completed`, and `completed_with_errors` go back to `pending` so the existing worker starts one runner. Chapters that already have content are skipped inside `_crawl_novel`.
- Store extracted chapter text as read. Do not rewrite, summarize, or invent chapter content.
- Sources: the URL host selects the adapter via `create_source` in `worker/sources/`. `sangtacviet.com` uses the Playwright path in `worker/crawler.py`; `wikicv.org|net` uses the HTTP adapter `worker/sources/wikicv.py` (`requests` + BeautifulSoup, no browser); `xtruyen.vn` uses the HTTP adapter `worker/sources/xtruyen.py` (chapter list via `/api/web/chapters`, full chapter text decoded from `window.readingChapterConfig.encodedData` == custom base64 alphabet → zlib; `#chapter-reading-content` is only a truncated SEO preview). `_normalize_novel_url` keeps the trailing slash for sangtacviet but strips it (and the `#fragment`) for wikicv; xtruyen always keeps a trailing slash. Both sides must keep matching `chapter_sign` (wikicv: sha256 of `signKey+start+size` rotated by the page's current `fuzzySign` offset) and `site_id` (chapter path) so resume-from-DB URLs match.
- One novel = one source. `resolveTarget` always resolves the novel from the URL, so a URL of another source never attaches to an existing novel; `_crawl_novel` rejects a URL that differs from the stored `novel.url`. Each source URL becomes its own novel, and the crawl drawer has no source picker because the URL host selects the adapter. `chapters.source` tags each row for display only.
- Forbidden, captcha, and temporary server errors recover or wait inside `worker/crawler.py`. Do not drop those paths when adding a feature.
- `browser_state.json` is gitignored session state. Do not commit it or print cookies.
- Novel covers live in `novels.cover_image`: a source URL from a crawl/preview, or an uploaded filename under `worker/covers/`. `GET /novels/:id/cover` serves the file or proxies the source URL; upload via `POST /novels/:id/cover`; both upsert paths preserve an existing cover when the scrape returns none.

API surface on `CrawlController`: `lookup`, `preview`, `logs`, `current`, `list`, `create`, `getOne`, `update`, `remove`, `chapters`, `pause`, `resume`, `continueManual`, `cancel`, `retry`. `preview` reads title, author, summary, cover image, and the free chapter list over plain HTTP (no Playwright), upserts the novel, and inserts chapter rows that do not exist yet. It does not write chapter text or the browser session.

## Where to look

| Change | Start here |
| --- | --- |
| Job create, update, remove, pause, resume, cancel, retry | `CrawlService` in `backend/src/crawl/crawl.service.ts` |
| Launch or stop the worker | `CrawlWorkerService`, `worker/crawl_worker.py` |
| Per-job chapter plan and status | `replace_plan`, `set_chapter`, `claim_job` in `worker/crawl_jobs.py` |
| Page navigation, forbidden, captcha | `_goto_chapter`, `_recover_from_forbidden`, `_wait_for_content_with_captcha` |
| Chapter list or body selectors | `_get_chapter_list`, `_extract_chapter_content` |
| URL normalization | `backend/src/crawl/novel-url.ts` (`normalizeNovelUrl`, `detectSourceKind`) and `_normalize_novel_url` |
| Add or change a source adapter (HTTP crawl, chapter list, sign) | `worker/sources/` (`base.py`, `wikicv.py`, `xtruyen.py`), `fetchFreeChapterList` in `backend/src/novels/novel-chapters-sync.ts` |
| Novel page preview (title, author, summary, cover, chapter count) | `fetchNovelMetadata` in `backend/src/novels/novel-metadata.ts`, `NovelsService.preview`, `GET /crawl/preview` |
| Sync chapter list without the worker (plain HTTP) | `fetchFreeChapterList` in `backend/src/novels/novel-chapters-sync.ts`, `POST /novels/:id/sync-chapters` (backfills a missing cover) |
| Refresh scope planning (HTTP sync + crawl missing) | `resolveTarget` scope `refresh` in `backend/src/crawl/crawl.service.ts` |
| Scheduled auto update (sync list → crawl new chapters → TTS → Drive) | `SchedulesService` tick in `backend/src/schedules/`, UI `frontend/src/features/schedules/` |

Tests matching `*.spec.ts` are excluded from the graph. Read those files directly when the change needs a test.

## Maintaining this skill

After changing crawl code in this session, patch this file only when the change makes a fact here false or incomplete. That means a new or removed entry point, status, scope, invariant, or cross-layer contract.

Leave this file unchanged for bugfixes that keep the same contract, private helper renames, formatting, comments, logs, UI copy, and reverted experiments.

When a patch is required:

1. Edit the single stale bullet, table row, or contract line. Add one row when a new entry point appears.
2. Append one changelog line. Do not edit older lines.
3. Do not regenerate, reorder, or restyle the rest of this file.

If the code and this file disagree, trust a fresh `get_code_snippet`, then fix the one wrong line.

## Changelog

- 2026-09-27 — Initial map: scopes, job statuses, worker chain, content invariant.
- 2026-09-27 — API adds `logs`, `update`, `remove`. Resume of a stopped job requeues that same job id.
- 2026-09-30 — Add scope `refresh` (update new chapter list). `crawl_jobs.rest_until`/`rest_kind` expose per-chapter and batch pause state to the API/UI; `CrawlControl.on_rest` reports it.
- 2026-10-11 — Add `preview`: headless Playwright reads title, author, summary, and free-chapter count. The add-novel form can open the crawl drawer with that URL and chapter range.
- 2026-10-11 — `preview` now upserts the novel and inserts missing chapter rows. Adding a novel with an existing URL updates that novel.
- 2026-10-17 — Add `POST /novels/:id/sync-chapters`: plain HTTP `chapterlist` fetch (home page for cookie, then API) inserts missing free chapters and returns the added count. No Playwright/worker.
- 2026-10-17 — Crawl scope `refresh` now syncs the list over HTTP in `resolveTarget` and stores the missing chapter numbers; the worker only forces the in-browser list API for legacy jobs without `chapter_numbers`.
- 2026-10-18 — Preview/crawl read the cover (`#thumb-prop` / `og:image`) and save it to `novels.cover_image`; `POST/GET/DELETE /novels/:id/cover` store and serve uploaded covers from `worker/covers/`.
- 2026-10-18 — Crawl job responses add `novelCoverImage` so the dashboard and crawler tables can show the same cover thumbnail as the novel list.
- 2026-10-18 — Add `worker/scripts/sync_novel_covers.py` to backfill covers for existing novels (`--apply`, `--force`, `--novel-id`). Cover scraping accepts `#thumb-prop` only when the image actually loaded and skips the `bookcover256.jpg` placeholder, since some source CDNs are unreachable.
- 2026-10-18 — Add source adapter layer (`worker/sources/`): wikicv.org|net crawls over plain HTTP (`requests` + bs4, no Playwright) for metadata, `/book/index` chapter list (sha256 sign), and `#bookContentBody` content. `create_source` dispatches by host; `_normalize_novel_url` is source-aware (wikicv strips `#fragment` + trailing slash). `detectSourceKind` added to `novel-url.ts`; `fetchFreeChapterList` branches to `fetchWikicvChapterList`.
- 2026-10-18 — Multi-source per novel: `chapters.source` column, `upsert_chapter_at_number` join-by-number write, `resolveTarget` accepts a different-source URL with an existing `novelId`, and chapter list shows `source`, novel stats expose `lastCrawled`/`sourceStats`, crawl drawer has a source picker.
- 2026-10-19 — Per-source crawl rest: `WIKICV_*` delay/batch settings in `worker/config.py` are selected by `_rest_settings` in `crawler.py` (wikicv 2–5s/chapter, 60s per 20); wikicv HTTP retries now honor `Retry-After` with jittered backoff.
- 2026-10-21 — Remove multi-source per novel: `resolveTarget` always resolves by URL (no cross-source `novelId`), `_crawl_novel` rejects a URL that differs from `novel.url`, `upsert_chapter_at_number` and `sourceStats`/source picker are gone. Each source URL creates its own novel.
- 2026-10-21 — `preview` now scrapes metadata + cover + chapter list over plain HTTP (`fetchNovelMetadata` + `fetchFreeChapterList`) instead of spawning the Playwright worker; `syncChapters` backfills `novels.cover_image` when the source page still has no cover.
- 2026-10-21 — wikicv chapter-list sign now reads the rotate offset from the page's `fuzzySign` (it changes per session) in both `novel-chapters-sync.ts` and `worker/sources/wikicv.py`; `requirements.txt` declares `requests` + `beautifulsoup4`.
- 2026-10-21 — Add `schedules` module/table: a 15s tick syncs the chapter list, crawls only chapter numbers above the previous max, then chains TTS (`missing`) and Drive (`missing`). `runStage` persists the active step; `nextRunAt` is recomputed from `daysOfWeek` + `timeOfDay` in server time.
- 2026-10-21 — Schedule crawl range is built in `backend/src/schedules/crawl-range.ts`: a single new chapter must be `N-N`, because `parseChapterRange` treats a lone `N` as `1..N`.
- 2026-10-21 — `POST /schedules/:id/run` claims the run and returns immediately (the source sync runs in the background); `fetchFreeChapterList`/`fetchWikicvHtml` retry transient 5xx/429 3 times; tick-triggered runs (not "chạy ngay") self-retry after 15 minutes up to `crawl_schedules.retry_count = 3`, and a manual schedule edit resets that counter.
- 2026-12-27 — Add source `xtruyen.vn`: HTTP adapter `worker/sources/xtruyen.py` (metadata + `/api/web/chapters` + zlib-decoded `encodedData`), backend metadata/chapter-list parsing, `XTRUYEN_*` rest settings (2–3s/chapter, 60s per 50), `_normalize_novel_url` keeps trailing slash, `detectSourceKind`/`CHAPTER_SOURCES`/UI labels include `xtruyen`.
