"""
Tests for the 2026-09 market/news scheduling redesign — news half
(commit B) — and the 2026-12 accumulate-forever redesign that supersedes
its daily truncate. Covers:

  - `_news_needs_reset_today` / `_news_mark_reset_done_today` — DB-
    persisted marker (settings table `news.last_reset_date`), read
    straight from the DB (not `settings.get_string`/`_CACHE`, which is
    loaded once at boot and won't see a same-process write).
  - `_perform_news_daily_refresh_once` (renamed off `_perform_news_reset_once`
    2026-12) — accumulate-only, NEVER truncates; cache priming (not
    invalidate), plain "news" key only (never "news_scored").
  - `_fetch_and_accumulate` no longer triggers truncation (never did) on
    the hot request path.
  - `background._daily_content_refresh_cycle` extended to cover market,
    news AND outlook in the same retry-until-08:00 loop (2026-12 adds
    outlook + the news retention purge step).
  - `background._task_news_keepwarm` — recurring 5-min interval,
    primes the plain "news" key only, TTL longer than the interval.

Five quality dimensions:
  SSOT        — one `_news_items_from_db_rows` mapping shared by the
                live path and the refresh's cache-priming path
  Correctness — the table is never wholesale-deleted; marker persists
                across a simulated "process restart" (fresh DB read, no
                in-memory state)
  Reachability — the settings.py `_OWNED_OUTSIDE_SEEDS_PREFIXES` fix is
                verified directly (marker survives `_prune_retired_keys`)
  Reuse       — `_daily_content_refresh_cycle` is the SAME function
                extended in commit A, not a parallel implementation
  UX          — "news_scored" is never touched by any background path
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


def _setting_session_ctx(row):
    session = AsyncMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none = MagicMock(return_value=row)
    session.execute = AsyncMock(return_value=exec_result)
    session.commit = AsyncMock()
    session.add = MagicMock()
    ctx = AsyncMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx, session


# ---------------------------------------------------------------------------
# _news_needs_reset_today / _news_mark_reset_done_today
# ---------------------------------------------------------------------------

class TestNewsResetMarker:
    @pytest.mark.asyncio
    async def test_no_marker_row_needs_reset(self):
        from backend.api.routes import news as n

        ctx, _s = _setting_session_ctx(None)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_needs_reset_today() is True

    @pytest.mark.asyncio
    async def test_marker_matches_today_does_not_need_reset(self):
        from backend.api.routes import news as n
        from backend.shared.helpers.date_time_utils import timestamp_indian

        row = MagicMock(value=timestamp_indian().date().isoformat())
        ctx, _s = _setting_session_ctx(row)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_needs_reset_today() is False

    @pytest.mark.asyncio
    async def test_marker_from_yesterday_needs_reset(self):
        from backend.api.routes import news as n
        from backend.shared.helpers.date_time_utils import timestamp_indian

        yesterday = (timestamp_indian() - timedelta(days=1)).date().isoformat()
        row = MagicMock(value=yesterday)
        ctx, _s = _setting_session_ctx(row)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_needs_reset_today() is True

    @pytest.mark.asyncio
    async def test_db_error_fails_safe_to_needs_reset(self):
        from backend.api.routes import news as n

        with patch.object(n, "async_session", side_effect=RuntimeError("db down")):
            assert await n._news_needs_reset_today() is True

    @pytest.mark.asyncio
    async def test_mark_reset_done_creates_row_when_absent(self):
        from backend.api.routes import news as n

        ctx, session = _setting_session_ctx(None)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            await n._news_mark_reset_done_today()

        session.add.assert_called_once()
        added_setting = session.add.call_args.args[0]
        assert added_setting.key == "news.last_reset_date"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_mark_reset_done_updates_existing_row(self):
        from backend.api.routes import news as n

        existing = MagicMock(value="2020-01-01")
        ctx, session = _setting_session_ctx(existing)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            await n._news_mark_reset_done_today()

        session.add.assert_not_called()
        assert existing.value != "2020-01-01"
        session.commit.assert_awaited_once()

    def test_marker_key_is_owned_outside_seeds(self):
        """The 'news.' prefix must be registered in
        _OWNED_OUTSIDE_SEEDS_PREFIXES, or _prune_retired_keys wipes the
        marker on every restart (re-triggering a truncate on next boot
        even when today's reset already ran)."""
        from backend.shared.helpers.settings import _OWNED_OUTSIDE_SEEDS_PREFIXES
        assert any("news.last_reset_date".startswith(p) for p in _OWNED_OUTSIDE_SEEDS_PREFIXES)


# ---------------------------------------------------------------------------
# _perform_news_daily_refresh_once (renamed off _perform_news_reset_once,
# 2026-12 accumulate-forever redesign — no truncate, ever)
# ---------------------------------------------------------------------------

class TestPerformNewsDailyRefreshOnce:
    @pytest.mark.asyncio
    async def test_capability_off_is_noop_success(self):
        from backend.api.routes import news as n

        with patch.object(n, "is_enabled", return_value=False), \
             patch.object(n, "_fetch_rss") as mock_fetch:
            ok = await n._perform_news_daily_refresh_once()

        assert ok is True
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_exception_returns_false_no_accumulate_no_marker(self):
        from backend.api.routes import news as n

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "_news_mark_reset_done_today", new=AsyncMock()) as mock_mark:
            mock_loop.return_value.run_in_executor = AsyncMock(side_effect=RuntimeError("boom"))
            ok = await n._perform_news_daily_refresh_once()

        assert ok is False
        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_fetch_returns_false_no_db_touch(self):
        from backend.api.routes import news as n

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "async_session") as mock_session_ctor, \
             patch.object(n, "_news_mark_reset_done_today", new=AsyncMock()) as mock_mark:
            mock_loop.return_value.run_in_executor = AsyncMock(return_value=[])
            ok = await n._perform_news_daily_refresh_once()

        assert ok is False
        mock_session_ctor.assert_not_called()
        mock_mark.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_successful_fetch_accumulates_marks_and_primes_plain_news_only(self):
        from backend.api.routes import news as n

        fresh_rows = [
            (datetime.now(timezone.utc), {
                "link": "https://x.example/1", "title": "Nifty rallies 2% on strong GDP data",
                "source": "example", "published_at": datetime.now(timezone.utc),
                "timestamp_display": "now",
            }),
        ]

        session = AsyncMock()
        session.commit = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        fake_response = MagicMock()

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "async_session", side_effect=lambda: ctx), \
             patch.object(n, "_accumulate_fresh_into_db", new=AsyncMock(return_value=(1, []))) as mock_acc, \
             patch.object(n, "_news_mark_reset_done_today", new=AsyncMock()) as mock_mark, \
             patch.object(n, "_build_news_response_from_db", new=AsyncMock(return_value=fake_response)), \
             patch("backend.api.cache.put") as mock_put:
            mock_loop.return_value.run_in_executor = AsyncMock(return_value=fresh_rows)
            ok = await n._perform_news_daily_refresh_once()

        assert ok is True
        # Never a whole-table delete — the shared accumulate core (purge +
        # insert) is called instead, exactly once, with the fresh rows.
        mock_acc.assert_awaited_once_with(session, fresh_rows)
        session.commit.assert_awaited_once()
        mock_mark.assert_awaited_once()
        mock_put.assert_called_once_with("news", fake_response, ttl_seconds=360)

    @pytest.mark.asyncio
    async def test_never_primes_news_scored_key(self):
        from backend.api.routes import news as n

        fresh_rows = [(datetime.now(timezone.utc), {
            "link": "https://x.example/1", "title": "Sensex hits new record high today",
            "source": "example", "published_at": datetime.now(timezone.utc),
            "timestamp_display": "now",
        })]
        session = AsyncMock()
        session.commit = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "async_session", side_effect=lambda: ctx), \
             patch.object(n, "_accumulate_fresh_into_db", new=AsyncMock(return_value=(1, []))), \
             patch.object(n, "_news_mark_reset_done_today", new=AsyncMock()), \
             patch.object(n, "_build_news_response_from_db", new=AsyncMock(return_value=MagicMock())), \
             patch("backend.api.cache.put") as mock_put:
            mock_loop.return_value.run_in_executor = AsyncMock(return_value=fresh_rows)
            await n._perform_news_daily_refresh_once()

        primed_keys = [call.args[0] for call in mock_put.call_args_list]
        assert "news_scored" not in primed_keys
        assert primed_keys == ["news"]

    @pytest.mark.asyncio
    async def test_db_exception_during_accumulate_returns_false_no_marker(self):
        """A real-DB failure mid-accumulate must not falsely mark today's
        refresh as done — same ordering guarantee the old truncate path
        had (success only after a confirmed commit)."""
        from backend.api.routes import news as n

        fresh_rows = [(datetime.now(timezone.utc), {
            "link": "https://x.example/1", "title": "Nifty rallies 2% on strong GDP data",
            "source": "example", "published_at": datetime.now(timezone.utc),
            "timestamp_display": "now",
        })]
        session = AsyncMock()
        session.commit = AsyncMock(side_effect=RuntimeError("db down"))
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "async_session", side_effect=lambda: ctx), \
             patch.object(n, "_accumulate_fresh_into_db", new=AsyncMock(return_value=(1, []))), \
             patch.object(n, "_news_mark_reset_done_today", new=AsyncMock()) as mock_mark:
            mock_loop.return_value.run_in_executor = AsyncMock(return_value=fresh_rows)
            ok = await n._perform_news_daily_refresh_once()

        assert ok is False
        mock_mark.assert_not_awaited()


