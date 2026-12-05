"""
Tests for Part C (2026-12) — the new "Market Outlook" Gemini-generated
daily content, same id=1-upsert/DB-read-only shape as MarketReport/
`/api/market`, but:

  - generated ONLY from inside the background daily content-refresh
    cycle, AFTER that day's MarketReport + news have both refreshed
    (the outlook prompt consumes their content as input);
  - the live `/api/market/outlook` route is DB-read-only — no
    live-Gemini fallback branch, unlike `/api/market`'s `_db_or_gemini`;
  - there is no YAML static fallback for this content — `get_market_outlook`
    returns None on every failure.

Covers: `genai_api.get_market_outlook`, `background._outlook_needs_refresh_today`
/ `_load_outlook_from_db` / `_save_outlook_to_db` / `_save_outlook_row` /
`_todays_market_report_content` / `_perform_outlook_refresh_once` /
`_attempt_outlook_refresh_if_ready`, `routes.market._db_only_outlook`, the
`MarketOutlook` model, and the `MarketOutlookResponse` schema.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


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
# MarketOutlookResponse schema + MarketOutlook model
# ---------------------------------------------------------------------------

def test_market_outlook_response_defaults_to_live():
    from backend.api.schemas import MarketOutlookResponse

    resp = MarketOutlookResponse(content="x", cycle_date="d", refreshed_at="r")
    assert resp.stale is False
    assert resp.source == "live"


def test_market_outlook_model_table_name_and_shape():
    from backend.api.models import MarketOutlook

    assert MarketOutlook.__tablename__ == "market_outlook"
    cols = {c.name for c in MarketOutlook.__table__.columns}
    assert cols == {"id", "content", "cycle_date", "refreshed_at", "generated_at"}


def test_market_outlook_registered_for_create_tables():
    """`MarketOutlook` must be imported inside `_migrate_create_tables` (or
    already registered on `Base.metadata` some other way) so a brand-new
    DB actually gets the table — a model defined but never imported
    anywhere before `create_all()` runs would silently never be created."""
    src = open("backend/api/database.py").read()
    assert "MarketOutlook" in src


# ---------------------------------------------------------------------------
# frontend_config.yaml — real config keys (not monkeypatched) must exist
# and carry the substitution placeholders get_market_outlook relies on
# ---------------------------------------------------------------------------

def test_real_config_has_outlook_prompt_keys_with_required_placeholders():
    """The genai_api tests below all monkeypatch `ramboq_config`, so they
    never catch a missing/corrupted real YAML key — this test reads the
    actual `frontend_config.yaml` the app loads at import time."""
    from backend.shared.helpers.utils import ramboq_config

    assert "genai_outlook_system_msg" in ramboq_config
    assert "genai_outlook_user_msg" in ramboq_config
    assert ramboq_config["genai_outlook_system_msg"].strip()
    user_msg = ramboq_config["genai_outlook_user_msg"]
    assert "{{PORTFOLIO_SYMBOLS}}" in user_msg
    assert "{{MARKET_REPORT}}" in user_msg
    assert "{{RECENT_HEADLINES}}" in user_msg
    # Qualitative-only constraint must survive edits to this prompt.
    assert "price" in ramboq_config["genai_outlook_system_msg"].lower()


# ---------------------------------------------------------------------------
# genai_api.get_market_outlook
# ---------------------------------------------------------------------------

class TestGetMarketOutlook:
    def test_capability_off_returns_none(self):
        from backend.shared.helpers import genai_api

        with patch.object(genai_api, "is_enabled", return_value=False), \
             patch.object(genai_api, "genai") as mock_genai:
            result = genai_api.get_market_outlook("some market report", ["headline 1"])

        assert result is None
        mock_genai.Client.assert_not_called()

    def test_empty_gemini_response_returns_none(self):
        from backend.shared.helpers import genai_api

        mock_client = MagicMock()
        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "genai") as mock_genai, \
             patch.object(genai_api, "secrets", {"gemini_api_key": "x"}), \
             patch.object(genai_api, "ramboq_config", {
                 "genai_outlook_system_msg": "sys",
                 "genai_outlook_user_msg": "user {{PORTFOLIO_SYMBOLS}} {{MARKET_REPORT}} {{RECENT_HEADLINES}}",
                 "genai_model": "gemini-2.5-flash",
                 "genai_temperature": 0.8,
                 "genai_max_tokens": 8000,
             }), \
             patch.object(genai_api, "_get_portfolio_details", return_value=("(none)", [])), \
             patch.object(genai_api, "_generate_content") as mock_gen:
            mock_genai.Client.return_value = mock_client
            mock_gen.return_value = MagicMock(text="")
            result = genai_api.get_market_outlook("market report text", ["h1"])

        assert result is None

    def test_exception_returns_none(self):
        from backend.shared.helpers import genai_api

        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "genai") as mock_genai:
            mock_genai.Client.side_effect = RuntimeError("boom")
            result = genai_api.get_market_outlook("market report text", ["h1"])

        assert result is None

    def test_success_substitutes_market_report_and_headlines_into_prompt(self):
        from backend.shared.helpers import genai_api

        captured = {}

        def _fake_generate_content(client, **kwargs):
            captured["kwargs"] = kwargs
            return MagicMock(text="**Outlook** text with *emphasis*")

        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "genai") as mock_genai, \
             patch.object(genai_api, "secrets", {"gemini_api_key": "x"}), \
             patch.object(genai_api, "ramboq_config", {
                 "genai_outlook_system_msg": "SYS_MSG",
                 "genai_outlook_user_msg": (
                     "portfolio: {{PORTFOLIO_SYMBOLS}}\n"
                     "report: {{MARKET_REPORT}}\n"
                     "headlines: {{RECENT_HEADLINES}}"
                 ),
                 "genai_model": "gemini-2.5-flash",
                 "genai_temperature": 0.8,
                 "genai_max_tokens": 8000,
             }), \
             patch.object(genai_api, "_get_portfolio_details", return_value=("qty=1 NIFTY", ["NIFTY"])), \
             patch.object(genai_api, "_generate_content", side_effect=_fake_generate_content):
            mock_genai.Client.return_value = MagicMock()
            result = genai_api.get_market_outlook(
                "TODAY'S MARKET REPORT CONTENT",
                ["Headline One", "Headline Two"],
            )

        assert result == "Outlook text with emphasis"
        prompt = captured["kwargs"]["contents"]
        assert "TODAY'S MARKET REPORT CONTENT" in prompt
        assert "Headline One" in prompt
        assert "qty=1 NIFTY" in prompt
        assert captured["kwargs"]["config"].system_instruction == "SYS_MSG"

    def test_no_market_report_substitutes_placeholder(self):
        from backend.shared.helpers import genai_api

        captured = {}

        def _fake_generate_content(client, **kwargs):
            captured["kwargs"] = kwargs
            return MagicMock(text="some outlook")

        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "genai") as mock_genai, \
             patch.object(genai_api, "secrets", {"gemini_api_key": "x"}), \
             patch.object(genai_api, "ramboq_config", {
                 "genai_outlook_system_msg": "SYS",
                 "genai_outlook_user_msg": "report: {{MARKET_REPORT}}",
                 "genai_model": "gemini-2.5-flash",
                 "genai_temperature": 0.8,
                 "genai_max_tokens": 8000,
             }), \
             patch.object(genai_api, "_get_portfolio_details", return_value=("(none)", [])), \
             patch.object(genai_api, "_generate_content", side_effect=_fake_generate_content):
            mock_genai.Client.return_value = MagicMock()
            genai_api.get_market_outlook(None, None)

        assert "(no market report available)" in captured["kwargs"]["contents"]


# ---------------------------------------------------------------------------
# background._outlook_needs_refresh_today
# ---------------------------------------------------------------------------

class TestOutlookNeedsRefreshToday:
    @pytest.mark.asyncio
    async def test_no_row_needs_refresh(self):
        from backend.api import background as bg

        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=None)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            assert await bg._outlook_needs_refresh_today() is True

    @pytest.mark.asyncio
    async def test_row_generated_today_does_not_need_refresh(self):
        from backend.api import background as bg
        from backend.shared.helpers.date_time_utils import timestamp_indian, INDIAN_TIMEZONE

        now_ist = timestamp_indian()
        row = MagicMock(generated_at=now_ist.astimezone(timezone.utc))

        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=row)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            assert await bg._outlook_needs_refresh_today() is False

    @pytest.mark.asyncio
    async def test_row_generated_yesterday_needs_refresh(self):
        from backend.api import background as bg
        from backend.shared.helpers.date_time_utils import timestamp_indian

        yesterday = timestamp_indian() - timedelta(days=1)
        row = MagicMock(generated_at=yesterday.astimezone(timezone.utc))

        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=row)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            assert await bg._outlook_needs_refresh_today() is True

    @pytest.mark.asyncio
    async def test_db_error_fails_safe_to_needs_refresh(self):
        from backend.api import background as bg

        with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
            assert await bg._outlook_needs_refresh_today() is True


# ---------------------------------------------------------------------------
# background._load_outlook_from_db
# ---------------------------------------------------------------------------

class TestLoadOutlookFromDb:
    @pytest.mark.asyncio
    async def test_no_row_returns_none(self):
        from backend.api import background as bg

        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=None)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            result = await bg._load_outlook_from_db()

        assert result is None

    @pytest.mark.asyncio
    async def test_row_present_returns_response(self):
        from backend.api import background as bg

        row = MagicMock(
            content="Outlook content", cycle_date="2026-12-04",
            generated_at=datetime.now(timezone.utc),
        )
        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=row)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            result = await bg._load_outlook_from_db()

        assert result.content == "Outlook content"
        assert result.cycle_date == "2026-12-04"

    @pytest.mark.asyncio
    async def test_db_error_returns_none(self):
        from backend.api import background as bg

        with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
            result = await bg._load_outlook_from_db()

        assert result is None


# ---------------------------------------------------------------------------
# background._save_outlook_to_db / _save_outlook_row
# ---------------------------------------------------------------------------

class TestSaveOutlookToDb:
    @pytest.mark.asyncio
    async def test_creates_row_when_absent(self):
        from backend.api import background as bg
        from backend.api.schemas import MarketOutlookResponse

        resp = MarketOutlookResponse(content="new content", cycle_date="d", refreshed_at="now")

        session = AsyncMock()
        session.get = AsyncMock(return_value=None)
        session.commit = AsyncMock()
        session.add = MagicMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        async def _no_main_loop():
            from backend.api.persistence import write_queue
            return None

        with patch("backend.api.database.async_session", side_effect=lambda: ctx), \
             patch("backend.api.persistence.write_queue.get_main_loop", return_value=None):
            await bg._save_outlook_to_db(resp)

        session.add.assert_called_once()
        added = session.add.call_args.args[0]
        assert added.content == "new content"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_updates_existing_row(self):
        from backend.api import background as bg
        from backend.api.schemas import MarketOutlookResponse

        resp = MarketOutlookResponse(content="updated content", cycle_date="d2", refreshed_at="now2")

        existing_row = MagicMock()
        session = AsyncMock()
        session.get = AsyncMock(return_value=existing_row)
        session.commit = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx), \
             patch("backend.api.persistence.write_queue.get_main_loop", return_value=None):
            await bg._save_outlook_to_db(resp)

        assert existing_row.content == "updated content"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_db_failure_is_swallowed_never_raises(self):
        from backend.api import background as bg
        from backend.api.schemas import MarketOutlookResponse

        resp = MarketOutlookResponse(content="x", cycle_date="d", refreshed_at="now")

        with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")), \
             patch("backend.api.persistence.write_queue.get_main_loop", return_value=None):
            await bg._save_outlook_to_db(resp)  # must not raise


# ---------------------------------------------------------------------------
# background._todays_market_report_content
# ---------------------------------------------------------------------------

class TestTodaysMarketReportContent:
    @pytest.mark.asyncio
    async def test_no_row_returns_none(self):
        from backend.api import background as bg

        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=None)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            assert await bg._todays_market_report_content() is None

    @pytest.mark.asyncio
    async def test_row_generated_today_returns_content(self):
        from backend.api import background as bg
        from backend.shared.helpers.date_time_utils import timestamp_indian

        row = MagicMock(content="today's report", generated_at=timestamp_indian().astimezone(timezone.utc))
        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=row)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            result = await bg._todays_market_report_content()

        assert result == "today's report"

    @pytest.mark.asyncio
    async def test_row_generated_yesterday_returns_none(self):
        """The outlook must only ever be generated from TODAY's market
        report, never a stale one — `_save_market_to_db` swallows save
        failures, so the DB row could legitimately still be yesterday's."""
        from backend.api import background as bg
        from backend.shared.helpers.date_time_utils import timestamp_indian

        yesterday = timestamp_indian() - timedelta(days=1)
        row = MagicMock(content="stale report", generated_at=yesterday.astimezone(timezone.utc))
        session_cm = AsyncMock()
        session_cm.get = AsyncMock(return_value=row)
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session_cm)
        ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("backend.api.database.async_session", side_effect=lambda: ctx):
            result = await bg._todays_market_report_content()

        assert result is None

    @pytest.mark.asyncio
    async def test_db_error_returns_none(self):
        from backend.api import background as bg

        with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
            assert await bg._todays_market_report_content() is None


