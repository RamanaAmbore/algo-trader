"""`theoretical_daily_loss` field on `PositionsResponse` — NavStrip's
"Adjusted Market Change" node (2026-11-28/29).

Reuses `_portfolio_theoretical_loss_daily()` (grammar.py) VERBATIM — no
new Black-Scholes/Black-76 math anywhere in this change. The problem this
field solves: that function needs `ctx.position_rows`/`ctx.spot_prices`/
`ctx.alert_state`/`ctx.now`, all four of which live only inside the
background performance task's own long-lived, in-process `alert_state`
closure — never reachable from an HTTP route directly, and never
persisted to the DB. `agent_engine._publish_live_theo_daily_loss()`
publishes the value `run_cycle` already computes it from, once per LIVE
tick, into a small in-process cache; `agent_engine.get_live_theoretical_
daily_loss()` is the read-only accessor a route calls synchronously.

Five quality dimensions:
  SSOT        — the round-trip test (`TestPublishAndReadRoundTrip`) feeds
                a REAL baseline fixture through the REAL grammar function
                via the REAL publish/read pair, asserting it equals a
                direct call to `grammar._portfolio_theoretical_loss_
                daily()` on the identical shim — proves no second,
                independently-reimplemented computation exists.
  Correctness — sim/replay gating, partial-outage/empty-position-rows
                skip (freeze-to-last-good), the genuine-None-vs-no-tick-
                yet distinction, the overnight session-rollover
                staleness freeze, and the route wrapper's own
                never-raise contract are each covered by a scenario that
                would fail if any one of those guards were missing.
  Performance — pure in-memory Context/SimpleNamespace + a dict cache, no
                DB or broker I/O anywhere in this file.
  Reuse       — borrows the exact option-baseline dict shape and decay
                scenario pattern from `test_loss_positions_total_
                theoretical_redesign.py`'s own `TestThetaDecayFiresLeaf1
                AndLeaf3`, rather than inventing a new fixture shape.
  UX          — missing-vs-zero convention asserted explicitly: every
                "no value" case is checked with `is None`, never a bare
                falsy/0.0 comparison, and the msgspec round-trip checks
                the literal JSON bytes carry `null`, never `0`.

AMENDED 2026-12-01 — the HTTP DISPLAY path was redesigned; the classes
below split into two groups accordingly:

  - `TestPublishAndReadRoundTrip`, `TestSimAndReplayNeverPublish`,
    `TestPartialOutageAndEmptyPositionRowsFreezeToLastGood`,
    `TestGenuineNoneValuePublishesAsNone`,
    `TestStaleCacheFromPriorSessionReadsNone`, `TestObservabilityLogging`
    all test `agent_engine.py`'s `_publish_live_theo_daily_loss()` /
    `get_live_theoretical_daily_loss()` / `_LIVE_THEO_DAILY_LOSS_CACHE`
    DIRECTLY — these are the SEPARATE, untouched `loss-positions-total`
    loss-guard feature's own machinery (still called from
    `agent_engine.run_cycle()` for the guard's own purposes) and remain
    fully valid, unchanged, and green.
  - `TestRouteWrapperNeverRaises` tested `routes/positions.py:_live_
    theoretical_daily_loss()`, the HTTP-display wrapper around the above
    cache — that wrapper is REMOVED (the route no longer reads the
    process-memory cache at all; see `positions.py`'s own module comment
    above `_enrich_theoretical_day_pnl`). Removed below accordingly. The
    new per-row `PositionRow.theoretical_day_pnl` field's own tests live
    in `test_positions_theoretical_day_pnl_per_row.py`.
  - `TestSchemaNullSafety` tests the KEPT `PositionsResponse.
    theoretical_daily_loss` schema field directly (still present —
    `positions_helpers.py:_apply_trader_scope()` still references it —
    just no longer populated by this route) and remains valid.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import msgspec
import pytest

from backend.api.algo import agent_engine as ae
from backend.api.algo import grammar as g
from backend.api.algo.derivatives import black_76, days_to_expiry
from backend.api.schemas import PositionsResponse


@pytest.fixture(autouse=True)
def _reset_live_theo_cache():
    """Every test gets a clean, independent `_LIVE_THEO_DAILY_LOSS_CACHE`
    — otherwise test order could leak a published value from one test
    into another's "no tick yet" assertion."""
    prior = dict(ae._LIVE_THEO_DAILY_LOSS_CACHE)
    ae._LIVE_THEO_DAILY_LOSS_CACHE["value"] = None
    ae._LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] = None
    yield
    ae._LIVE_THEO_DAILY_LOSS_CACHE.clear()
    ae._LIVE_THEO_DAILY_LOSS_CACHE.update(prior)