def test_no_whole_table_delete_anywhere_in_news_module():
    """Source-level guard: an unconditional `delete(NewsHeadline))` (no
    `.where(...)` clause) must never appear anywhere in news.py — every
    delete in this accumulate-forever design is scoped (the '?'-title
    purge, the cross-dedupe purge, and the 2-year retention purge all
    carry a `.where(...)`)."""
    src = open("backend/api/routes/news.py").read()
    assert "delete(NewsHeadline))" not in src


# ---------------------------------------------------------------------------
# _fetch_and_accumulate no longer truncates on the hot path
# ---------------------------------------------------------------------------

def test_fetch_and_accumulate_has_no_reset_call():
    """Source-level guard — _fetch_and_accumulate must not call any
    reset/truncate helper; that responsibility moved entirely to
    _perform_news_reset_once (background-triggered only)."""
    import re
    src = open("backend/api/routes/news.py").read()
    m = re.search(r"async def _fetch_and_accumulate\b.*?(?=\nasync def |\Z)", src, re.DOTALL)
    assert m is not None
    body = m.group(0)
    assert "_maybe_reset" not in body
    assert "delete(NewsHeadline)" not in body


def test_maybe_reset_function_removed():
    """The old in-memory wall-clock reset mechanism must be fully
    retired as CODE, not left as unreachable dead code (module-level
    state + the function itself) — a mention in an explanatory comment
    about why it was retired is fine and expected."""
    src = open("backend/api/routes/news.py").read()
    assert "_last_reset: date | None" not in src
    assert "_reset_lock = threading.Lock()" not in src
    assert "async def _maybe_reset" not in src


