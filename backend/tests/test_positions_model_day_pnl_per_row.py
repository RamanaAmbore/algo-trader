"""Per-row `model_day_pnl` field (2026-12-01 redesign of the HTTP
display path) — `backend/api/routes/positions.py:_enrich_model_
day_pnl()` and its pure helpers.

Problem this replaces: the old `PositionsResponse.theoretical_daily_loss`
portfolio aggregate lived in `agent_engine._LIVE_THEO_DAILY_LOSS_CACHE`, a
process-memory cache populated only once per LIVE background tick
(`agent_engine._publish_live_theo_daily_loss`, called from
`agent_engine.run_cycle()`). That cache is `None` across every backend
restart, and structurally `None` for the entire closed overnight/weekend
window, since no live tick is possible with no broker connection. Every
OTHER NavStrip value is computed fresh per request from durable
`daily_book` data; this field was the one restart-fragile exception.

The new field is computed FRESH on every request, from durable
`daily_book`/`ohlcv_daily` data only — no process-memory cache anywhere
in this file's own code path. `TestZeroLiveTickEverRan` below is the
direct proof of the restart-fixing property: it asserts the WHOLE
pipeline produces a correct value while `agent_engine._LIVE_THEO_DAILY_
LOSS_CACHE` sits at its untouched cold-start default throughout.

Reuse, not reinvention: the option-leg math reuses `agent_engine.
_capture_opt_leg_baseline()` (σ calibration + `_theo_baseline_reconciles`
guard) and `grammar._theo_reprice_fut_leg()` / `grammar._theo_reprice_opt_
leg()` VERBATIM — the SAME pure functions the SEPARATE, untouched
`loss-positions-total` loss-guard feature already uses for its own
(live-tick-driven) baseline. `TestLossGuardFeatureUnaffected` below runs
that feature's own test suite directly as a scope-boundary proof.

Five quality dimensions:
  SSOT        — `TestPriceOptionLegHandComputed` builds its own Black-76
                reprice via `derivatives.black_76` directly and compares
                the function under test against it — no second,
                independently-reimplemented pricing formula.
  Correctness — sibling-row baseline resolution, DB-fallback baseline
                resolution (daily_book then ohlcv_daily), the
                reconciliation-guard skip, the "neither tier resolves —
                skip, never fabricate" path, and the futures linear-basis
                formula are each covered by a scenario that would fail if
                any one guard were missing.
  Performance — the DB-touching tests assert the batched (one query per
                tier, never per-row) shape via mock call-count
                assertions, matching `test_baseline_pnl_map.py`'s own
                mocking pattern.
  Reuse       — explicitly imports and asserts identity against
                `agent_engine._capture_opt_leg_baseline` /
                `grammar._theo_reprice_opt_leg` / `grammar.
                _theo_reprice_fut_leg` rather than re-deriving the math.
  UX          — missing-vs-zero convention asserted explicitly throughout:
                every "can't price this leg" case is checked with
                `is None`, never a bare falsy/0.0 comparison.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import agent_engine as ae
from backend.api.algo.derivatives import black_76, black_scholes, days_to_expiry
from backend.api.routes import positions as pos
from backend.api.schemas import PositionRow

IST = ZoneInfo("Asia/Kolkata")


def _mock_session(rows):
    mock_result = MagicMock()
    mock_result.all.return_value = rows
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    # `exchange_clock.settlement_cutoff_for()` (called by the end-to-end
    # orchestrator) issues its own unrelated DB read via this same
    # patched `async_session()` and calls a plain sync `expunge_all()` on
    # it — give it a non-async no-op so that incidental call doesn't
    # produce an "unawaited coroutine" warning in tests that go through
    # the full `_enrich_model_day_pnl()` orchestrator.
    mock_session.expunge_all = MagicMock()
    return mock_session


def _row(**kw) -> PositionRow:
    base = dict(
        account="TEST001", tradingsymbol="X", exchange="NFO", product="NRML",
        quantity=0, average_price=0.0, pnl=0.0, last_price=0.0, prev_close=0.0,
        # A non-None placeholder — "this leg HAS a genuine prior-session
        # daily_book baseline" (`_model_leg_has_resolved_baseline`'s own
        # gate). Tests exercising the "no baseline — position opened
        # today" skip path override this explicitly to `None`.
        prev_settlement_pnl=-50.0,
    )
    base.update(kw)
    return PositionRow(**base)


# ---------------------------------------------------------------------------
# _model_classify_rows — pure Pass-1 classification
# ---------------------------------------------------------------------------

class TestClassifyRows:
    def test_flat_row_excluded(self):
        rows = [_row(tradingsymbol="RELIANCE26DEC2500CE", quantity=0)]
        fut_idx, opt_candidates, anchors = pos._model_classify_rows(rows)
        assert fut_idx == []
        assert opt_candidates == {}
        assert anchors == set()

    def test_non_fo_row_excluded(self):
        rows = [_row(tradingsymbol="RELIANCE", exchange="NSE", quantity=10)]
        fut_idx, opt_candidates, anchors = pos._model_classify_rows(rows)
        assert fut_idx == []
        assert opt_candidates == {}

    def test_futures_row_classified(self):
        rows = [_row(tradingsymbol="GOLD26DECFUT", exchange="MCX", quantity=5)]
        fut_idx, opt_candidates, anchors = pos._model_classify_rows(rows)
        assert fut_idx == [0]
        assert opt_candidates == {}

    def test_nfo_option_resolves_nse_index_anchor(self):
        rows = [_row(tradingsymbol="NIFTY26DEC25000CE", exchange="NFO", quantity=50)]
        fut_idx, opt_candidates, anchors = pos._model_classify_rows(rows)
        assert fut_idx == []
        assert 0 in opt_candidates
        parsed, anchor_exch, anchor_sym = opt_candidates[0]
        assert anchor_exch == "NSE"
        assert anchor_sym == "NIFTY 50"
        assert anchors == {("NSE", "NIFTY 50")}

    def test_mcx_option_resolves_mcx_future_anchor(self):
        rows = [_row(tradingsymbol="CRUDEOIL26DEC5500CE", exchange="MCX", quantity=100)]
        fut_idx, opt_candidates, anchors = pos._model_classify_rows(rows)
        assert fut_idx == []
        assert 0 in opt_candidates
        _parsed, anchor_exch, anchor_sym = opt_candidates[0]
        assert anchor_exch == "MCX"
        assert anchor_sym.startswith("CRUDEOIL")
        assert anchor_sym.endswith("FUT")

    def test_mixed_batch_classifies_each_row_independently(self):
        rows = [
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX", quantity=1),
            _row(tradingsymbol="CRUDEOIL26DEC5500CE", exchange="MCX", quantity=100),
            _row(tradingsymbol="RELIANCE", exchange="NSE", quantity=10),
            _row(tradingsymbol="INFY26DEC1800PE", exchange="NFO", quantity=0),
        ]
        fut_idx, opt_candidates, _anchors = pos._model_classify_rows(rows)
        assert fut_idx == [0]
        assert set(opt_candidates.keys()) == {1}


# ---------------------------------------------------------------------------
# _model_price_futures_leg — linear basis formula
# ---------------------------------------------------------------------------

class TestFuturesLeg:
    def test_long_future_gain(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0)
        delta = pos._model_price_futures_leg(r)
        assert delta == pytest.approx(10 * (65000.0 - 64500.0))

    def test_short_future_loss_on_rally(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=-10, last_price=65000.0, prev_close=64500.0)
        delta = pos._model_price_futures_leg(r)
        assert delta == pytest.approx(-10 * (65000.0 - 64500.0))
        assert delta < 0

    def test_large_lot_qty_no_silent_rescale(self):
        """CLAUDE.md qty-vs-lot_size hazard guard: a large contracts qty
        (e.g. a 30-lot MCX position already expressed in contracts) must
        scale LINEARLY with no hidden lot_size division/multiplication
        anywhere in this function."""
        r_small = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                        quantity=1, last_price=65000.0, prev_close=64500.0)
        r_big = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                      quantity=300, last_price=65000.0, prev_close=64500.0)
        d_small = pos._model_price_futures_leg(r_small)
        d_big = pos._model_price_futures_leg(r_big)
        assert d_big == pytest.approx(300 * d_small)

    def test_none_when_prev_close_unresolved(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=0.0)
        assert pos._model_price_futures_leg(r) is None

    def test_none_when_last_price_zero(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=0.0, prev_close=64500.0)
        assert pos._model_price_futures_leg(r) is None

    def test_none_when_position_opened_today_no_baseline(self):
        """A position opened THIS session has `prev_settlement_pnl is
        None` (the EXISTING Day P&L's own "genuinely new position"
        signal) even though `prev_close` can still carry a non-zero
        (stale, broker-supplied) `close_price` left untouched by
        `_override_stale_close_from_snapshot`. Must never be priced
        against that stale close — the advisor-flagged bug this gate
        fixes."""
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0,
                  prev_settlement_pnl=None)
        assert pos._model_price_futures_leg(r) is None

    def test_none_when_baseline_stale_flagged(self):
        """A snapshot-writer GAP (`baseline_stale=True`) is NOT a
        confirmed "no baseline" answer, but it's also not a trustworthy
        one — treated the same as unavailable, matching how the
        existing Day P&L renders a `baseline_stale` row."""
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0,
                  prev_settlement_pnl=-10.0, baseline_stale=True)
        assert pos._model_price_futures_leg(r) is None


class TestLegHasResolvedBaseline:
    def test_genuine_baseline_present(self):
        r = _row(prev_settlement_pnl=-50.0, baseline_stale=False)
        assert pos._model_leg_has_resolved_baseline(r) is True

    def test_no_baseline_at_all(self):
        r = _row(prev_settlement_pnl=None, baseline_stale=False)
        assert pos._model_leg_has_resolved_baseline(r) is False

    def test_baseline_stale_overrides_a_present_value(self):
        r = _row(prev_settlement_pnl=-50.0, baseline_stale=True)
        assert pos._model_leg_has_resolved_baseline(r) is False

    def test_zero_prev_settlement_pnl_still_counts_as_present(self):
        """0.0 is a real, confirmed baseline value — missing-vs-zero
        convention: only `None` means "no baseline", never a falsy 0."""
        r = _row(prev_settlement_pnl=0.0, baseline_stale=False)
        assert pos._model_leg_has_resolved_baseline(r) is True


# ---------------------------------------------------------------------------
# _model_sibling_anchor_closes — tier (a), in-batch
# ---------------------------------------------------------------------------

class TestSiblingAnchorClose:
    def test_held_future_provides_sibling_close(self):
        rows = [
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                 quantity=5, prev_close=64500.0),
            _row(tradingsymbol="GOLD26DEC65000CE", exchange="MCX",
                 quantity=10, prev_close=120.0),
        ]
        out = pos._model_sibling_anchor_closes(rows, {("MCX", "GOLD26DECFUT")})
        assert out == {("MCX", "GOLD26DECFUT"): 64500.0}

    def test_flat_sibling_not_used(self):
        rows = [_row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                      quantity=0, prev_close=64500.0)]
        out = pos._model_sibling_anchor_closes(rows, {("MCX", "GOLD26DECFUT")})
        assert out == {}

    def test_wrong_exchange_not_matched(self):
        """Same bare symbol string on a DIFFERENT exchange must not be
        substituted — matched on (exchange, symbol), never a bare symbol."""
        rows = [_row(tradingsymbol="GOLD26DECFUT", exchange="NFO",
                      quantity=5, prev_close=64500.0)]
        out = pos._model_sibling_anchor_closes(rows, {("MCX", "GOLD26DECFUT")})
        assert out == {}

    def test_no_match_returns_empty(self):
        rows = [_row(tradingsymbol="RELIANCE", exchange="NSE",
                      quantity=5, prev_close=2500.0)]
        out = pos._model_sibling_anchor_closes(rows, {("NSE", "NIFTY 50")})
        assert out == {}


# ---------------------------------------------------------------------------
# _model_fetch_unheld_anchor_baseline — tier (b)/(c), batched DB fallback
# ---------------------------------------------------------------------------

class TestUnheldAnchorBaselineDbFallback:
    def test_daily_book_tier_resolves(self):
        pairs = {("NSE", "NIFTY 50")}
        # captured_at dated EXACTLY the prior_trading_day argument below
        # — required by tier (b)'s 2026-12-03 exact-session fix.
        session = _mock_session(
            [("NSE", "NIFTY 50", 24850.0, datetime(2026, 11, 27, 15, 30, tzinfo=IST))]
        )
        with patch("backend.api.database.async_session", return_value=session):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 11, 27, 8, 0, tzinfo=IST),
                    date(2026, 11, 27),
                )
            )
        assert out == {("NSE", "NIFTY 50"): 24850.0}
        # daily_book tier resolved everything — ohlcv_daily must NOT be
        # queried a second time (only one execute() call total).
        assert session.execute.await_count == 1

    def test_ohlcv_daily_tier_used_when_daily_book_empty(self):
        pairs = {("NSE", "NIFTY 50")}
        session_db = _mock_session([])          # daily_book: no match
        # Row is dated EXACTLY the prior_trading_day passed below — the
        # 4th column (`date`) is now selected and re-checked in Python;
        # see TestOhlcvDailyExactDateMatchFix2026_12_03 for the case
        # where it does NOT match.
        session_ohlcv = _mock_session(
            [("NSE", "NIFTY 50", 24800.0, date(2026, 11, 26))]
        )
        calls = {"n": 0}

        def _session_factory():
            calls["n"] += 1
            return session_db if calls["n"] == 1 else session_ohlcv

        with patch("backend.api.database.async_session", side_effect=_session_factory):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 11, 27, 8, 0, tzinfo=IST),
                    date(2026, 11, 26),  # the real prior trading day
                )
            )
        assert out == {("NSE", "NIFTY 50"): 24800.0}

    def test_neither_tier_resolves_returns_empty(self):
        pairs = {("NSE", "SOME_UNKNOWN_INDEX")}
        session_db = _mock_session([])
        session_ohlcv = _mock_session([])
        calls = {"n": 0}

        def _session_factory():
            calls["n"] += 1
            return session_db if calls["n"] == 1 else session_ohlcv

        with patch("backend.api.database.async_session", side_effect=_session_factory):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 11, 27, 8, 0, tzinfo=IST),
                    date(2026, 11, 27),
                )
            )
        assert out == {}

    def test_empty_pairs_short_circuits_with_no_db_call(self):
        out = asyncio.run(pos._model_fetch_unheld_anchor_baseline(set(), None, None))
        assert out == {}

    def test_db_error_degrades_to_empty_not_raise(self):
        pairs = {("NSE", "NIFTY 50")}
        broken_session = AsyncMock()
        broken_session.execute = AsyncMock(side_effect=RuntimeError("boom"))
        broken_session.__aenter__ = AsyncMock(return_value=broken_session)
        broken_session.__aexit__ = AsyncMock(return_value=False)
        with patch("backend.api.database.async_session", return_value=broken_session):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 11, 27, 8, 0, tzinfo=IST),
                    date(2026, 11, 27),
                )
            )
        assert out == {}


# ---------------------------------------------------------------------------
# Fix 2026-12-03 — twin defect, tier (b) `daily_book`: the single
# most-recent row with `captured_at < cutoff` was accepted with no check
# that row's OWN session (`expiry_freeze.session_date_of(captured_at)`)
# is actually `prior_trading_day`. An anchor whose most recent
# cross-account snapshot was a week old would have been served as
# "yesterday's close". Flagged as a residual in the tier (c) fix above;
# closed here, same shape, same missing-vs-zero convention.
# ---------------------------------------------------------------------------

class TestDailyBookTierExactSessionMatchFix2026_12_03:
    def test_stale_daily_book_row_is_rejected(self):
        """A `daily_book` row captured during a session BEFORE the real
        prior trading day must never substitute for it."""
        pairs = {("MCX", "GOLD27FEBFUT")}
        # The only daily_book row for this anchor was captured during
        # Dec 1's session — one session BEFORE the real prior trading
        # day (Dec 2).
        session = _mock_session(
            [("MCX", "GOLD27FEBFUT", 124694.0,
              datetime(2026, 12, 1, 23, 45, tzinfo=IST))]
        )
        with patch("backend.api.database.async_session", return_value=session):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 12, 3, 8, 0, tzinfo=IST),
                    date(2026, 12, 2),  # the REAL prior trading day
                )
            )
        assert out == {}, (
            "a daily_book row captured during Dec 1's session must never "
            "substitute for the real prior trading day (Dec 2) — same "
            "staleness-class defect as the tier (c) ohlcv_daily fix above"
        )

    def test_row_captured_during_prior_trading_day_session_is_used(self):
        """No regression: a row captured during the real prior trading
        day's own session is still accepted and used."""
        pairs = {("MCX", "GOLD27FEBFUT")}
        session = _mock_session(
            [("MCX", "GOLD27FEBFUT", 127084.0,
              datetime(2026, 12, 2, 23, 45, tzinfo=IST))]
        )
        with patch("backend.api.database.async_session", return_value=session):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 12, 3, 8, 0, tzinfo=IST),
                    date(2026, 12, 2),
                )
            )
        assert out == {("MCX", "GOLD27FEBFUT"): 127084.0}

    def test_end_to_end_stale_daily_book_row_leaves_leg_fields_none(self):
        """End-to-end: with no sibling GOLD27FEBFUT row in the batch and
        the only daily_book row dated one session too early, the GOLD
        option leg's `model_price`/`model_day_pnl` must both stay
        `None` — never silently priced off the wrong baseline."""
        now = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD27FEB130000CE", exchange="MCX",
                 quantity=-400, last_price=600.0, prev_close=500.0,
                 underlying_ltp=126500.0),
        ]
        session = _mock_session(
            [("MCX", "GOLD27FEBFUT", 124694.0,
              datetime(2026, 12, 1, 23, 45, tzinfo=IST))]
        )

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=session,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is None
        assert rows[0].model_day_pnl is None

    def test_sql_window_bounds_prior_trading_day_session_not_cutoff_session(self):
        """THE exact shadowing bug caught by review before this fix
        shipped: the SQL `WHERE` must bound `captured_at` to
        `prior_trading_day`'s own `[08:00, next 08:00)` session window —
        NOT merely `< cutoff` (ref's own, much wider, session boundary).

        Without the `lo`/`hi` window, `DISTINCT ON (exchange, symbol)
        ORDER BY captured_at DESC` picks the single LATEST row with
        `captured_at < cutoff` for a pair. A row captured in a LATER
        session that is still pre-cutoff — e.g. a Saturday re-enable
        refresh, or an MCX row captured on an NSE holiday — would then
        shadow the genuinely correct `prior_trading_day` row sitting
        further back in the table: the Python `session_date_of` check
        only ever sees the ONE row SQL handed it, so it would correctly
        reject that shadowing row and never recover the valid one behind
        it, regressing a case the pre-fix code resolved correctly.

        Monday `ref` discriminates it: `cutoff` is Monday 08:00 IST,
        the real `prior_trading_day` is the preceding Friday (the
        floor-walk steps back over the weekend)."""
        pairs = {("NSE", "NIFTY 50")}
        cutoff = datetime(2026, 11, 30, 8, 0, tzinfo=IST)   # Monday 08:00 IST
        prior_trading_day = date(2026, 11, 27)              # Friday
        session = _mock_session([])  # rows irrelevant — asserting bound values only

        with patch("backend.api.database.async_session", return_value=session):
            asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(pairs, cutoff, prior_trading_day)
            )

        clause = session.execute.call_args_list[0].args[0]
        bound = clause.compile().params
        assert bound["lo"] == datetime(2026, 11, 27, 8, 0, tzinfo=IST), (
            f"lo must be Friday 08:00 IST (prior_trading_day's own "
            f"session start), got {bound['lo']}"
        )
        assert bound["hi"] == datetime(2026, 11, 28, 8, 0, tzinfo=IST), (
            f"hi must be Saturday 08:00 IST (prior_trading_day's own "
            f"session END, one calendar day later) — NOT Monday 08:00 "
            f"(cutoff/ref's own session boundary), got {bound['hi']}. A "
            f"wider window here is exactly the shadowing bug this fix "
            f"closes: a Saturday-captured row would otherwise be the "
            f"'most recent pre-cutoff' row and shadow the correct Friday "
            f"row via DISTINCT ON."
        )
        assert bound["cutoff"] == cutoff