# ---------------------------------------------------------------------------
# background._perform_outlook_refresh_once
# ---------------------------------------------------------------------------

class TestPerformOutlookRefreshOnce:
    @pytest.mark.asyncio
    async def test_no_market_content_returns_false_never_calls_gemini(self):
        from backend.api import background as bg

        with patch.object(bg, "_todays_market_report_content", new=AsyncMock(return_value=None)), \
             patch.object(bg, "_run", new=AsyncMock()) as mock_run:
            ok = await bg._perform_outlook_refresh_once()

        assert ok is False
        mock_run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_news_read_failure_proceeds_with_empty_headlines(self):
        from backend.api import background as bg

        async def _boom():
            raise RuntimeError("news db down")

        with patch.object(bg, "_todays_market_report_content", new=AsyncMock(return_value="report text")), \
             patch("backend.api.routes.news._build_news_response_from_db", new=_boom), \
             patch.object(bg, "_run", new=AsyncMock(return_value="generated outlook")) as mock_run, \
             patch.object(bg, "_save_outlook_to_db", new=AsyncMock()), \
             patch("backend.api.cache.put"):
            ok = await bg._perform_outlook_refresh_once()

        assert ok is True
        args = mock_run.call_args.args
        assert args[1] == "report text"
        assert args[2] == []

    @pytest.mark.asyncio
    async def test_gemini_returns_none_returns_false(self):
        from backend.api import background as bg
        from backend.api.schemas import NewsResponse

        with patch.object(bg, "_todays_market_report_content", new=AsyncMock(return_value="report text")), \
             patch("backend.api.routes.news._build_news_response_from_db",
                   new=AsyncMock(return_value=NewsResponse(items=[], refreshed_at="now"))), \
             patch.object(bg, "_run", new=AsyncMock(return_value=None)), \
             patch.object(bg, "_save_outlook_to_db", new=AsyncMock()) as mock_save:
            ok = await bg._perform_outlook_refresh_once()

        assert ok is False
        mock_save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_success_primes_cache_and_saves(self):
        from backend.api import background as bg
        from backend.api.schemas import NewsItem, NewsResponse

        news_resp = NewsResponse(
            items=[NewsItem(title="h1", link="l1", source="s", timestamp="ts")],
            refreshed_at="now",
        )

        with patch.object(bg, "_todays_market_report_content", new=AsyncMock(return_value="report text")), \
             patch("backend.api.routes.news._build_news_response_from_db",
                   new=AsyncMock(return_value=news_resp)), \
             patch.object(bg, "_run", new=AsyncMock(return_value="generated outlook text")) as mock_run, \
             patch.object(bg, "_save_outlook_to_db", new=AsyncMock()) as mock_save, \
             patch("backend.api.cache.put") as mock_put:
            ok = await bg._perform_outlook_refresh_once()

        assert ok is True
        mock_run.assert_awaited_once()
        fn_arg = mock_run.call_args.args[0]
        from backend.shared.helpers import genai_api
        assert fn_arg is genai_api.get_market_outlook
        mock_put.assert_called_once()
        put_args = mock_put.call_args
        assert put_args.args[0] == "market_outlook"
        assert put_args.kwargs["ttl_seconds"] == 86400
        assert put_args.args[1].content == "generated outlook text"
        mock_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_save_failure_does_not_block_success(self):
        """`_save_outlook_to_db` already swallows its own exceptions in
        production — this test simulates the pathological case where it
        somehow still raises, which must not turn an already-correctly-
        cached result into a reported failure."""
        from backend.api import background as bg
        from backend.api.schemas import NewsResponse

        with patch.object(bg, "_todays_market_report_content", new=AsyncMock(return_value="report text")), \
             patch("backend.api.routes.news._build_news_response_from_db",
                   new=AsyncMock(return_value=NewsResponse(items=[], refreshed_at="now"))), \
             patch.object(bg, "_run", new=AsyncMock(return_value="generated outlook")), \
             patch.object(bg, "_save_outlook_to_db", new=AsyncMock(side_effect=RuntimeError("boom"))), \
             patch("backend.api.cache.put"):
            ok = await bg._perform_outlook_refresh_once()

        assert ok is True