# ---------------------------------------------------------------------------
# background._daily_content_refresh_cycle — market + news together
# ---------------------------------------------------------------------------

class TestDailyContentRefreshCycleWithNews:
    @pytest.mark.asyncio
    async def test_both_fresh_returns_immediately_no_sleep(self):
        from backend.api import background as bg

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()) as mock_market, \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock()) as mock_news, \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await bg._daily_content_refresh_cycle()

        mock_market.assert_not_called()
        mock_news.assert_not_called()
        mock_sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_only_news_stale_market_untouched(self):
        from backend.api import background as bg

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()) as mock_market, \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock(return_value=True)) as mock_news, \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await bg._daily_content_refresh_cycle()

        mock_market.assert_not_called()
        mock_news.assert_awaited_once()
        mock_sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_news_fails_retries_until_success(self):
        from backend.api import background as bg

        early_now = datetime(2026, 9, 26, 6, 0, 0)
        attempts = {"n": 0}

        async def _perform_news():
            attempts["n"] += 1
            return attempts["n"] >= 2

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_news_refresh_once", side_effect=_perform_news), \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch.object(bg, "timestamp_indian", return_value=early_now), \
             patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await bg._daily_content_refresh_cycle()

        assert attempts["n"] == 2
        mock_sleep.assert_awaited_once_with(30 * 60)

    @pytest.mark.asyncio
    async def test_gives_up_after_0800_with_mixed_done_states(self):
        from backend.api import background as bg

        late_now = datetime(2026, 9, 26, 8, 1, 0)
        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch.object(bg, "timestamp_indian", return_value=late_now), \
             patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            await bg._daily_content_refresh_cycle()

        mock_sleep.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_retention_purge_runs_even_when_all_three_already_done(self):
        """The purge must run on EVERY pass, including the fast-path pass
        where market/news/outlook are all already fresh — otherwise it
        would never run at all on a day where nothing else needs work."""
        from backend.api import background as bg

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock()), \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=True)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()) as mock_purge, \
             patch("asyncio.sleep", new=AsyncMock()):
            await bg._daily_content_refresh_cycle()

        mock_purge.assert_awaited_once()


# ---------------------------------------------------------------------------
# background._task_news_keepwarm
# ---------------------------------------------------------------------------