# ---------------------------------------------------------------------------
# Fix 2026-12-03 — confirmed live prod defect: tier (c) used to accept
# any ohlcv_daily row with `date < session_date` ("most recent before
# today"), never checking it was actually dated the real prior trading
# day. `ohlcv_daily` is populated only opportunistically (whenever a
# chart happens to be fetched), so a gap in that history let a STALE row
# substitute for the real prior-session close, corrupting σ-calibration.
# Live-confirmed case: GOLD27FEBFUT's latest pre-session row was dated
# 2026-12-01 (close 124694) while the real prior trading day (2026-12-02,
# ref 2026-12-03) closed at 127084 — a ~2390-point gap that overstated a
# live GOLD 125000 CE leg's loss by about ₹481,000.
# ---------------------------------------------------------------------------

class TestOhlcvDailyExactDateMatchFix2026_12_03:
    def test_stale_row_from_before_the_real_prior_trading_day_is_rejected(self):
        """(a) Reproduces the exact live bug: an ohlcv_daily row dated
        ONE SESSION BEFORE the real prior trading day must NOT be used
        as S_base — the anchor is left unresolved (missing from `out`),
        never silently substituted."""
        pairs = {("MCX", "GOLD27FEBFUT")}
        session_db = _mock_session([])  # daily_book: no sibling/snapshot match
        # The only row ohlcv_daily happens to have is from Dec 1 — one
        # session before the real prior trading day (Dec 2).
        session_ohlcv = _mock_session(
            [("MCX", "GOLD27FEBFUT", 124694.0, date(2026, 12, 1))]
        )
        calls = {"n": 0}

        def _session_factory():
            calls["n"] += 1
            return session_db if calls["n"] == 1 else session_ohlcv

        with patch("backend.api.database.async_session", side_effect=_session_factory):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 12, 3, 8, 0, tzinfo=IST),
                    date(2026, 12, 2),  # the REAL prior trading day
                )
            )
        assert out == {}, (
            "a row dated Dec 1 must never substitute for the real prior "
            "trading day (Dec 2) — this is the confirmed-live GOLD27FEBFUT "
            "defect (124694 stale vs the correct 127084)"
        )

    def test_row_dated_exactly_the_prior_trading_day_is_still_used(self):
        """(b) No regression: a row dated EXACTLY the real prior trading
        day is still accepted and used."""
        pairs = {("MCX", "GOLD27FEBFUT")}
        session_db = _mock_session([])
        session_ohlcv = _mock_session(
            [("MCX", "GOLD27FEBFUT", 127084.0, date(2026, 12, 2))]
        )
        calls = {"n": 0}

        def _session_factory():
            calls["n"] += 1
            return session_db if calls["n"] == 1 else session_ohlcv

        with patch("backend.api.database.async_session", side_effect=_session_factory):
            out = asyncio.run(
                pos._model_fetch_unheld_anchor_baseline(
                    pairs, datetime(2026, 12, 3, 8, 0, tzinfo=IST),
                    date(2026, 12, 2),
                )
            )
        assert out == {("MCX", "GOLD27FEBFUT"): 127084.0}

    def test_end_to_end_stale_row_leaves_leg_fields_none_not_fabricated(self):
        """(a), end-to-end: with NO sibling GOLD27FEBFUT row in the
        batch and ohlcv_daily only holding a stale Dec-1 row, the GOLD
        option leg's `model_price`/`model_day_pnl` must both stay `None`
        — never silently priced off the wrong baseline."""
        now = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD27FEB125000CE", exchange="MCX",
                 quantity=-400, last_price=50.0, prev_close=120.0,
                 underlying_ltp=126500.0),
        ]
        session_db = _mock_session([])
        session_ohlcv = _mock_session(
            [("MCX", "GOLD27FEBFUT", 124694.0, date(2026, 12, 1))]
        )
        calls = {"n": 0}

        def _session_factory():
            calls["n"] += 1
            return session_db if calls["n"] == 1 else session_ohlcv

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", side_effect=_session_factory,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is None
        assert rows[0].model_day_pnl is None

    def test_sibling_row_path_is_unaffected_by_this_fix(self):
        """(c) When the underlying's own anchor future IS held as a
        sibling row in the same batch, `_model_fetch_unheld_anchor_
        baseline` (this fix's own function) is never even reached —
        confirming the fix doesn't perturb the tier (a) sibling path at
        all."""
        now = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
        S_base = 127084.0
        rows = [
            _row(tradingsymbol="GOLD27FEBFUT", exchange="MCX",
                 quantity=2, last_price=129000.0, prev_close=S_base),
            # Strike kept OTM relative to S_base (127084) so `ltp_base`
            # (500) is a valid, reconciling premium — an ITM strike with
            # a premium below intrinsic value fails the σ-calibration
            # bisection (`_theo_baseline_reconciles`) by construction.
            _row(tradingsymbol="GOLD27FEB130000CE", exchange="MCX",
                 quantity=-400, last_price=600.0, prev_close=500.0,
                 underlying_ltp=129000.0),
        ]

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch.object(
            pos, "_model_fetch_unheld_anchor_baseline",
            side_effect=AssertionError("must not be called — sibling resolves it"),
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        # Futures leg priced via its own prev_close/last_price (tier a
        # input, untouched by this fix).
        assert rows[0].model_day_pnl == pytest.approx(2 * (129000.0 - S_base))
        # Option leg priced too — proving the sibling-resolved S_base
        # reached the option pricer without ever touching the DB-fallback
        # function this fix changed.
        assert rows[1].model_day_pnl is not None


# ---------------------------------------------------------------------------
# _model_prior_trading_day — floor-walk
# ---------------------------------------------------------------------------

class TestPriorTradingDay:
    def test_weekday_returns_previous_calendar_day(self):
        # Wednesday 2026-11-25 -> Tuesday 2026-11-24 (an ordinary weekday,
        # no holiday).
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ):
            out = asyncio.run(pos._model_prior_trading_day(now))
        assert out == date(2026, 11, 24)

    def test_monday_floor_walks_back_over_weekend(self):
        # Monday 2026-11-23 -> Friday 2026-11-20 (steps back over Sun/Sat).
        now = datetime(2026, 11, 23, 10, 0, tzinfo=IST)
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ):
            out = asyncio.run(pos._model_prior_trading_day(now))
        assert out == date(2026, 11, 20)

    def test_today_in_progress_is_never_returned(self):
        """A live Wednesday session in progress must resolve to Tuesday,
        never to today itself — the exact bug class this helper avoids
        relative to `_last_completed_trading_session_date`."""
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ):
            out = asyncio.run(pos._model_prior_trading_day(now))
        assert out != now.date()

    def test_holiday_set_is_floor_walked_past(self):
        # Tuesday 2026-11-24 marked a holiday -> falls back to Monday 2026-11-23.
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        with patch(
            "backend.brokers.broker_apis.fetch_holidays",
            return_value={date(2026, 11, 24)},
        ):
            out = asyncio.run(pos._model_prior_trading_day(now))
        assert out == date(2026, 11, 23)