# ---------------------------------------------------------------------------
# background._attempt_outlook_refresh_if_ready
# ---------------------------------------------------------------------------

class TestAttemptOutlookRefreshIfReady:
    @pytest.mark.asyncio
    async def test_already_fresh_returns_true_without_attempting(self):
        from backend.api import background as bg

        with patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_outlook_refresh_once", new=AsyncMock()) as mock_perform:
            result = await bg._attempt_outlook_refresh_if_ready(market_done=False, news_done=False)

        assert result is True
        mock_perform.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_needs_refresh_but_market_not_done_does_not_attempt(self):
        from backend.api import background as bg

        with patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_outlook_refresh_once", new=AsyncMock()) as mock_perform:
            result = await bg._attempt_outlook_refresh_if_ready(market_done=False, news_done=True)

        assert result is False
        mock_perform.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_needs_refresh_but_news_not_done_does_not_attempt(self):
        from backend.api import background as bg

        with patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_outlook_refresh_once", new=AsyncMock()) as mock_perform:
            result = await bg._attempt_outlook_refresh_if_ready(market_done=True, news_done=False)

        assert result is False
        mock_perform.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_needs_refresh_and_both_done_attempts_and_returns_result(self):
        from backend.api import background as bg

        with patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_outlook_refresh_once", new=AsyncMock(return_value=True)) as mock_perform:
            result = await bg._attempt_outlook_refresh_if_ready(market_done=True, news_done=True)

        assert result is True
        mock_perform.assert_awaited_once()