class TestTaskNewsKeepwarm:
    @pytest.mark.asyncio
    async def test_one_iteration_primes_plain_news_key_with_360s_ttl(self):
        from backend.api import background as bg

        fake_response = MagicMock()

        call_count = {"n": 0}

        async def _sleep_side_effect(_secs):
            call_count["n"] += 1
            if call_count["n"] >= 1:
                raise asyncio.CancelledError()

        with patch("backend.api.routes.news._fetch_and_accumulate",
                   new=AsyncMock(return_value=fake_response)), \
             patch("backend.api.cache.put") as mock_put, \
             patch("asyncio.sleep", new=AsyncMock(side_effect=_sleep_side_effect)):
            with pytest.raises(asyncio.CancelledError):
                await bg._task_news_keepwarm()

        mock_put.assert_called_once_with("news", fake_response, ttl_seconds=360)

    @pytest.mark.asyncio
    async def test_fetch_exception_does_not_crash_loop(self):
        from backend.api import background as bg

        async def _sleep_raises(_secs):
            raise asyncio.CancelledError()

        with patch("backend.api.routes.news._fetch_and_accumulate",
                   new=AsyncMock(side_effect=RuntimeError("rss down"))), \
             patch("backend.api.cache.put") as mock_put, \
             patch("asyncio.sleep", new=AsyncMock(side_effect=_sleep_raises)):
            with pytest.raises(asyncio.CancelledError):
                await bg._task_news_keepwarm()

        mock_put.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_response_is_not_primed(self):
        """_fetch_and_accumulate returns items=[] on a DB read failure —
        priming that for 360s would freeze the news feed BLANK for six
        minutes (CLAUDE.md's staleness-freeze rule: never silently
        collapse to empty). An empty result must skip cache.put entirely,
        leaving whatever the route's own cache/DB-fallback already has."""
        from backend.api.schemas import NewsResponse
        from backend.api import background as bg

        empty_response = NewsResponse(items=[], refreshed_at="now")

        async def _sleep_raises(_secs):
            raise asyncio.CancelledError()

        with patch("backend.api.routes.news._fetch_and_accumulate",
                   new=AsyncMock(return_value=empty_response)), \
             patch("backend.api.cache.put") as mock_put, \
             patch("asyncio.sleep", new=AsyncMock(side_effect=_sleep_raises)):
            with pytest.raises(asyncio.CancelledError):
                await bg._task_news_keepwarm()

        mock_put.assert_not_called()

    @pytest.mark.asyncio
    async def test_primed_entry_outlives_route_60s_ttl(self):
        """Integration-level stand-in for the "no visitor hits a cold
        cache within the keep-warm window" latency requirement: the
        360s cache.put TTL must still be valid past 60s (the news
        route's OWN get_or_fetch ttl_seconds) — i.e. a slightly-delayed
        keep-warm cycle never lets the primed entry expire before the
        next one runs 5 minutes later."""
        import time as _time_mod
        from backend.api.cache import get_or_fetch, put as cache_put, invalidate_all

        invalidate_all()
        try:
            fake_response = MagicMock()
            cache_put("news", fake_response, ttl_seconds=360)

            real_monotonic = _time_mod.monotonic
            with patch.object(_time_mod, "monotonic", return_value=real_monotonic() + 120):
                fetcher_calls = {"n": 0}

                def _fetcher():
                    fetcher_calls["n"] += 1
                    return "live-fetched"

                result = await get_or_fetch("news", _fetcher, ttl_seconds=60)

            assert result is fake_response, (
                "The primed entry (360s TTL) must still be valid 120s later, "
                "even though the route's own get_or_fetch call uses a 60s TTL"
            )
            assert fetcher_calls["n"] == 0
        finally:
            invalidate_all()


class TestFeedListPruning:
    """2026-09-27: Moneycontrol RSS pruned — every checked endpoint
    (marketreports.xml, business.xml, latestnews.xml, results.xml,
    economy.xml, buzzingstocks.xml, MCtopnews.xml) returned HTTP 200 but
    served frozen content (identically dated 23 Apr 2024, one frozen
    since 2016) — Moneycontrol abandoned their RSS infrastructure
    site-wide, verified directly against the live endpoints, not
    assumed. Regression guard: don't silently re-add a moneycontrol.com
    URL without re-verifying it's actually live again."""

    def test_moneycontrol_not_in_feed_list(self):
        from backend.api.routes.news import _FEEDS

        assert not any("moneycontrol.com" in url for url in _FEEDS), (
            "moneycontrol.com RSS endpoints were pruned 2026-09-27 as "
            "dead (frozen since 23 Apr 2024 across every checked path) — "
            "verify they're genuinely live again before re-adding"
        )

    def test_feed_list_still_has_multiple_working_sources(self):
        """Pruning one dead source must not leave the news feed
        under-sourced — still expect several independent outlets."""
        from backend.api.routes.news import _FEEDS

        assert len(_FEEDS) >= 5, (
            f"Expected at least 5 configured feeds after pruning dead "
            f"sources, got {len(_FEEDS)}: {_FEEDS}"
        )


# ---------------------------------------------------------------------------
# A2 — tightened fingerprint (full token set, no 10-token truncation) +
# Jaccard near-duplicate detection
# ---------------------------------------------------------------------------