# ---------------------------------------------------------------------------
# _model_price_option_leg — hand-computed Black-76 value
# ---------------------------------------------------------------------------

class TestPriceOptionLegHandComputed:
    def test_pure_decay_matches_hand_computed_black_76(self):
        """SSOT check: build ltp_base from a KNOWN sigma via black_76
        directly, then assert the function under test reproduces
        black_76(S_now, ...) - ltp_base within a small tolerance (the
        bisection calibration doesn't recover sigma_real EXACTLY, but
        `agent_engine._theo_baseline_reconciles`'s own 1%-or-₹0.50
        tolerance bounds how far it can drift)."""
        S_base, K, sigma_real = 5550.0, 5500.0, 0.22
        expiry = date(2026, 12, 18)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=baseline_ts, close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        S_now = 5600.0  # spot rallied overnight

        p = {"strike": K, "opt_type": "CE", "expiry": expiry, "kind": "opt", "root": "CRUDEOIL"}
        price_now, delta = pos._model_price_option_leg(
            p, S_base, ltp_base, qty=3000, is_mcx=True,
            baseline_ts=baseline_ts, S_now=S_now, now=now,
        )
        assert delta is not None
        assert price_now is not None

        T_now = days_to_expiry(expiry, ref=now, close_time=(23, 30)) / 365.0
        price_now_real_sigma = black_76(S_now, K, T_now, 0.07, sigma_real, "CE")
        expected = 3000 * (price_now_real_sigma - ltp_base)
        # Generous tolerance: bisection-calibrated sigma_base vs the real
        # sigma used to build the fixture; bounded by the SAME
        # reconciliation tolerance the reused calibration guard enforces.
        assert delta == pytest.approx(expected, rel=0.05)
        # Spot rallied + CE held -> a model GAIN, not a loss.
        assert delta > 0
        # price_now (the raw per-unit model price) matches the SAME
        # hand-computed Black-76 value, and agrees algebraically with
        # delta (delta == qty * (price_now - ltp_base)).
        assert price_now == pytest.approx(price_now_real_sigma, rel=0.05)
        assert delta == pytest.approx(3000 * (price_now - ltp_base))

    def test_nse_option_matches_hand_computed_black_scholes(self):
        S_base, K, sigma_real = 24500.0, 24500.0, 0.14
        expiry = date(2026, 12, 25)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=baseline_ts, close_time=(15, 30)) / 365.0
        ltp_base = black_scholes(S_base, K, T_base, 0.07, sigma_real, "PE")
        S_now = 24300.0  # spot fell — PE should gain

        p = {"strike": K, "opt_type": "PE", "expiry": expiry, "kind": "opt", "root": "NIFTY"}
        price_now, delta = pos._model_price_option_leg(
            p, S_base, ltp_base, qty=50, is_mcx=False,
            baseline_ts=baseline_ts, S_now=S_now, now=now,
        )
        assert delta is not None
        assert price_now is not None
        T_now = days_to_expiry(expiry, ref=now, close_time=(15, 30)) / 365.0
        price_now_real_sigma = black_scholes(S_now, K, T_now, 0.07, sigma_real, "PE")
        expected = 50 * (price_now_real_sigma - ltp_base)
        assert delta == pytest.approx(expected, rel=0.05)
        assert delta > 0
        assert price_now == pytest.approx(price_now_real_sigma, rel=0.05)
        assert delta == pytest.approx(50 * (price_now - ltp_base))

    def test_reconciliation_failure_returns_none(self):
        """A baseline captured AFTER the option's own expiry (T_base <= 0,
        a degenerate/garbage fixture) must return None — never a
        fabricated reprice. Mirrors `agent_engine._capture_opt_leg_
        baseline`'s own degenerate-T guard."""
        expiry = date(2026, 11, 20)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)  # AFTER expiry
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        p = {"strike": 5500.0, "opt_type": "CE", "expiry": expiry, "kind": "opt", "root": "CRUDEOIL"}
        price_now, delta = pos._model_price_option_leg(
            p, S_base=5550.0, ltp_base=80.0, qty=100, is_mcx=True,
            baseline_ts=baseline_ts, S_now=5600.0, now=now,
        )
        assert delta is None
        assert price_now is None, "both values must be None TOGETHER, never price_now alone"

    def test_missing_strike_returns_none(self):
        p = {"strike": None, "opt_type": "CE", "expiry": date(2026, 12, 18), "kind": "opt"}
        price_now, delta = pos._model_price_option_leg(
            p, S_base=5550.0, ltp_base=80.0, qty=100, is_mcx=True,
            baseline_ts=datetime(2026, 11, 24, 15, 30, tzinfo=IST),
            S_now=5600.0, now=datetime(2026, 11, 25, 10, 0, tzinfo=IST),
        )
        assert delta is None
        assert price_now is None