def _decay_fixture(now1: datetime):
    """Same CRUDEOIL pure-theta-decay scenario
    `TestThetaDecayFiresLeaf1AndLeaf3` uses — a real baseline, real
    position row, real spot — guaranteed to produce a real, non-None
    `_portfolio_theoretical_loss_daily()` value (a real theoretical
    loss, since decay with frozen σ and flat spot is a genuine
    time-value bleed)."""
    S_base, K, sigma_real = 5550.0, 5500.0, 0.22
    expiry = date(2026, 10, 30)
    now0 = datetime(2026, 9, 25, 10, 0, 0)
    T_base = days_to_expiry(expiry, ref=now0, close_time=(23, 30)) / 365.0
    ltp_base = black_76(S_base, K, T_base, 0.07, sigma_real, 'CE')
    qty = 3000
    baseline = {'CRUDEOIL26OCT5500CE': {
        'kind': 'opt', 'ltp_base': ltp_base, 'S_base': S_base,
        'sigma_base': sigma_real, 'K': K, 'opt_type': 'CE',
        'expiry': expiry, 'is_mcx': True, 'qty': qty, 'dcv_base': 0.0,
    }}
    rows = [{'tradingsymbol': 'CRUDEOIL26OCT5500CE', 'quantity': qty,
             'underlying': 'CRUDEOIL', 'average_price': ltp_base}]
    spot_prices = {'CRUDEOIL': S_base}
    alert_state = {'underlying_theo_baseline': baseline}
    return alert_state, rows, spot_prices, now1


class TestPublishAndReadRoundTrip:
    """The field's value is IDENTICAL to a direct call of the existing
    grammar function on the same inputs — never a second computation."""

    def test_published_value_matches_direct_grammar_call(self):
        now1 = datetime(2026, 10, 28, 10, 0, 0)  # near expiry — pure decay
        alert_state, rows, spot_prices, now = _decay_fixture(now1)

        from types import SimpleNamespace
        ctx_like = SimpleNamespace(
            position_rows=rows, spot_prices=spot_prices,
            alert_state=alert_state, now=now,
        )
        expected = g._portfolio_theoretical_loss_daily(ctx_like)
        assert expected is not None and expected < 0, (
            f"fixture sanity: pure decay must be a real negative theoretical "
            f"move, got {expected}"
        )

        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        got = ae.get_live_theoretical_daily_loss(now)
        assert got == pytest.approx(expected), (
            f"published/read value must equal the direct grammar call, "
            f"got {got} vs {expected}"
        )


class TestSimAndReplayNeverPublish:
    """A sim or replay tick's fabricated baseline must never leak onto
    the live NavStrip's cache."""

    def test_sim_mode_tick_does_not_publish(self):
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        assert ae.get_live_theoretical_daily_loss(now) is None, (
            "sanity: cache must start empty"
        )
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=True, replay_mode=False,
        )
        assert ae.get_live_theoretical_daily_loss(now) is None, (
            "a sim-mode tick must never publish into the live cache"
        )

    def test_replay_mode_tick_does_not_publish(self):
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=True,
        )
        assert ae.get_live_theoretical_daily_loss(now) is None, (
            "a replay-mode tick must never publish into the live cache"
        )

    def test_live_tick_after_sim_attempt_still_publishes_correctly(self):
        """A sim tick skipping must not corrupt the cache for the NEXT
        genuine live tick."""
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=True, replay_mode=False,
        )
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        got = ae.get_live_theoretical_daily_loss(now)
        assert got is not None and got < 0, f"expected a real value, got {got}"