class TestTightenedFingerprint:
    def test_title_fingerprint_no_longer_truncates_to_ten_tokens(self):
        """Regression guard for the OLD `sorted(set(keyed))[:10]` bug: two
        titles differing only in an 11th informative token that happens to
        sort LAST alphabetically used to collapse to the SAME fingerprint
        (merging two different stories). The new fingerprint must tell
        them apart."""
        from backend.api.routes import news as n

        title_a = (
            "alpha bravo charlie delta echo foxtrot golf hotel india "
            "juliet zylon"
        )
        title_b = (
            "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
        )

        # The OLD behaviour (for documentation/contrast only — not calling
        # removed code): truncating the sorted token set to 10 would have
        # made these equal.
        old_fp_a = ' '.join(sorted(n._title_tokens(title_a))[:10])
        old_fp_b = ' '.join(sorted(n._title_tokens(title_b))[:10])
        assert old_fp_a == old_fp_b, "sanity check: the old bug must reproduce here"

        assert n._title_fingerprint(title_a) != n._title_fingerprint(title_b)

    def test_title_tokens_excludes_stop_words_and_short_tokens(self):
        from backend.api.routes import news as n

        tokens = n._title_tokens("The market and stocks today, up 2% on GDP")
        assert "the" not in tokens
        assert "and" not in tokens
        assert "2" not in tokens  # < 3 chars, excluded by the regex
        assert "gdp" in tokens
        assert "market" not in tokens  # in _STOP_TOKENS

    def test_title_fingerprint_is_order_independent(self):
        from backend.api.routes import news as n

        a = n._title_fingerprint("Nifty rallies on strong GDP data today")
        b = n._title_fingerprint("GDP data today strong on Nifty rallies")
        assert a == b


class TestJaccardSimilarity:
    def test_identical_sets_give_similarity_one(self):
        from backend.api.routes import news as n

        s = frozenset({"a", "b", "c"})
        assert n._jaccard_similarity(s, s) == 1.0

    def test_disjoint_sets_give_similarity_zero(self):
        from backend.api.routes import news as n

        assert n._jaccard_similarity(frozenset({"a"}), frozenset({"b"})) == 0.0

    def test_empty_sets_never_match(self):
        from backend.api.routes import news as n

        assert n._jaccard_similarity(frozenset(), frozenset()) == 0.0
        assert n._jaccard_similarity(frozenset(), frozenset({"a"})) == 0.0

    def test_partial_overlap_ratio(self):
        from backend.api.routes import news as n

        a = frozenset({"a", "b", "c", "d"})
        b = frozenset({"a", "b", "e", "f"})
        # intersection={a,b}=2, union={a,b,c,d,e,f}=6 -> 1/3
        assert n._jaccard_similarity(a, b) == pytest.approx(1 / 3)

    def test_near_duplicate_detects_reworded_same_event(self):
        """Two headlines covering the identical real-world event, worded
        differently enough to miss the exact fingerprint, must still be
        caught as a near-duplicate (Jaccard >= threshold)."""
        from backend.api.routes import news as n

        existing = "Nifty 50 surges past 25000 on strong FII inflows today session"
        near_dup = "Nifty 50 surges past 25000 points amid strong FII inflows this session"

        toks_existing = n._title_tokens(existing)
        toks_near_dup = n._title_tokens(near_dup)
        assert n._title_fingerprint(existing) != n._title_fingerprint(near_dup)
        assert n._is_near_duplicate(toks_near_dup, [toks_existing]) is True

    def test_dissimilar_headlines_are_not_near_duplicates(self):
        from backend.api.routes import news as n

        a = n._title_tokens("Nifty 50 surges past 25000 on strong FII inflows today session")
        b = n._title_tokens("RBI holds repo rate steady amid inflation concerns this quarter")
        assert n._is_near_duplicate(b, [a]) is False

    def test_empty_tokens_never_flagged_as_near_duplicate(self):
        from backend.api.routes import news as n

        assert n._is_near_duplicate(frozenset(), [frozenset({"a", "b"})]) is False


# ---------------------------------------------------------------------------
# A3 — scoped dedup/cross-reference window
# ---------------------------------------------------------------------------

class _FakeExecResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def scalars(self):
        rows = self._rows

        class _Scalars:
            def all(self):
                return rows

        return _Scalars()

    def __iter__(self):
        return iter(self._rows)