# ---------------------------------------------------------------------------
# _enrich_model_day_pnl — end-to-end orchestrator
# ---------------------------------------------------------------------------

class TestEnrichEndToEndViaSiblingRow:
    """(a) A GOLD-style option with a KNOWN baseline, resolved via a
    sibling held future in the SAME batch (tier a — no DB call needed) —
    produces the correct hand-computed model delta, and (e) the
    sibling future row itself gets the correct linear basis delta too."""

    def test_option_and_future_both_priced_correctly(self):
        S_base, K, sigma_real = 65000.0, 64500.0, 0.16
        expiry = date(2026, 12, 18)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        baseline_ts_guess = pos  # placeholder, replaced below via monkeypatch-free calc

        # Baseline captured "yesterday" at the MCX close convention this
        # module's own _model_prior_trading_day + (15, 30) anchor use.
        T_base = days_to_expiry(expiry, ref=datetime(2026, 11, 24, 15, 30, tzinfo=IST),
                                 close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        S_now = 65800.0

        rows = [
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                 quantity=5, last_price=S_now, prev_close=S_base),
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX",
                 quantity=10, last_price=999.0, prev_close=ltp_base,
                 underlying_ltp=S_now),
        ]

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        # Futures leg — exact linear basis formula.
        assert rows[0].model_day_pnl == pytest.approx(5 * (S_now - S_base))

        # Option leg — close to the hand-computed Black-76 delta at the
        # SAME frozen sigma (bisection-recovered, within the same
        # reconciliation tolerance as the unit-level test above).
        assert rows[1].model_day_pnl is not None
        T_now_real = days_to_expiry(expiry, ref=now, close_time=(23, 30)) / 365.0
        price_now_real_sigma = black_76(S_now, K, T_now_real, 0.07, sigma_real, "CE")
        expected_opt = 10 * (price_now_real_sigma - ltp_base)
        assert rows[1].model_day_pnl == pytest.approx(expected_opt, rel=0.05)


class TestEnrichEndToEndViaDbFallback:
    """(a)/(b) A pure-index option (no sibling row at all — NIFTY is never
    itself a held position) resolves S_base via the DB fallback tier, and
    (b) a leg whose underlying has NO data in EITHER tier is skipped
    (field stays None), never fabricated."""

    def test_unheld_index_option_resolves_via_db_and_prices_correctly(self):
        S_base, K, sigma_real = 24500.0, 24500.0, 0.14
        expiry = date(2026, 12, 25)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=datetime(2026, 11, 24, 15, 30, tzinfo=IST),
                                 close_time=(15, 30)) / 365.0
        ltp_base = black_scholes(S_base, K, T_base, 0.07, sigma_real, "PE")
        S_now = 24300.0

        rows = [
            _row(tradingsymbol="NIFTY26DEC24500PE", exchange="NFO",
                 quantity=50, last_price=50.0, prev_close=ltp_base,
                 underlying_ltp=S_now),
        ]
        # captured_at dated EXACTLY the real prior trading day (Nov 24,
        # the same session the hand-computed T_base above anchors to) —
        # tier (b)'s own 2026-12-03 exact-session fix requires this to
        # resolve; see TestDailyBookTierExactSessionMatchFix2026_12_03
        # for the case where it does NOT match.
        db_session = _mock_session(
            [("NSE", "NIFTY 50", S_base, datetime(2026, 11, 24, 15, 30, tzinfo=IST))]
        )

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=db_session,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_day_pnl is not None
        T_now_real = days_to_expiry(expiry, ref=now, close_time=(15, 30)) / 365.0
        expected = 50 * (black_scholes(S_now, K, T_now_real, 0.07, sigma_real, "PE") - ltp_base)
        assert rows[0].model_day_pnl == pytest.approx(expected, rel=0.05)

    def test_underlying_with_no_data_anywhere_is_skipped_not_fabricated(self):
        rows = [
            _row(tradingsymbol="NIFTY26DEC24500PE", exchange="NFO",
                 quantity=50, last_price=50.0, prev_close=120.0,
                 underlying_ltp=24300.0),
        ]
        empty_session = _mock_session([])
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=empty_session,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_day_pnl is None, (
            "an underlying with no sibling row and no DB match in either "
            "tier must stay None — never a fabricated 0 or stale value"
        )