class TestPartialOutageAndEmptyPositionRowsFreezeToLastGood:
    """A degraded tick must never overwrite a good cached value with an
    understated (or blank) one — same contract as the existing
    `_update_portfolio_theo_total_history` outage guards."""

    def test_empty_position_rows_keeps_prior_value(self):
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        good = ae.get_live_theoretical_daily_loss(now)
        assert good is not None

        # Next tick: a full outage (empty position_rows) — must freeze.
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now + timedelta(minutes=5),
            position_rows=[], spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        assert ae.get_live_theoretical_daily_loss(now + timedelta(minutes=5)) == good, (
            "an empty-position_rows (outage) tick must never clobber the "
            "last good cached value"
        )

    def test_partial_outage_flagged_sum_positions_keeps_prior_value(self):
        import pandas as pd
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        good = ae.get_live_theoretical_daily_loss(now)
        assert good is not None

        flagged = pd.DataFrame([{'account': 'TOTAL'}])
        flagged.attrs['partial_outage'] = True
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now + timedelta(minutes=5),
            position_rows=rows, spot_prices=spot_prices,
            sum_positions=flagged, sim_mode=False, replay_mode=False,
        )
        assert ae.get_live_theoretical_daily_loss(now + timedelta(minutes=5)) == good, (
            "a partial-outage-flagged tick must never clobber the last "
            "good cached value"
        )


class TestGenuineNoneValuePublishesAsNone:
    """A genuine 'no F&O book held' answer from the grammar function must
    publish as None — not be confused with 'no tick has run yet'."""

    def test_equity_only_rows_publish_none_not_skip(self):
        now = datetime(2026, 10, 28, 10, 0, 0)
        # Non-empty position_rows (so the outage guard does NOT skip),
        # but no row carries a truthy 'underlying' key (pure equity) —
        # `_portfolio_theoretical_loss_daily` genuinely returns None here.
        rows = [{'tradingsymbol': 'RELIANCE', 'quantity': 10,
                 'average_price': 2500.0}]
        ae._publish_live_theo_daily_loss(
            alert_state={}, now=now, position_rows=rows,
            spot_prices={}, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        # A real publish happened (computed_at is set), value is None.
        assert ae._LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] == now, (
            "an equity-only tick is NOT an outage — it must still publish "
            "(with value=None), not silently skip"
        )
        assert ae.get_live_theoretical_daily_loss(now) is None


class TestStaleCacheFromPriorSessionReadsNone:
    """A cached value whose own tick belongs to a PRIOR trading session
    must never sit next to today's live Day P&L."""

    def test_prior_session_value_reads_none(self):
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        assert ae.get_live_theoretical_daily_loss(now) is not None

        next_session_now = now + timedelta(days=2)  # clearly a new session
        assert ae.get_live_theoretical_daily_loss(next_session_now) is None, (
            "a cached value from a prior trading session must read as "
            "None once the session has rolled over, never stale data"
        )

    def test_cold_start_with_no_tick_yet_reads_none(self):
        now = datetime(2026, 10, 28, 10, 0, 0)
        assert ae.get_live_theoretical_daily_loss(now) is None


# `TestRouteWrapperNeverRaises` REMOVED 2026-12-01 — it tested
# `routes/positions.py:_live_theoretical_daily_loss()`, the HTTP-display
# wrapper around `agent_engine.get_live_theoretical_daily_loss()`. That
# wrapper no longer exists: the route was redesigned to compute a
# per-row `theoretical_day_pnl` fresh from durable data instead of
# reading this process-memory cache (see `positions.py`'s own module
# comment above `_enrich_theoretical_day_pnl`, and `schemas.py`'s
# `PositionsResponse.theoretical_daily_loss` field docstring). The new
# field's never-raise contract is covered by
# `test_positions_theoretical_day_pnl_per_row.py`'s own
# `TestEnrichmentNeverRaises`.