class TestPurgeStaleDbRowsWindowScoping:
    @pytest.mark.asyncio
    async def test_both_statements_scoped_to_dedup_window(self):
        """Both the '?'-title purge and the cross-dedupe SELECT must carry
        a `published_at` comparison in their compiled SQL — the OLD
        `_purge_stale_db_rows` delete had no such clause at all (a
        genuine whole-history scan/delete on every call)."""
        from backend.api.routes import news as n

        captured_sql = []

        class FakeSession:
            async def execute(self, stmt):
                captured_sql.append(str(stmt))
                return _FakeExecResult([])

        await n._purge_stale_db_rows(FakeSession())

        assert len(captured_sql) == 2  # '?' delete, then the window SELECT
        assert all("published_at" in sql for sql in captured_sql)

    @pytest.mark.asyncio
    async def test_returns_token_sets_for_surviving_window_rows(self):
        from backend.api.routes import news as n

        rows = [
            ("https://x.example/1", "Nifty rallies 2% on strong GDP data today"),
            ("https://x.example/2", "Sensex hits new record high this session"),
        ]

        class FakeSession:
            def __init__(self):
                self._call = 0

            async def execute(self, stmt):
                self._call += 1
                if self._call == 1:
                    return _FakeExecResult([])  # the '?' delete
                return _FakeExecResult(rows)     # the window SELECT

        stale_links, seen_fps, seen_token_sets = await n._purge_stale_db_rows(FakeSession())

        assert stale_links == []
        assert len(seen_fps) == 2
        assert len(seen_token_sets) == 2
        assert all(isinstance(ts, frozenset) for ts in seen_token_sets)

    @pytest.mark.asyncio
    async def test_noisy_and_duplicate_window_rows_are_purged(self):
        from backend.api.routes import news as n

        rows = [
            ("https://x.example/dup1", "Nifty rallies 2% on strong GDP data today"),
            ("https://x.example/dup2", "Nifty rallies 2% on strong GDP data today"),
            ("https://x.example/noise", "Bollywood horoscope rashifal for today"),
        ]

        class FakeSession:
            def __init__(self):
                self._call = 0
                self.deleted_links = None

            async def execute(self, stmt):
                self._call += 1
                if self._call == 1:
                    return _FakeExecResult([])
                if self._call == 2:
                    return _FakeExecResult(rows)
                # the stale-links delete
                self.deleted_links = str(stmt)
                return _FakeExecResult([])

        session = FakeSession()
        stale_links, seen_fps, _ = await n._purge_stale_db_rows(session)

        assert "https://x.example/dup2" in stale_links  # exact duplicate of dup1
        assert "https://x.example/noise" in stale_links  # noise-filtered
        assert "https://x.example/dup1" not in stale_links
        assert len(seen_fps) == 1


class TestInsertNewHeadlinesJaccardDedup:
    @pytest.mark.asyncio
    async def test_near_duplicate_wording_is_skipped_against_window(self):
        from backend.api.routes import news as n

        class FakeSession:
            def __init__(self):
                self.added = []

            async def execute(self, _stmt):
                return _FakeExecResult([])  # no existing links

            def add(self, obj):
                self.added.append(obj)

        existing_title = "Nifty 50 surges past 25000 on strong FII inflows today session"
        seen_fps = {n._title_fingerprint(existing_title)}
        seen_token_sets = [n._title_tokens(existing_title)]

        near_dup_title = "Nifty 50 surges past 25000 points amid strong FII inflows this session"
        fresh = [(datetime.now(timezone.utc), {
            "link": "https://x.example/near-dup",
            "title": near_dup_title, "source": "ex",
            "published_at": datetime.now(timezone.utc), "timestamp_display": "now",
        })]

        session = FakeSession()
        added = await n._insert_new_headlines(session, fresh, [], seen_fps, seen_token_sets)

        assert added == 0
        assert session.added == []

    @pytest.mark.asyncio
    async def test_within_batch_near_duplicates_are_also_caught(self):
        """Two near-duplicate items in the SAME fresh batch — the second
        must be skipped against the first, which `_insert_new_headlines`
        appends to `seen_token_sets` as it goes."""
        from backend.api.routes import news as n

        class FakeSession:
            def __init__(self):
                self.added = []

            async def execute(self, _stmt):
                return _FakeExecResult([])

            def add(self, obj):
                self.added.append(obj)

        now = datetime.now(timezone.utc)
        fresh = [
            (now, {
                "link": "https://x.example/a",
                "title": "Nifty 50 surges past 25000 on strong FII inflows today session",
                "source": "ex", "published_at": now, "timestamp_display": "now",
            }),
            (now, {
                "link": "https://x.example/b",
                "title": "Nifty 50 surges past 25000 points amid strong FII inflows this session",
                "source": "ex", "published_at": now, "timestamp_display": "now",
            }),
        ]

        session = FakeSession()
        added = await n._insert_new_headlines(session, fresh, [], set(), [])

        assert added == 1
        assert len(session.added) == 1

    @pytest.mark.asyncio
    async def test_dissimilar_items_are_both_inserted(self):
        from backend.api.routes import news as n

        class FakeSession:
            def __init__(self):
                self.added = []

            async def execute(self, _stmt):
                return _FakeExecResult([])

            def add(self, obj):
                self.added.append(obj)

        now = datetime.now(timezone.utc)
        fresh = [
            (now, {
                "link": "https://x.example/a",
                "title": "Nifty 50 surges past 25000 on strong FII inflows today session",
                "source": "ex", "published_at": now, "timestamp_display": "now",
            }),
            (now, {
                "link": "https://x.example/b",
                "title": "RBI holds repo rate steady amid inflation concerns this quarter",
                "source": "ex", "published_at": now, "timestamp_display": "now",
            }),
        ]

        session = FakeSession()
        added = await n._insert_new_headlines(session, fresh, [], set(), [])

        assert added == 2
        assert len(session.added) == 2