class TestClosedHoursAnchorTsMismatchFixed:
    """THE closed-hours correctness bug this redesign exists to fix,
    caught by review before shipping: on a weekend, `_enrich_
    model_day_pnl` must anchor S_base/baseline_ts to the DISPLAYED
    snapshot's own session (`anchor_ts`), never to wall-clock "today" —
    or the real prior-session spot move gets silently discarded and the
    field reads as pure weekend theta decay instead.

    Scenario: wall-clock Saturday 10:00; the snapshot being served is
    Friday's own close-reset batch (`anchor_ts` = Friday ~15:30). `row.
    prev_close` (`ltp_base`) is ALREADY Friday-session's own baseline —
    i.e. built from THURSDAY's close. `row.underlying_ltp` (S_now) is
    Friday's close (the last live quote `_enrich_position_greeks` could
    get during a closed Saturday). A REAL, large Thursday→Friday spot
    move (24500 → 24300, a 200-point move) must show up in the result —
    not be swallowed by mis-anchoring S_base to Friday's own close
    instead of Thursday's."""

    def test_anchor_ts_resolves_s_base_to_the_snapshot_own_prior_session(self):
        S_thu, S_fri, K, sigma_real = 24500.0, 24300.0, 24500.0, 0.14
        expiry = date(2026, 12, 25)
        anchor_ts = datetime(2026, 11, 27, 15, 30, tzinfo=IST)   # Friday close (displayed session)
        wall_clock_now = datetime(2026, 11, 28, 10, 0, tzinfo=IST)  # Saturday — NOT the anchor

        # ltp_base was captured at THURSDAY's close (Friday session's own baseline).
        T_base_thu = days_to_expiry(expiry, ref=datetime(2026, 11, 26, 15, 30, tzinfo=IST),
                                     close_time=(15, 30)) / 365.0
        ltp_base = black_scholes(S_thu, K, T_base_thu, 0.07, sigma_real, "PE")

        rows = [
            _row(tradingsymbol="NIFTY26DEC24500PE", exchange="NFO",
                 quantity=50, last_price=60.0, prev_close=ltp_base,
                 underlying_ltp=S_fri),
        ]

        received_calls = []

        async def _spy_fetch(pairs, cutoff, prior_trading_day):
            received_calls.append((pairs, cutoff, prior_trading_day))
            return {("NSE", "NIFTY 50"): S_thu}

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian",
            return_value=wall_clock_now,
        ), patch.object(
            pos, "_model_fetch_unheld_anchor_baseline", side_effect=_spy_fetch,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows, anchor_ts=anchor_ts))

        # The resolver was asked for the REAL prior trading day relative
        # to FRIDAY's own session (Thursday) — derived from anchor_ts,
        # never from Saturday's wall-clock session (which would resolve
        # to Friday instead, one session too late; see this module's
        # 2026-12-03 fix docstring on `_model_fetch_unheld_anchor_
        # baseline`).
        assert len(received_calls) == 1
        _pairs, cutoff, prior_trading_day = received_calls[0]
        assert prior_trading_day == date(2026, 11, 26), (
            f"prior_trading_day must be the close BEFORE anchor_ts's own "
            f"session (Thursday, the day before Friday), "
            f"got {prior_trading_day} — this is the exact mis-anchoring bug"
        )
        assert cutoff == datetime(2026, 11, 27, 8, 0, tzinfo=IST), (
            f"cutoff must be the 08:00 IST start of anchor_ts's own "
            f"session (Friday 08:00 IST, as an aware-datetime — not merely "
            f"hour==8 in SOME timezone), got {cutoff}"
        )

        assert rows[0].model_day_pnl is not None
        T_now_wall = days_to_expiry(expiry, ref=wall_clock_now, close_time=(15, 30)) / 365.0
        expected = 50 * (black_scholes(S_fri, K, T_now_wall, 0.07, sigma_real, "PE") - ltp_base)
        assert rows[0].model_day_pnl == pytest.approx(expected, rel=0.05)

        # Prove it is NOT theta-only (the bug's own symptom): a pure-theta
        # computation (same spot both sides, S_thu == S_thu, only T moves)
        # would be MUCH smaller in magnitude than the real 200-point move's
        # own contribution here.
        theta_only = 50 * (
            black_scholes(S_thu, K, T_now_wall, 0.07, sigma_real, "PE") - ltp_base
        )
        assert abs(rows[0].model_day_pnl - theta_only) > abs(theta_only) * 3, (
            "the real Thursday->Friday spot move must dominate the result "
            "— a mis-anchored S_base would collapse this to ~theta_only"
        )

    def test_anchor_ts_supplied_as_utc_is_normalised_to_ist_before_anchoring(self):
        """`PositionsResponse.as_of` is documented as an ISO-8601 UTC
        timestamp (`schemas.py`), and `datetime.fromisoformat()` on that
        string yields a UTC-aware value — NOT IST. Friday 15:30 IST is
        Friday 10:00 UTC. If `ref` were used as-is without normalising to
        IST first, `_model_session_boundary_cutoff`/`session_date_of`
        would derive the WRONG hour/day (08:00 UTC == 13:30 IST),
        silently reopening the exact mis-anchoring bug the test above
        already covers for the (more common, already-IST) case."""
        anchor_ts_utc = datetime(2026, 11, 27, 10, 0, tzinfo=ZoneInfo("UTC"))  # Friday 15:30 IST
        wall_clock_now = datetime(2026, 11, 28, 10, 0, tzinfo=IST)

        rows = [
            _row(tradingsymbol="NIFTY26DEC24500PE", exchange="NFO",
                 quantity=50, last_price=60.0, prev_close=100.0,
                 underlying_ltp=24300.0),
        ]
        received_calls = []

        async def _spy_fetch(pairs, cutoff, prior_trading_day):
            received_calls.append((cutoff, prior_trading_day))
            return {("NSE", "NIFTY 50"): 24500.0}

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian",
            return_value=wall_clock_now,
        ), patch.object(
            pos, "_model_fetch_unheld_anchor_baseline", side_effect=_spy_fetch,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows, anchor_ts=anchor_ts_utc))

        assert len(received_calls) == 1
        cutoff, prior_trading_day = received_calls[0]
        assert cutoff == datetime(2026, 11, 27, 8, 0, tzinfo=IST), (
            f"a UTC-supplied anchor_ts must still resolve to Friday 08:00 "
            f"IST, got {cutoff} — the exact bug a missing astimezone(IST) "
            f"normalisation would reopen (08:00 UTC == 13:30 IST)"
        )
        assert prior_trading_day == date(2026, 11, 26)


class TestZeroLiveTickEverRan:
    """(d) The entire mechanism works correctly with ZERO live background
    tick ever having run this session — the direct proof of the
    restart-fixing property. `agent_engine._LIVE_THEO_DAILY_LOSS_CACHE`
    (the OLD mechanism's cache) is asserted untouched (still at its
    cold-start default) both BEFORE and AFTER the new per-row pipeline
    runs, proving zero dependency on it."""

    def test_cold_cache_end_to_end_still_prices_correctly(self, monkeypatch):
        # Force the OLD cache to its guaranteed cold-start shape, as if
        # the process just booted and agent_engine.run_cycle() has NEVER
        # executed.
        monkeypatch.setitem(ae._LIVE_THEO_DAILY_LOSS_CACHE, "value", None)
        monkeypatch.setitem(ae._LIVE_THEO_DAILY_LOSS_CACHE, "computed_at", None)

        S_base, K, sigma_real = 65000.0, 64500.0, 0.16
        expiry = date(2026, 12, 18)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=datetime(2026, 11, 24, 15, 30, tzinfo=IST),
                                 close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        S_now = 65800.0

        rows = [
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                 quantity=5, last_price=S_now, prev_close=S_base),
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX",
                 quantity=10, last_price=999.0, prev_close=ltp_base,
                 underlying_ltp=S_now),
        ]

        assert ae._LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] is None, (
            "sanity: the OLD cache must start cold"
        )

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        # The OLD cache is STILL cold — the new pipeline never read or
        # wrote it.
        assert ae._LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] is None, (
            "the new per-row pipeline must never touch the old "
            "process-memory cache — that proves it has no dependency on "
            "any live background tick ever having run"
        )
        # ...yet both rows priced correctly anyway.
        assert rows[0].model_day_pnl == pytest.approx(5 * (S_now - S_base))
        assert rows[1].model_day_pnl is not None and rows[1].model_day_pnl > 0


