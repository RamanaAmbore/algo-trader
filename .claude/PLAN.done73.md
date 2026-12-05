# Plan: News accumulate-not-truncate + tightened dedup + 2-year retention, plus a new "Market Outlook" third tab

## Task

Three parts. (A) `backend/api/routes/news.py` — stop truncating `news_headlines` daily
(`_perform_news_reset_once`, news.py:469-521): remove the `DELETE`, reuse
`_fetch_and_accumulate`'s accumulate-not-wipe logic instead, rename to
`_perform_news_daily_refresh_once`. Tighten `_title_fingerprint` (news.py:134-145): drop
the `[:10]` alphabetical slice (use the full informative-token set as the exact-match
key), and add a Jaccard-similarity (`|A∩B|/|A∪B|`, threshold 0.75) fuzzy second check
against the scoped recent window. Scope `_purge_stale_db_rows`'s (news.py:337-365)
cross-dedupe comparison to the last `_DEDUP_WINDOW_DAYS=30` only (perf, zero correctness
loss — same-event duplicates never recur months apart). Add `Index` on `NewsHeadline.
published_at` (models.py:1806-1820). Cap the two display-read paths
(`_build_news_response_from_db` news.py:415-426, and `_fetch_and_accumulate`'s final
read) to `_DISPLAY_WINDOW_DAYS=7` — the full accumulated table stays queryable
underneath for Part C and future consumers. New `_purge_news_older_than_retention()`
(news.py), wired as a 4th step in `_daily_content_refresh_cycle`
(background.py:1397-1418): persisted marker `news.last_retention_purge_year` (direct
settings-table SELECT, same pattern as `_news_needs_reset_today`, never the cached
`get_string`), deletes rows with `published_at` older than 2 years when the stored year
!= current IST year, catch-up-safe (year-comparison, not a bare Jan-1 wall-clock check).

(B) No code change — confirmed the existing market-summary Gemini path
(`market.py:_db_or_gemini`, `_market_needs_refresh_today`, `cache.py:get_or_fetch`'s
per-key lock, prod single-process) is already resilient against duplicate generation.
Part C must copy this exact shape.

(C) New `MarketOutlook` table (models.py, same shape as `MarketReport` at
models.py:1662-1672). New `get_market_outlook()` in `genai_api.py` (parallels
`get_market_update()` at genai_api.py:153), reusing `_get_portfolio_details()`
(genai_api.py:121-136) for positions/holdings context, fed today's `MarketReport.
content` + the display-window `NewsHeadline` rows, prompted for a qualitative
catalysts/risks/direction thesis per asset class (index, gold/silver/copper/crude,
USD/INR, major stocks) and book impact — never a numeric price forecast. New
`_outlook_needs_refresh_today()`/`_perform_outlook_refresh_once()` in background.py,
mirroring the market pair (background.py:966-1027), wired as the 3rd step of
`_daily_content_refresh_cycle`. New read-only route on `MarketController`
(market.py) — DB-only read, no live-Gemini fallback branch (per B). Dev proxy: new
`fetch_from_prod()` call site in `dev_content_proxy.py` (already generic/path-keyed).
New prompt keys `genai_outlook_system_msg`/`genai_outlook_user_msg` in
`frontend_config.yaml`. Frontend: third tab (`tab: 'summary' | 'news' | 'outlook'`) on
`frontend/src/routes/(public)/market/+page.svelte`; new `fetchOutlook()` in
`frontend/src/lib/api.js` alongside `fetchMarket`/`fetchNews` (api.js:363-364).

Out of scope: the future "AI drafts/retires agents from this data" pipeline — this plan
only prepares durable inputs.

## Agents

- backend: Implement Part A (news.py, models.py NewsHeadline index, background.py
  4th-step wiring + retention marker) and Part C's backend half (models.py
  MarketOutlook, genai_api.py get_market_outlook, background.py 3rd-step wiring,
  market.py route, dev_content_proxy.py new call site, frontend_config.yaml prompt
  keys). One agent — all backend files, same daily-cycle module, avoid two agents
  touching background.py concurrently.
- frontend: Third tab on `/market` page (`+page.svelte`) + `fetchOutlook()` in `api.js`.
  Wait for the backend agent's route shape (response schema) before wiring the fetch —
  sequence after backend, not parallel.
- broker: skip
- doc: Update CLAUDE.md with a dated entry (news accumulate/retention/dedup design +
  the new Market Outlook tab/table/cycle-step), matching this codebase's existing
  "Kite Console P&L sync" / "Daily MTD refresh" entry style (file:line pointers,
  invariant statement, test pointers). Update docs/specs/ if a NEWS_SPEC or similar
  exists (check first; skip if none).
- backend-test: Write/extend `test_news_daily_reset.py` (no-truncate regression,
  fingerprint tightening incl. the two-distinct-stories-not-merged case, dedup-window
  scoping, annual retention purge incl. catch-up-after-downtime),
  `test_market_news_shared_generation.py` (outlook step wiring, single-Gemini-call/day,
  prod-only gate), new `test_market_outlook.py`.
- playwright: Extend `/market` page e2e coverage for the third tab render + content.

## Tests

- pytest: yes
- svelte-check: yes
- playwright: yes

## Commit message

feat(news,market): accumulate news with tightened dedup + 2yr retention, add Gemini market-outlook tab

## Done when

- `news_headlines` is never truncated by the daily cycle — only topped up; a 2-year-old
  row is purged once a year (catch-up-safe), never daily.
- `_title_fingerprint` uses the full token set (no `[:10]` slice) + a Jaccard near-dup
  check scoped to the last 30 days; two genuinely different stories are never merged.
- `MarketOutlook` gets exactly one Gemini-generated row per day, gated the same way
  `MarketReport` already is (today's-row-exists check, background-cycle-only, no
  live-request Gemini fallback).
- `/market` renders three tabs; the outlook tab shows a qualitative thesis tied to that
  day's summary, accumulated recent news, and current positions/holdings.
- Full backend suite + coverage gates + `radon cc` clean; svelte-check 0 errors;
  vitest/playwright green.