class TestSchemaNullSafety:
    """`None` must serialise as JSON `null`, never a coerced `0` — this
    codebase's missing-vs-zero convention, applied to this new field."""

    def test_none_round_trips_as_json_null_not_zero(self):
        resp = PositionsResponse(rows=[], summary=[], refreshed_at="2026-10-28T10:00:00")
        assert resp.theoretical_daily_loss is None
        raw = msgspec.json.encode(resp)
        assert b'"theoretical_daily_loss":null' in raw, (
            f"expected a literal JSON null, got: {raw!r}"
        )
        decoded = msgspec.json.decode(raw, type=PositionsResponse)
        assert decoded.theoretical_daily_loss is None

    def test_real_value_round_trips_exactly(self):
        resp = PositionsResponse(
            rows=[], summary=[], refreshed_at="2026-10-28T10:00:00",
            theoretical_daily_loss=-123456.78,
        )
        raw = msgspec.json.encode(resp)
        decoded = msgspec.json.decode(raw, type=PositionsResponse)
        assert decoded.theoretical_daily_loss == pytest.approx(-123456.78)

    def test_field_additive_existing_construction_sites_unaffected(self):
        """Every pre-existing `PositionsResponse(...)` call site that
        doesn't pass `theoretical_daily_loss` must keep working exactly
        as before — default `None`, no required-field break."""
        resp = PositionsResponse(
            rows=[], summary=[], refreshed_at="x", as_of=None,
            stale_accounts=["ACC1"], symbol_summary=[],
        )
        assert resp.theoretical_daily_loss is None


class TestObservabilityLogging:
    """Purely additive INFO-level logging on the silent-null branches
    (2026-12-01) — makes a NavStrip "Theoretical Day P&L" slot stuck on
    "—" diagnosable from prod logs alone (`grep "\\[THEO-DAILY-LOSS\\]"`).
    `ae.logger` has `propagate=False` (see `ramboq_logger.get_logger`'s
    own docstring), so `caplog` never sees it — patch the logger method
    directly instead, same pattern `test_actions_agent_kind_context.py`
    uses for `emit_log`'s own log-line assertions."""

    def test_sim_mode_tick_logs_the_skip_reason(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=True, replay_mode=False,
        )
        assert any(
            "[THEO-DAILY-LOSS]" in a[0] and "skipped this tick" in a[0]
            for a, _k in lines
        )

    def test_replay_mode_tick_logs_the_skip_reason(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=True,
        )
        assert any("[THEO-DAILY-LOSS]" in a[0] for a, _k in lines)

    def test_empty_position_rows_logs_the_outage_skip(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now = datetime(2026, 10, 28, 10, 0, 0)
        ae._publish_live_theo_daily_loss(
            alert_state={}, now=now, position_rows=[],
            spot_prices={}, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        assert any(
            "[THEO-DAILY-LOSS]" in a[0] and "no position_rows" in (a[1] if len(a) > 1 else "")
            for a, _k in lines
        )

    def test_partial_outage_flagged_sum_positions_logs_the_skip(self, monkeypatch):
        import pandas as pd
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        flagged = pd.DataFrame([{'account': 'TOTAL'}])
        flagged.attrs['partial_outage'] = True
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=flagged,
            sim_mode=False, replay_mode=False,
        )
        assert any(
            "[THEO-DAILY-LOSS]" in a[0] and "partial-outage" in (a[1] if len(a) > 1 else "")
            for a, _k in lines
        )

    def test_reprice_exception_logs_the_skip_with_the_exception(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        monkeypatch.setattr(
            g, "_portfolio_theoretical_loss_daily",
            lambda ctx: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        assert any(
            "[THEO-DAILY-LOSS]" in a[0] and "reprice exception" in a[0]
            for a, _k in lines
        )

    def test_stale_session_rollover_logs_the_reason(self, monkeypatch):
        lines = []
        monkeypatch.setattr(
            ae.logger, "info", lambda *a, **k: lines.append((a, k)),
        )
        now1 = datetime(2026, 10, 28, 10, 0, 0)
        alert_state, rows, spot_prices, now = _decay_fixture(now1)
        ae._publish_live_theo_daily_loss(
            alert_state=alert_state, now=now, position_rows=rows,
            spot_prices=spot_prices, sum_positions=None,
            sim_mode=False, replay_mode=False,
        )
        next_session_now = now + timedelta(days=2)
        out = ae.get_live_theoretical_daily_loss(next_session_now)
        assert out is None
        assert any(
            "[THEO-DAILY-LOSS]" in a[0] and "stale cache" in a[0]
            for a, _k in lines
        )