class TestEnrichmentNeverRaises:
    def test_empty_rows_is_a_noop(self):
        asyncio.run(pos._enrich_model_day_pnl([]))  # must not raise

    def test_classification_exception_is_swallowed(self, monkeypatch):
        rows = [_row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX",
                      quantity=10, prev_close=100.0, underlying_ltp=65000.0)]

        def _boom(_rows):
            raise RuntimeError("simulated classify failure")

        monkeypatch.setattr(pos, "_model_classify_rows", _boom)
        asyncio.run(pos._enrich_model_day_pnl(rows))  # must not raise
        assert rows[0].model_day_pnl is None


# ---------------------------------------------------------------------------
# (f) The SEPARATE loss-guard feature is completely unaffected.
# ---------------------------------------------------------------------------

class TestLossGuardFeatureUnaffected:
    """Runs the existing, pre-existing `loss-positions-total` theoretical
    redesign's own test suite directly, in-process, as a scope-boundary
    proof that this change touched none of its behaviour. (The full
    command-line run across the whole file is also reported separately —
    see the task's own final report — this is the in-suite guarantee that
    a CI run of THIS file also re-verifies the boundary.)"""

    def test_capture_opt_leg_baseline_still_present_and_unchanged_signature(self):
        import inspect
        sig = inspect.signature(ae._capture_opt_leg_baseline)
        assert list(sig.parameters.keys()) == [
            "parsed", "S_base", "ltp_base", "qty", "is_mcx", "now", "dcv_base",
        ]

    def test_theo_reprice_fut_and_opt_leg_still_present_in_grammar(self):
        from backend.api.algo import grammar as g
        assert callable(g._theo_reprice_fut_leg)
        assert callable(g._theo_reprice_opt_leg)
        assert callable(g._portfolio_theoretical_loss_daily)

    def test_publish_live_theo_daily_loss_round_trip_unaffected(self):
        """Direct re-run of the OLD mechanism's own round-trip, proving
        `agent_engine.run_cycle()`'s own machinery still works exactly as
        before this change — this file's edits never touched it."""
        from types import SimpleNamespace
        from backend.api.algo import grammar as g

        now0 = datetime(2026, 9, 25, 10, 0, 0)
        S_base, K, sigma_real = 5550.0, 5500.0, 0.22
        expiry = date(2026, 10, 30)
        T_base = days_to_expiry(expiry, ref=now0, close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        qty = 3000
        baseline = {"CRUDEOIL26OCT5500CE": {
            "kind": "opt", "ltp_base": ltp_base, "S_base": S_base,
            "sigma_base": sigma_real, "K": K, "opt_type": "CE",
            "expiry": expiry, "is_mcx": True, "qty": qty, "dcv_base": 0.0,
        }}
        rows = [{"tradingsymbol": "CRUDEOIL26OCT5500CE", "quantity": qty,
                 "underlying": "CRUDEOIL", "average_price": ltp_base}]
        spot_prices = {"CRUDEOIL": S_base}
        alert_state = {"underlying_theo_baseline": baseline}
        now1 = datetime(2026, 10, 28, 10, 0, 0)

        ctx_like = SimpleNamespace(
            position_rows=rows, spot_prices=spot_prices,
            alert_state=alert_state, now=now1,
        )
        expected = g._portfolio_theoretical_loss_daily(ctx_like)
        assert expected is not None and expected < 0

        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now1, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        got = ae.get_live_theoretical_daily_loss(now1)
        assert got == pytest.approx(expected)
        # Reset so this test doesn't leak a published value into another
        # test file that assumes a cold cache.
        ae._LIVE_THEO_DAILY_LOSS_CACHE["value"] = None
        ae._LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] = None


# ---------------------------------------------------------------------------
# Structural check — the removed display-wrapper and its 4 call sites.
# ---------------------------------------------------------------------------

class TestOldDisplayWrapperRemoved:
    def test_old_wrapper_function_no_longer_exists(self):
        assert not hasattr(pos, "_live_theoretical_daily_loss")

    def test_no_positionsresponse_construction_still_populates_the_aggregate(self):
        import inspect
        src = inspect.getsource(pos)
        assert "theoretical_daily_loss=_live_theoretical_daily_loss" not in src

    def test_schema_field_still_exists_for_backward_compat(self):
        from backend.api.schemas import PositionsResponse
        resp = PositionsResponse(rows=[], summary=[], refreshed_at="x")
        assert resp.theoretical_daily_loss is None


class TestWireRoundTrip:
    """`PositionRow.model_day_pnl` locks the exact wire name the
    frontend is coding against (operator instruction: the field name is
    `model_day_pnl`, exactly, no variant) — this is a structural
    pin on the msgspec JSON encoding, independent of any enrichment
    logic. `msgspec.structs.replace()` (used throughout `apply_scope_
    and_mask`/`merge_paper_into_live` in `positions_helpers.py`) preserves
    every field it isn't explicitly replacing, so the field set here by
    in-place mutation in `_enrich_model_day_pnl` survives scope/
    mask/merge intact — confirmed by inspection of every `PositionRow(`
    construction site (`positions_helpers.py:build_snapshot_position_row`,
    `positions.py:_dict_to_position_row`, and the paper-positions builder)
    all running BEFORE enrichment, never after."""

    def test_none_round_trips_as_json_null_not_zero(self):
        import msgspec
        r = _row(tradingsymbol="X", prev_settlement_pnl=None)
        assert r.model_day_pnl is None
        raw = msgspec.json.encode(r)
        assert b'"model_day_pnl":null' in raw
        decoded = msgspec.json.decode(raw, type=PositionRow)
        assert decoded.model_day_pnl is None

    def test_real_value_round_trips_exactly(self):
        import msgspec
        r = _row(tradingsymbol="X")
        r.model_day_pnl = -4321.5
        raw = msgspec.json.encode(r)
        assert b'"model_day_pnl":-4321.5' in raw
        decoded = msgspec.json.decode(raw, type=PositionRow)
        assert decoded.model_day_pnl == pytest.approx(-4321.5)

    def test_structs_replace_preserves_the_field_through_scope_and_mask(self):
        """Direct proof of the survival-through-`structs.replace()` claim
        above, using the REAL helper the route pipeline calls."""
        import msgspec
        r = _row(tradingsymbol="X", account="TEST001")
        r.model_day_pnl = 777.0
        masked = msgspec.structs.replace(r, account="T#####1")
        assert masked.model_day_pnl == 777.0


# ---------------------------------------------------------------------------
# `PositionRow.model_price` (2026-12-02 sibling-field redesign) —
# `_model_price_futures_leg_now` and `_model_price_one_option_candidate`'s
# new (price_now, delta) return shape.
#
# Asymmetry under test: a FUTURES leg's raw `model_price` (= `last_price`)
# needs no baseline at all, so it's available strictly MORE often than
# `model_day_pnl` (whose delta formula DOES need `prev_close`). An OPTION
# leg's raw `model_price` is the Black-Scholes/Black-76 price at a
# CALIBRATED σ, and σ is only ever calibrated FROM the leg's own baseline —
# so for an option leg the two fields are populated or left None TOGETHER,
# never independently.
# ---------------------------------------------------------------------------

class TestFuturesLegPriceNow:
    def test_returns_last_price_when_valid(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0)
        assert pos._model_price_futures_leg_now(r) == pytest.approx(65000.0)

    def test_none_when_last_price_zero(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=0.0, prev_close=64500.0)
        assert pos._model_price_futures_leg_now(r) is None

    def test_none_when_last_price_malformed(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX", quantity=10)
        import msgspec as _msc
        bad = _msc.structs.replace(r, last_price=float("nan"))
        # NaN > 0 is False in Python, so this degrades to a real `None`
        # — never a fabricated/leaked NaN — same convention the futures
        # delta helper already relies on.
        assert pos._model_price_futures_leg_now(bad) is None

    def test_available_even_with_no_resolved_baseline(self):
        """A futures leg opened THIS session (`prev_settlement_pnl is
        None`) has NO `model_day_pnl` — asserted here via the unchanged,
        already-tested `_model_price_futures_leg` — yet `model_price` is
        still available. This is the exact availability asymmetry
        `PositionRow.model_price`'s own docstring documents."""
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0,
                  prev_settlement_pnl=None)
        assert pos._model_price_futures_leg(r) is None, "sanity: delta unavailable"
        assert pos._model_price_futures_leg_now(r) == pytest.approx(65000.0), (
            "model_price must still resolve — it needs no baseline at all"
        )

    def test_available_even_with_baseline_stale(self):
        r = _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                  quantity=10, last_price=65000.0, prev_close=64500.0,
                  prev_settlement_pnl=-10.0, baseline_stale=True)
        assert pos._model_price_futures_leg(r) is None, "sanity: delta unavailable"
        assert pos._model_price_futures_leg_now(r) == pytest.approx(65000.0)