# ---------------------------------------------------------------------------
# A4 — display window (7 days) on the two visitor-facing reads
# ---------------------------------------------------------------------------

class TestDisplayWindow:
    def test_display_window_start_is_seven_days_before_now(self):
        from backend.api.routes import news as n

        before = datetime.now(timezone.utc) - timedelta(days=n._DISPLAY_WINDOW_DAYS)
        ws = n._display_window_start()
        after = datetime.now(timezone.utc) - timedelta(days=n._DISPLAY_WINDOW_DAYS)
        assert before <= ws <= after

    @pytest.mark.asyncio
    async def test_build_news_response_from_db_filters_by_display_window(self):
        from backend.api.routes import news as n

        captured_sql = []
        session = AsyncMock()

        async def _execute(stmt):
            captured_sql.append(str(stmt))
            result = MagicMock()
            # Non-empty on the FIRST (windowed) call so the fallback path
            # below is not triggered — this test is only about the
            # window filter being present, not the fallback behaviour.
            result.scalars.return_value.all.return_value = (
                [MagicMock()] if len(captured_sql) == 1 else []
            )
            return result

        session.execute = AsyncMock(side_effect=_execute)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "async_session", side_effect=lambda: ctx):
            resp = await n._build_news_response_from_db()

        assert len(captured_sql) == 1
        assert "published_at" in captured_sql[0]
        assert resp.stale is False
        assert resp.source == "live"

    def test_dedup_window_is_wider_than_display_window(self):
        """Sanity-check the two constants' ordering: the dedup comparison
        window (30d) must be wider than the display window (7d) — a
        headline just outside the display window must still be usable to
        catch a duplicate republished within days."""
        from backend.api.routes import news as n

        assert n._DEDUP_WINDOW_DAYS > n._DISPLAY_WINDOW_DAYS


class TestDisplayWindowFallback:
    """When the 7-day display window is genuinely empty (every feed has
    failed for a week+, or dev's own table predates the 2026-09 shared-
    generation migration and has nothing recent), the feed must still
    show the latest available headlines — never collapse to blank —
    with an explicit `stale=True, source='snapshot-fallback'` marker."""

    @pytest.mark.asyncio
    async def test_query_display_rows_falls_back_when_window_empty(self):
        from backend.api.routes import news as n

        old_row = MagicMock()
        call_count = {"n": 0}

        class FakeSession:
            async def execute(self, _stmt):
                call_count["n"] += 1
                result = MagicMock()
                if call_count["n"] == 1:
                    result.scalars.return_value.all.return_value = []
                else:
                    result.scalars.return_value.all.return_value = [old_row]
                return result

        db_items, used_fallback = await n._query_display_rows(FakeSession())

        assert call_count["n"] == 2
        assert used_fallback is True
        assert db_items == [old_row]

    @pytest.mark.asyncio
    async def test_query_display_rows_no_fallback_when_window_has_rows(self):
        from backend.api.routes import news as n

        recent_row = MagicMock()
        call_count = {"n": 0}

        class FakeSession:
            async def execute(self, _stmt):
                call_count["n"] += 1
                result = MagicMock()
                result.scalars.return_value.all.return_value = [recent_row]
                return result

        db_items, used_fallback = await n._query_display_rows(FakeSession())

        assert call_count["n"] == 1  # never reaches the fallback query
        assert used_fallback is False
        assert db_items == [recent_row]

    @pytest.mark.asyncio
    async def test_build_news_response_from_db_marks_stale_on_fallback(self):
        from backend.api.routes import news as n

        old_row = MagicMock(
            title="old headline", link="l", source="s", timestamp_display="old ts",
        )
        call_count = {"n": 0}
        session = AsyncMock()

        async def _execute(_stmt):
            call_count["n"] += 1
            result = MagicMock()
            result.scalars.return_value.all.return_value = [] if call_count["n"] == 1 else [old_row]
            return result

        session.execute = AsyncMock(side_effect=_execute)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "async_session", side_effect=lambda: ctx):
            resp = await n._build_news_response_from_db()

        assert len(resp.items) == 1
        assert resp.stale is True
        assert resp.source == "snapshot-fallback"

    @pytest.mark.asyncio
    async def test_fetch_and_accumulate_marks_stale_on_fallback(self):
        """The hot request path must get the same guarantee as the
        reset's cache-priming path — never silently blank on a dead
        feed, same CLAUDE.md staleness-freeze rule."""
        from backend.api.routes import news as n

        old_row = MagicMock(
            title="old headline", link="l", source="s", timestamp_display="old ts",
        )
        call_count = {"n": 0}
        session = AsyncMock()
        session.commit = AsyncMock()

        async def _execute(_stmt):
            call_count["n"] += 1
            result = MagicMock()
            result.scalars.return_value.all.return_value = [] if call_count["n"] == 1 else [old_row]
            return result

        session.execute = AsyncMock(side_effect=_execute)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "is_enabled", return_value=True), \
             patch("asyncio.get_running_loop") as mock_loop, \
             patch.object(n, "async_session", side_effect=lambda: ctx), \
             patch.object(n, "_accumulate_fresh_into_db", new=AsyncMock(return_value=(0, []))):
            mock_loop.return_value.run_in_executor = AsyncMock(return_value=[])
            resp = await n._fetch_and_accumulate()

        assert len(resp.items) == 1
        assert resp.stale is True
        assert resp.source == "snapshot-fallback"