# ---------------------------------------------------------------------------
# _daily_content_refresh_cycle integration: outlook only after market+news
# ---------------------------------------------------------------------------

class TestCycleOutlookOrdering:
    @pytest.mark.asyncio
    async def test_outlook_attempted_only_once_market_and_news_both_succeed(self):
        from backend.api import background as bg

        calls = {"outlook": 0}

        async def _perform_outlook_side_effect():
            calls["outlook"] += 1
            return True

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock()), \
             patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_outlook_refresh_once", side_effect=_perform_outlook_side_effect), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch("asyncio.sleep", new=AsyncMock()):
            await bg._daily_content_refresh_cycle()

        assert calls["outlook"] == 1

    @pytest.mark.asyncio
    async def test_outlook_not_attempted_while_market_still_pending(self):
        from backend.api import background as bg

        async def _perform_market():
            return False  # market keeps failing this pass

        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_market_refresh_once", side_effect=_perform_market), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_perform_news_refresh_once", new=AsyncMock()), \
             patch.object(bg, "_outlook_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_outlook_refresh_once", new=AsyncMock()) as mock_outlook, \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch.object(bg, "timestamp_indian", return_value=datetime(2026, 12, 4, 8, 1, 0)), \
             patch("asyncio.sleep", new=AsyncMock()):
            await bg._daily_content_refresh_cycle()

        mock_outlook.assert_not_awaited()