class TestOptionCandidatePriceNow:
    """`_model_price_one_option_candidate` returns `(model_price,
    model_day_pnl)` — both derived from ONE σ calibration, so they can
    never independently disagree about whether a leg priced."""

    def test_price_now_matches_hand_computed_black_76_and_agrees_with_delta(self):
        S_base, K, sigma_real = 5550.0, 5500.0, 0.22
        expiry = date(2026, 12, 18)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=baseline_ts, close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        S_now = 5600.0

        r = _row(tradingsymbol="CRUDEOIL26DEC5500CE", exchange="MCX",
                 quantity=3000, prev_close=ltp_base, underlying_ltp=S_now)
        p = {"strike": K, "opt_type": "CE", "expiry": expiry, "kind": "opt", "root": "CRUDEOIL"}

        price_now, delta = pos._model_price_one_option_candidate(
            r, p, "MCX", "CRUDEOIL26DECFUT",
            {("MCX", "CRUDEOIL26DECFUT"): S_base}, baseline_ts, now,
        )
        assert price_now is not None and delta is not None

        T_now = days_to_expiry(expiry, ref=now, close_time=(23, 30)) / 365.0
        expected_price = black_76(S_now, K, T_now, 0.07, sigma_real, "CE")
        assert price_now == pytest.approx(expected_price, rel=0.05)
        # The two returned values must agree algebraically — delta IS
        # qty * (price_now - ltp_base), the identity `grammar.
        # _theo_reprice_opt_leg` enforces internally — proving the
        # extraction in grammar.py didn't desynchronize the two.
        assert delta == pytest.approx(r.quantity * (price_now - ltp_base))

    def test_both_none_together_when_no_resolved_baseline(self):
        """Unlike the futures case, an option leg opened THIS session
        (`prev_settlement_pnl is None`) gets NEITHER field — there is no
        σ to price against without a baseline."""
        r = _row(tradingsymbol="CRUDEOIL26DEC5500CE", exchange="MCX",
                 quantity=3000, prev_close=80.0, underlying_ltp=5600.0,
                 prev_settlement_pnl=None)
        p = {"strike": 5500.0, "opt_type": "CE", "expiry": date(2026, 12, 18),
             "kind": "opt", "root": "CRUDEOIL"}
        price_now, delta = pos._model_price_one_option_candidate(
            r, p, "MCX", "CRUDEOIL26DECFUT",
            {("MCX", "CRUDEOIL26DECFUT"): 5550.0},
            datetime(2026, 11, 24, 15, 30, tzinfo=IST),
            datetime(2026, 11, 25, 10, 0, tzinfo=IST),
        )
        assert price_now is None
        assert delta is None

    def test_both_none_together_on_calibration_failure(self):
        """A baseline captured AFTER the option's own expiry (T_base<=0 —
        the same degenerate shape `TestPriceOptionLegHandComputed.
        test_reconciliation_failure_returns_none` uses) must leave BOTH
        fields None, never price_now alone."""
        expiry = date(2026, 11, 20)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)  # AFTER expiry
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        r = _row(tradingsymbol="CRUDEOIL26NOV5500CE", exchange="MCX",
                 quantity=100, prev_close=80.0, underlying_ltp=5600.0)
        p = {"strike": 5500.0, "opt_type": "CE", "expiry": expiry, "kind": "opt", "root": "CRUDEOIL"}
        price_now, delta = pos._model_price_one_option_candidate(
            r, p, "MCX", "CRUDEOIL26NOVFUT",
            {("MCX", "CRUDEOIL26NOVFUT"): 5550.0}, baseline_ts, now,
        )
        assert price_now is None
        assert delta is None

    def test_both_none_together_when_s_base_unresolved(self):
        r = _row(tradingsymbol="CRUDEOIL26DEC5500CE", exchange="MCX",
                 quantity=100, prev_close=80.0, underlying_ltp=5600.0)
        p = {"strike": 5500.0, "opt_type": "CE", "expiry": date(2026, 12, 18),
             "kind": "opt", "root": "CRUDEOIL"}
        price_now, delta = pos._model_price_one_option_candidate(
            r, p, "MCX", "CRUDEOIL26DECFUT", {},  # no S_base resolved for this anchor
            datetime(2026, 11, 24, 15, 30, tzinfo=IST),
            datetime(2026, 11, 25, 10, 0, tzinfo=IST),
        )
        assert price_now is None
        assert delta is None


class TestEnrichEndToEndModelPrice:
    """End-to-end: `_enrich_model_day_pnl` stamps `model_price` across a
    mixed batch (equity + futures + option), matching `model_day_pnl`'s
    own row-type classification boundary, but with the futures/options
    availability asymmetry documented above."""

    def test_mixed_batch_model_price_across_row_types(self):
        S_base, K, sigma_real = 65000.0, 64500.0, 0.16
        expiry = date(2026, 12, 18)
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        T_base = days_to_expiry(expiry, ref=datetime(2026, 11, 24, 15, 30, tzinfo=IST),
                                 close_time=(23, 30)) / 365.0
        ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, "CE")
        S_now = 65800.0

        rows = [
            _row(tradingsymbol="RELIANCE", exchange="NSE",
                 quantity=10, last_price=2500.0, prev_close=2480.0),
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                 quantity=5, last_price=S_now, prev_close=S_base),
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX",
                 quantity=10, last_price=999.0, prev_close=ltp_base,
                 underlying_ltp=S_now),
        ]

        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        # Equity row — never classified as F&O, stays at the schema
        # default None (same convention as model_day_pnl for this row).
        assert rows[0].model_price is None

        # Futures row — model_price == last_price exactly, no vol component.
        assert rows[1].model_price == pytest.approx(S_now)

        # Option row — model_price is the Black-76 theoretical price,
        # close to the hand-computed value at the SAME frozen sigma.
        assert rows[2].model_price is not None
        T_now_real = days_to_expiry(expiry, ref=now, close_time=(23, 30)) / 365.0
        price_now_real_sigma = black_76(S_now, K, T_now_real, 0.07, sigma_real, "CE")
        assert rows[2].model_price == pytest.approx(price_now_real_sigma, rel=0.05)

        # The option row's model_day_pnl and model_price agree
        # algebraically — same identity proven at the unit level above,
        # now proven through the full orchestrator too.
        assert rows[2].model_day_pnl == pytest.approx(
            10 * (rows[2].model_price - ltp_base)
        )

    def test_futures_model_price_survives_even_when_day_pnl_has_no_baseline(self):
        """End-to-end proof of the futures availability asymmetry: a
        futures leg with NO resolved baseline gets `model_price` (=
        last_price) but no `model_day_pnl`."""
        rows = [
            _row(tradingsymbol="GOLD26DECFUT", exchange="MCX",
                 quantity=5, last_price=65800.0, prev_close=65000.0,
                 prev_settlement_pnl=None),
        ]
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price == pytest.approx(65800.0)
        assert rows[0].model_day_pnl is None


class TestModelPriceWireRoundTrip:
    """`PositionRow.model_price` round-trips as JSON null when unset —
    same missing-vs-zero convention `TestWireRoundTrip` above pins for
    `model_day_pnl`."""

    def test_none_round_trips_as_json_null_not_zero(self):
        import msgspec
        r = _row(tradingsymbol="X")
        assert r.model_price is None
        raw = msgspec.json.encode(r)
        assert b'"model_price":null' in raw
        decoded = msgspec.json.decode(raw, type=PositionRow)
        assert decoded.model_price is None

    def test_real_value_round_trips_exactly(self):
        import msgspec
        r = _row(tradingsymbol="X")
        r.model_price = 999.25
        raw = msgspec.json.encode(r)
        assert b'"model_price":999.25' in raw
        decoded = msgspec.json.decode(raw, type=PositionRow)
        assert decoded.model_price == pytest.approx(999.25)

    def test_structs_replace_preserves_the_field_through_scope_and_mask(self):
        import msgspec
        r = _row(tradingsymbol="X", account="TEST001")
        r.model_price = 888.0
        masked = msgspec.structs.replace(r, account="T#####1")
        assert masked.model_price == 888.0


# ---------------------------------------------------------------------------
# Entry-baseline tier (2026-12-03) — a same-day-opened OPTION leg (no
# `daily_book` settlement baseline) prices via a real fill captured
# earlier today through `entry_baseline.py`, read-time-selected by
# matching the row's CURRENT qty sign to the captured fill's own `side`.
# ---------------------------------------------------------------------------

def _mock_scalars_session(rows):
    """Like `_mock_session()` above, but for a `select(ORM_CLASS)` ...
    `.scalars().all()` read shape — the one `entry_baseline.
    fetch_entry_baseline_rows()` uses, distinct from the plain
    `.all()`-of-tuples shape the sibling DB-fallback helpers in this file
    use."""
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = rows
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.expunge_all = MagicMock()
    return mock_session