# ---------------------------------------------------------------------------
# A5 — 2-year rolling retention purge
# ---------------------------------------------------------------------------

class TestNewsRetentionPurge:
    def test_retention_cutoff_is_two_years_before_now(self):
        from backend.api.routes import news as n

        now_ist = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
        cutoff = n._retention_cutoff(now_ist)
        assert cutoff.year == now_ist.year - n._NEWS_RETENTION_YEARS
        assert cutoff.month == now_ist.month
        assert cutoff.day == now_ist.day

    def test_retention_cutoff_handles_feb_29_leap_day(self):
        """now_ist on Feb 29 of a leap year, minus 2 years, lands on a
        non-leap year — must fall back to Feb 28, not raise ValueError."""
        from backend.api.routes import news as n

        now_ist = datetime(2028, 2, 29, 12, 0, 0, tzinfo=timezone.utc)
        cutoff = n._retention_cutoff(now_ist)
        assert cutoff.year == 2026
        assert cutoff.month == 2
        assert cutoff.day == 28

    @pytest.mark.asyncio
    async def test_no_marker_row_needs_purge(self):
        from backend.api.routes import news as n

        ctx, _s = _setting_session_ctx(None)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_retention_purge_needed() is True

    @pytest.mark.asyncio
    async def test_marker_matching_current_year_does_not_need_purge(self):
        from backend.api.routes import news as n
        from backend.shared.helpers.date_time_utils import timestamp_indian

        row = MagicMock(value=str(timestamp_indian().year))
        ctx, _s = _setting_session_ctx(row)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_retention_purge_needed() is False

    @pytest.mark.asyncio
    async def test_marker_from_last_year_needs_purge(self):
        from backend.api.routes import news as n
        from backend.shared.helpers.date_time_utils import timestamp_indian

        row = MagicMock(value=str(timestamp_indian().year - 1))
        ctx, _s = _setting_session_ctx(row)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            assert await n._news_retention_purge_needed() is True

    @pytest.mark.asyncio
    async def test_db_error_fails_safe_to_needed(self):
        from backend.api.routes import news as n

        with patch.object(n, "async_session", side_effect=RuntimeError("db down")):
            assert await n._news_retention_purge_needed() is True

    @pytest.mark.asyncio
    async def test_mark_purge_done_creates_row_when_absent(self):
        from backend.api.routes import news as n

        ctx, session = _setting_session_ctx(None)
        with patch.object(n, "async_session", side_effect=lambda: ctx):
            await n._news_mark_retention_purge_done()

        session.add.assert_called_once()
        added_setting = session.add.call_args.args[0]
        assert added_setting.key == "news.last_retention_purge_year"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_purge_not_needed_is_a_noop(self):
        from backend.api.routes import news as n

        with patch.object(n, "_news_retention_purge_needed", new=AsyncMock(return_value=False)), \
             patch.object(n, "async_session") as mock_session_ctor:
            await n._perform_news_retention_purge_once()

        mock_session_ctor.assert_not_called()

    @pytest.mark.asyncio
    async def test_successful_purge_deletes_and_marks(self):
        from backend.api.routes import news as n

        session = AsyncMock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(n, "_news_retention_purge_needed", new=AsyncMock(return_value=True)), \
             patch.object(n, "async_session", side_effect=lambda: ctx), \
             patch.object(n, "_news_mark_retention_purge_done", new=AsyncMock()) as mock_mark:
            await n._perform_news_retention_purge_once()

        session.execute.assert_awaited_once()
        session.commit.assert_awaited_once()
        mock_mark.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delete_failure_never_raises_and_skips_marker(self):
        from backend.api.routes import news as n

        with patch.object(n, "_news_retention_purge_needed", new=AsyncMock(return_value=True)), \
             patch.object(n, "async_session", side_effect=RuntimeError("db down")), \
             patch.object(n, "_news_mark_retention_purge_done", new=AsyncMock()) as mock_mark:
            await n._perform_news_retention_purge_once()  # must not raise

        mock_mark.assert_not_awaited()
