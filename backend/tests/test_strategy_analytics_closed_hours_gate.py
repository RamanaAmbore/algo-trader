"""
P2-A regression (2026-11-29 audit) — `/strategy-analytics` must never call
the live broker while the relevant exchange segment is closed.

Before this fix, `_strategy_analytics_impl` called `_strategy_fetch_bulk_quote`
directly — a bare `broker.quote()` round-trip on every 5s poll, with no
market-hours gate at all, unlike every other data route in this codebase
(CLAUDE.md: "every new data route MUST use" `closed_hours_or_broker()`).

Fix: `_strategy_fetch_quote_gated()` wraps the live call and a new
`_strategy_snapshot_quote_fallback()` (reads frozen `daily_book.ltp`) behind
`closed_hours_or_broker()`, gated on the basket's own single exchange
(MCX vs NFO).

Five quality dimensions:
  SSOT         — the gate wrapper is the ONLY call site `_strategy_analytics_impl`
                 uses to resolve leg quotes; `_strategy_fetch_bulk_quote` itself
                 (the broker_fn) is unchanged and still independently tested.
  Performance  — closed path never does a broker round-trip; one SQL query.
  Stale code   — no second ad-hoc off-hours check duplicating the canonical gate.
  Reusable     — the snapshot fallback returns the EXACT shape the live
                 broker.quote() does, so downstream LTP-chain code needs no
                 branch for "snapshot vs live".
  Correctness  — open segment -> broker_fn called; closed segment -> broker_fn
                 NEVER called, frozen ltp used instead; empty need_quote is a
                 pure no-op (no gate check, no DB call).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# _strategy_snapshot_quote_fallback — the closed-hours snapshot_fn
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_snapshot_fallback_returns_empty_for_no_symbols():
    from backend.api.routes.options import _strategy_snapshot_quote_fallback

    result = await _strategy_snapshot_quote_fallback({})
    assert result == {}


@pytest.mark.asyncio
async def test_snapshot_fallback_shapes_frozen_ltp_as_ohlc_close():
    """The frozen `daily_book.ltp` must surface via the quote dict's
    `ohlc.close` field — the SAME field `_ltp_from_quote()` already reads
    for a stale-but-real price — never `last_price` (reserved for a
    genuinely live tick)."""
    from backend.api.routes.options import _strategy_snapshot_quote_fallback

    need_quote = {"NFO:NIFTY26DEC25000CE": "NIFTY26DEC25000CE"}

    mock_row = MagicMock()
    mock_row.__getitem__ = lambda self, i: {0: "NIFTY26DEC25000CE", 1: 123.45}[i]

    mock_result = MagicMock()
    mock_result.all.return_value = [mock_row]
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("backend.api.database.async_session", return_value=mock_session):
        result = await _strategy_snapshot_quote_fallback(need_quote)

    assert result == {"NFO:NIFTY26DEC25000CE": {"last_price": None, "ohlc": {"close": 123.45}}}


@pytest.mark.asyncio
async def test_snapshot_fallback_omits_symbol_with_no_daily_book_row():
    """A symbol absent from daily_book is simply left out — never a
    fabricated 0 — so the existing avg_cost/estimated fallback chain in
    `_strategy_ltp_apply_fallbacks` still applies for it unchanged."""
    from backend.api.routes.options import _strategy_snapshot_quote_fallback

    need_quote = {"NFO:NIFTY26DEC25000CE": "NIFTY26DEC25000CE"}
    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("backend.api.database.async_session", return_value=mock_session):
        result = await _strategy_snapshot_quote_fallback(need_quote)
    assert result == {}


@pytest.mark.asyncio
async def test_snapshot_fallback_db_error_degrades_to_empty_not_raise():
    from backend.api.routes.options import _strategy_snapshot_quote_fallback

    need_quote = {"NFO:NIFTY26DEC25000CE": "NIFTY26DEC25000CE"}
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db down")):
        result = await _strategy_snapshot_quote_fallback(need_quote)
    assert result == {}


# ---------------------------------------------------------------------------
# _strategy_fetch_quote_gated — THE gate wrapper
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_gated_fetch_calls_broker_when_segment_open():
    """Open segment -> the live broker_fn (`_strategy_fetch_bulk_quote`)
    runs, exactly like pre-fix behaviour."""
    from backend.api.routes.options import _strategy_fetch_quote_gated

    need_quote = {"NFO:NIFTY26DEC25000CE": "NIFTY26DEC25000CE"}
    price_broker = MagicMock()
    price_broker.quote = MagicMock(return_value={"NFO:NIFTY26DEC25000CE": {"last_price": 150.0}})

    with patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=True):
        result = await _strategy_fetch_quote_gated(need_quote, price_broker, "NIFTY")

    price_broker.quote.assert_called_once()
    assert result["NFO:NIFTY26DEC25000CE"]["last_price"] == 150.0


@pytest.mark.asyncio
async def test_gated_fetch_never_calls_broker_when_segment_closed():
    """THE P2-A regression. Closed segment -> the live broker_fn must
    NEVER be invoked at all; the frozen snapshot fallback is used
    instead."""
    from backend.api.routes.options import _strategy_fetch_quote_gated

    need_quote = {"NFO:NIFTY26DEC25000CE": "NIFTY26DEC25000CE"}
    price_broker = MagicMock()
    price_broker.quote = MagicMock(
        side_effect=AssertionError("broker.quote() must NEVER be called while closed")
    )

    mock_row = MagicMock()
    mock_row.__getitem__ = lambda self, i: {0: "NIFTY26DEC25000CE", 1: 142.0}[i]
    mock_result = MagicMock()
    mock_result.all.return_value = [mock_row]
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=False), \
         patch("backend.api.database.async_session", return_value=mock_session):
        result = await _strategy_fetch_quote_gated(need_quote, price_broker, "NIFTY")

    price_broker.quote.assert_not_called()
    assert result["NFO:NIFTY26DEC25000CE"]["ohlc"]["close"] == 142.0


@pytest.mark.asyncio
async def test_gated_fetch_gates_on_mcx_for_a_commodity_underlying():
    """An MCX basket gates on MCX's own close, not NSE's — the
    `segment_exchanges` param must reflect the basket's real exchange."""
    from backend.api.routes.options import _strategy_fetch_quote_gated

    need_quote = {"MCX:CRUDEOIL26DECFUT": "CRUDEOIL26DECFUT"}
    price_broker = MagicMock()
    price_broker.quote = MagicMock(return_value={})

    captured_exchanges = []

    def _fake_open(exchanges=None):
        captured_exchanges.append(exchanges)
        return True

    with patch("backend.api.helpers.snapshot_gate._any_segment_open", side_effect=_fake_open):
        await _strategy_fetch_quote_gated(need_quote, price_broker, "CRUDEOIL")

    assert captured_exchanges == [["MCX"]]


@pytest.mark.asyncio
async def test_gated_fetch_empty_need_quote_is_a_pure_noop():
    """An empty need_quote (every leg already has an explicit ltp/avg_cost)
    must short-circuit before even checking the gate — no DB call, no
    broker call, matching the pre-fix fast path exactly."""
    from backend.api.routes.options import _strategy_fetch_quote_gated

    price_broker = MagicMock()
    price_broker.quote = MagicMock(side_effect=AssertionError("must not be called"))

    with patch("backend.api.helpers.snapshot_gate._any_segment_open",
               side_effect=AssertionError("gate must not even be checked")):
        result = await _strategy_fetch_quote_gated({}, price_broker, "NIFTY")
    assert result == {}