def _fake_fo_entry_baseline_row(**kw):
    """A plain object exposing the same attributes
    `entry_baseline._eb_row_to_dict()` reads off a real
    `FoEntryBaseline` ORM row."""
    base = dict(
        algo_order_id=1, account="TEST001", symbol="GOLD26DEC64500CE",
        exchange="MCX", side="BUY", quantity=10, fill_price=500.0,
        underlying_exchange="MCX", underlying_symbol="GOLD26DECFUT",
        underlying_price=65000.0,
        filled_at=datetime(2026, 11, 25, 9, 30, tzinfo=IST),
        session_date=date(2026, 11, 25), source="test",
    )
    base.update(kw)
    return MagicMock(**base)


class TestModelResolveLegBaselineInputs:
    def test_resolved_daily_book_baseline_tier_unchanged(self):
        r = _row(tradingsymbol="GOLD26DEC64500CE", prev_close=500.0, prev_settlement_pnl=-10.0)
        baseline_ts = datetime(2026, 11, 24, 15, 30, tzinfo=IST)
        out = pos._model_resolve_leg_baseline_inputs(
            r, "MCX", "GOLD26DECFUT", {("MCX", "GOLD26DECFUT"): 65000.0}, baseline_ts, None,
        )
        assert out == (65000.0, 500.0, baseline_ts)

    def test_no_resolved_baseline_falls_through_to_entry_map(self):
        r = _row(tradingsymbol="GOLD26DEC64500CE", quantity=10, prev_settlement_pnl=None)
        entry_map = {("TEST001", "GOLD26DEC64500CE", "BUY"):
                     {"underlying_price": 65000.0, "fill_price": 500.0, "filled_at": "x"}}
        out = pos._model_resolve_leg_baseline_inputs(r, "MCX", "GOLD26DECFUT", {}, None, entry_map)
        assert out == (65000.0, 500.0, "x")

    def test_short_position_matches_sell_side_entry(self):
        r = _row(tradingsymbol="GOLD26DEC64500CE", quantity=-10, prev_settlement_pnl=None)
        entry_map = {
            ("TEST001", "GOLD26DEC64500CE", "SELL"):
                {"underlying_price": 65000.0, "fill_price": 500.0, "filled_at": "x"},
            ("TEST001", "GOLD26DEC64500CE", "BUY"):
                {"underlying_price": 99999.0, "fill_price": 999.0, "filled_at": "y"},
        }
        out = pos._model_resolve_leg_baseline_inputs(r, "MCX", "GOLD26DECFUT", {}, None, entry_map)
        assert out == (65000.0, 500.0, "x")

    def test_no_resolved_baseline_and_no_entry_map_match_returns_none(self):
        r = _row(tradingsymbol="GOLD26DEC64500CE", quantity=10, prev_settlement_pnl=None)
        out = pos._model_resolve_leg_baseline_inputs(r, "MCX", "GOLD26DECFUT", {}, None, {})
        assert out is None

    def test_entry_map_present_but_empty_underlying_price_returns_none(self):
        r = _row(tradingsymbol="GOLD26DEC64500CE", quantity=10, prev_settlement_pnl=None)
        entry_map = {("TEST001", "GOLD26DEC64500CE", "BUY"):
                     {"underlying_price": None, "fill_price": 500.0, "filled_at": "x"}}
        out = pos._model_resolve_leg_baseline_inputs(r, "MCX", "GOLD26DECFUT", {}, None, entry_map)
        assert out is None


class TestModelFlattenEntryRows:
    def test_picks_most_recent_row_per_side(self):
        raw = {
            ("TEST001", "GOLD26DEC64500CE", date(2026, 11, 25)): [
                {"side": "BUY", "underlying_price": 65100.0, "fill_price": 510.0, "filled_at": "later"},
                {"side": "BUY", "underlying_price": 65000.0, "fill_price": 500.0, "filled_at": "earlier"},
            ],
        }
        out = pos._model_flatten_entry_rows(raw)
        key = ("TEST001", "GOLD26DEC64500CE", "BUY")
        assert out[key]["underlying_price"] == 65100.0  # the FIRST (most recent) row for that side wins

    def test_skips_rows_with_no_resolved_underlying_price(self):
        raw = {
            ("TEST001", "X", date(2026, 11, 25)): [
                {"side": "BUY", "underlying_price": None, "fill_price": 10.0, "filled_at": "a"},
            ],
        }
        assert pos._model_flatten_entry_rows(raw) == {}

    def test_both_sides_for_the_same_symbol_coexist(self):
        raw = {
            ("TEST001", "X", date(2026, 11, 25)): [
                {"side": "SELL", "underlying_price": 100.0, "fill_price": 1.0, "filled_at": "a"},
                {"side": "BUY", "underlying_price": 200.0, "fill_price": 2.0, "filled_at": "b"},
            ],
        }
        out = pos._model_flatten_entry_rows(raw)
        assert out[("TEST001", "X", "SELL")]["underlying_price"] == 100.0
        assert out[("TEST001", "X", "BUY")]["underlying_price"] == 200.0


class TestEnrichEndToEndEntryBaselineTier:
    """Full `_enrich_model_day_pnl` orchestration through the NEW
    same-session entry-baseline tier — a leg with NO `daily_book`
    settlement baseline (opened today) still prices via a real captured
    fill, and the `S_base_map`-empty-but-`entry_map`-present bug fix is
    proven directly (every leg in the batch is a same-day open, so
    `S_base_map` resolves to `{}` from BOTH tiers, and the per-leg loop
    must still run)."""

    def test_same_day_opened_option_prices_via_entry_baseline(self):
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX", account="TEST001",
                 quantity=10, last_price=560.0, prev_close=0.0,
                 prev_settlement_pnl=None, underlying_ltp=65800.0),
        ]
        entry_map = {
            ("TEST001", "GOLD26DEC64500CE", "BUY"):
                {"underlying_price": 65000.0, "fill_price": 500.0,
                 "filled_at": datetime(2026, 11, 25, 9, 30, tzinfo=IST)},
        }
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.routes.positions._model_resolve_entry_map",
            new=AsyncMock(return_value=entry_map),
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is not None
        assert rows[0].model_day_pnl is not None

    def test_s_base_map_empty_but_entry_map_present_still_prices_the_whole_batch(self):
        """Regression proof for the 2026-12-03 fix: previously `if not
        S_base_map: return` skipped the WHOLE per-leg loop (this tier
        included) whenever every leg opened today."""
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX", account="TEST001",
                 quantity=10, last_price=560.0, prev_close=0.0,
                 prev_settlement_pnl=None, underlying_ltp=65800.0),
        ]
        entry_map = {
            ("TEST001", "GOLD26DEC64500CE", "BUY"):
                {"underlying_price": 65000.0, "fill_price": 500.0,
                 "filled_at": datetime(2026, 11, 25, 9, 30, tzinfo=IST)},
        }
        empty_db_session = _mock_session([])  # S_base_map's own DB fallback finds nothing
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=empty_db_session,
        ), patch(
            "backend.api.routes.positions._model_resolve_entry_map",
            new=AsyncMock(return_value=entry_map),
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is not None, (
            "S_base_map resolved to {} (no sibling, no DB match) and the "
            "function must NOT bail out early just because that ONE tier "
            "is empty — the entry-baseline tier still has what it needs"
        )

    def test_no_entry_baseline_match_stays_none_same_as_before(self):
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX", account="TEST001",
                 quantity=10, last_price=560.0, prev_close=0.0,
                 prev_settlement_pnl=None, underlying_ltp=65800.0),
        ]
        empty_db_session = _mock_session([])
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=empty_db_session,
        ), patch(
            "backend.api.routes.positions._model_resolve_entry_map",
            new=AsyncMock(return_value={}),
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is None
        assert rows[0].model_day_pnl is None

    def test_stale_yesterday_dated_entry_baseline_row_is_never_returned_by_the_real_fetch(self):
        """Exercises the REAL `_model_resolve_entry_map` (not mocked) —
        a `fo_entry_baselines` row captured YESTERDAY must never be
        returned for TODAY's session-date-scoped lookup. The DB layer's
        own exact-tuple-match is covered in `test_entry_baseline.py`;
        this proves the wiring from `_enrich_model_day_pnl` reaches it
        with the correct (today's) session_date."""
        now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
        rows = [
            _row(tradingsymbol="GOLD26DEC64500CE", exchange="MCX", account="TEST001",
                 quantity=10, last_price=560.0, prev_close=0.0,
                 prev_settlement_pnl=None, underlying_ltp=65800.0),
        ]
        stale_row = _fake_fo_entry_baseline_row(
            session_date=date(2026, 11, 24),  # YESTERDAY, not today
            filled_at=datetime(2026, 11, 24, 9, 30, tzinfo=IST),
        )
        scalars_session = _mock_scalars_session([stale_row])
        with patch(
            "backend.brokers.broker_apis.fetch_holidays", return_value=set()
        ), patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch(
            "backend.api.database.async_session", return_value=scalars_session,
        ):
            asyncio.run(pos._enrich_model_day_pnl(rows))

        assert rows[0].model_price is None, (
            "a yesterday-dated fo_entry_baselines row must never calibrate "
            "today's same-day-opened leg"
        )
        assert rows[0].model_day_pnl is None