# ---------------------------------------------------------------------------
# routes.market._db_only_outlook — DB-read-only, no live-Gemini fallback
# ---------------------------------------------------------------------------

class TestDbOnlyOutlookRoute:
    @pytest.mark.asyncio
    async def test_existing_row_is_returned_verbatim(self):
        import backend.api.routes.market as market_mod
        import backend.api.background as background_mod
        from backend.api.schemas import MarketOutlookResponse

        cached = MarketOutlookResponse(content="real outlook", cycle_date="d", refreshed_at="now")

        async def _fake_load():
            return cached

        with patch.object(background_mod, "_load_outlook_from_db", _fake_load):
            result = await market_mod._db_only_outlook()

        assert result.content == "real outlook"

    @pytest.mark.asyncio
    async def test_missing_row_returns_clear_placeholder_never_calls_gemini(self):
        import backend.api.routes.market as market_mod
        import backend.api.background as background_mod

        async def _no_row():
            return None

        with patch.object(background_mod, "_load_outlook_from_db", _no_row), \
             patch("backend.shared.helpers.genai_api.get_market_outlook") as mock_genai:
            result = await market_mod._db_only_outlook()

        assert result.content == market_mod._OUTLOOK_UNAVAILABLE
        mock_genai.assert_not_called()

    def test_outlook_route_never_imports_a_live_gemini_fallback(self):
        """Source-level guard: `_db_only_outlook` must never call
        `fetch_fresh`/`get_market_outlook` directly — generation is
        exclusively the background cycle's job."""
        import re
        src = open("backend/api/routes/market.py").read()
        m = re.search(r"async def _db_only_outlook\b.*?(?=\nasync def |\Z)", src, re.DOTALL)
        assert m is not None
        body = m.group(0)
        assert "get_market_outlook" not in body
        assert "fetch_fresh" not in body
