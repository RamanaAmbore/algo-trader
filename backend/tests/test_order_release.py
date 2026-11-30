"""Release checks: position must match, and the held order must be HELD."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo.order_release import (
    _find_net_qty,
    _positions_data_unreliable,
    _positions_net_rows_from_dfs,
    position_matches,
)


def test_sell_close_needs_matching_long_position():
    assert position_matches("SELL", 200, 200) == (True, "ok")


def test_sell_close_refused_when_position_changed():
    ok, why = position_matches("SELL", 200, 100)
    assert ok is False and "position changed" in why


def test_buy_close_needs_matching_short_position():
    assert position_matches("BUY", 200, -200) == (True, "ok")
    assert position_matches("BUY", 200, 200)[0] is False


def test_find_net_qty_matches_symbol_and_exchange():
    positions = {"net": [
        {"tradingsymbol": "CRUDEOIL26OCT8600CE", "exchange": "MCX", "quantity": 200},
        {"tradingsymbol": "CRUDEOIL26OCT8600CE", "exchange": "NFO", "quantity": 5},
    ]}
    assert _find_net_qty(positions, "CRUDEOIL26OCT8600CE", "MCX") == 200
    assert _find_net_qty(positions, "CRUDEOIL26OCT8700CE", "MCX") == 0
    assert _find_net_qty({}, "X", "MCX") == 0


# ── Fix 3 — MCX expiry-close release unit mismatch ──────────────────────
#
# Kite ships MCX/NCO intraday `quantity` in LOTS; `row.quantity` on a held
# expiry-close AlgoOrder is already in CONTRACTS (it came from
# ExpiryEngine._fetch_option_positions -> broker_apis.fetch_positions(),
# which normalises via _annotate_lot_size). Comparing a raw
# `broker.positions()` call (lots) against `row.quantity` (contracts)
# always refused a real, unchanged 1-lot MCX position. See CLAUDE.md's
# "Option qty vs lot_size" guard.

def _mcx_positions_frame(quantity_lots: int, multiplier: int = 100,
                         symbol: str = "CRUDEOIL26OCT8600CE",
                         exchange: str = "MCX") -> "pd.DataFrame":
    """Build a RAW Kite-shape positions row (quantity in LOTS, as Kite
    actually ships it for MCX/NCO) and run it through the REAL
    `_annotate_lot_size` — exactly what `broker_apis._fetch_positions_local`
    does — so the test frame is produced by the real normalisation
    pipeline, not hand-fed already-correct contracts."""
    from backend.brokers.broker_apis import _annotate_lot_size
    df = pd.DataFrame([{
        "tradingsymbol": symbol, "exchange": exchange,
        "quantity": quantity_lots, "multiplier": multiplier,
    }])
    _annotate_lot_size(df)
    return df


def test_positions_net_rows_from_dfs_reads_normalized_contracts():
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    assert frame.iloc[0]["quantity"] == 100  # 1 lot * 100 multiplier = 100 contracts
    rows = _positions_net_rows_from_dfs([frame])
    assert rows == [{"tradingsymbol": "CRUDEOIL26OCT8600CE", "exchange": "MCX", "quantity": 100}]


def test_positions_net_rows_from_dfs_skips_empty_and_none_frames():
    assert _positions_net_rows_from_dfs(None) == []
    assert _positions_net_rows_from_dfs([]) == []
    assert _positions_net_rows_from_dfs([None, pd.DataFrame()]) == []


@pytest.mark.parametrize("attrs", [
    {"stale": True}, {"fetch_failed": True}, {"circuit_open": True}, {"interval_skipped": True},
])
def test_positions_data_unreliable_detects_each_degraded_attr(attrs):
    df = pd.DataFrame([{"tradingsymbol": "X", "exchange": "MCX", "quantity": 1}])
    df.attrs.update(attrs)
    assert _positions_data_unreliable([df]) is True


def test_positions_data_unreliable_false_for_clean_frame():
    df = pd.DataFrame([{"tradingsymbol": "X", "exchange": "MCX", "quantity": 1}])
    assert _positions_data_unreliable([df]) is False
    assert _positions_data_unreliable([]) is False


def _mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


def _held_expiry_row(**extra) -> SimpleNamespace:
    base = dict(
        id=501, status="HELD", hold_json="{}", detail="",
        account="ZG0790", symbol="CRUDEOIL26OCT8600CE", exchange="MCX",
        transaction_type="SELL", quantity=100, product="NRML",
    )
    base.update(extra)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_release_mcx_expiry_close_succeeds_with_normalized_contracts():
    """1 lot held (100 contracts, row.quantity already in contracts) must
    match a broker book that still reports exactly 1 lot (quantity=1,
    multiplier=100) once normalised — proving the comparison runs on the
    SAME unit on both sides, and release no longer calls raw
    `broker.positions()` at all."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote.return_value = {
        "MCX:CRUDEOIL26OCT8600CE": {
            "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
            "last_price": 100.1,
            "lower_circuit_limit": 50.0,
            "upper_circuit_limit": 200.0,
        }
    }

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock), \
         patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                    {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
         patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
         patch("backend.api.algo.chase.chase_order", new_callable=AsyncMock):
        result = await m.release_held_order(501, actor="operator")
        await asyncio.sleep(0)

    assert result["ok"] is True
    assert row.status == "OPEN"
    mock_broker.positions.assert_not_called()


@pytest.mark.asyncio
async def test_release_mcx_expiry_close_refused_when_position_sign_flips():
    """Held row expects 1 lot (100 contracts, SELL) closed, but the
    broker book now shows a SHORT 1 lot (-100 contracts) — the
    direction genuinely flipped, which `position_matches`'s sign +
    magnitude rule (2026-11-23 fix) must still refuse: a SELL-close
    needs the account still net LONG, not short.

    This replaces the OLD `test_release_mcx_expiry_close_refused_when_
    quantity_really_changed`, which asserted that net=+200 against an
    expected +100 SELL-close was refused — that was the exact bug this
    fix closes (see `position_matches`'s own docstring): a partially-
    netted MCX leg's HELD `quantity` is the netting RESIDUAL, not the
    gross symbol position, so "broker shows MORE in the SAME direction"
    is the normal, legitimate case, not a position change — see
    `test_release_mcx_expiry_close_succeeds_when_broker_shows_more_than_
    the_residual` below for that corrected case."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=-1, multiplier=100)
    mock_broker = MagicMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
        result = await m.release_held_order(501, actor="operator")

    assert result["ok"] is False
    assert "position changed" in result["reason"]
    assert row.status == "HELD"
    mock_broker.positions.assert_not_called()


@pytest.mark.asyncio
async def test_release_mcx_expiry_close_succeeds_when_broker_shows_more_than_the_residual():
    """2026-11-23 fix — the actual bug: a HELD row's `quantity` (100
    contracts / 1 lot, SELL) is a netting RESIDUAL, not the gross
    symbol position. A real MCX leg that was long 2 lots, netted 1 lot
    away against a partner, and left a 1-lot residual to close, still
    shows net=+200 (2 lots) at the broker — the OLD exact-equality
    `position_matches` wrongly refused this every time. The release
    must now proceed past the position check to the price check (and
    succeed, given a valid quote/tick)."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=2, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote = MagicMock(return_value={
        "MCX:CRUDEOIL26OCT8600CE": {
            "last_price": 130.0,
            "depth": {"buy": [{"price": 129.0}], "sell": [{"price": 131.0}]},
            "lower_circuit_limit": 0.0,
            "upper_circuit_limit": 0.0,
        }
    })

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new=AsyncMock()), \
         patch("backend.api.routes.orders_helpers._TICK_INDEX",
               {("MCX", "CRUDEOIL26OCT8600CE"): 1.0}), \
         patch("backend.api.algo.chase.chase_order", new=AsyncMock()):
        result = await m.release_held_order(501, actor="operator")

    assert result["ok"] is True, result
    assert row.status == "OPEN"


@pytest.mark.asyncio
async def test_release_settled_flat_position_auto_resolves_to_cancelled():
    """Audit finding #12 (2026-11-24): a HELD row whose position has
    already settled flat (net==0, confirmed via a FRESH, non-degraded
    fetch) must stop retrying forever — it resolves to a terminal
    CANCELLED status, clears hold_json, and writes an order_event,
    instead of looping at {"ok": False, "status": "HELD"} every poll."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=0, multiplier=100)
    mock_broker = MagicMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.algo.order_events.write_event",
               new_callable=AsyncMock) as mock_write:
        result = await m.release_held_order(501, actor="auto-release")

    assert result["ok"] is False
    assert result["status"] == "CANCELLED"
    assert row.status == "CANCELLED"
    assert row.hold_json is None
    mock_write.assert_called_once()
    assert mock_write.call_args.args[1] == "released"
    mock_broker.quote.assert_not_called()


@pytest.mark.asyncio
async def test_release_ambiguous_nonzero_mismatch_still_retries_forever_unchanged():
    """The OTHER side of finding #12: a non-zero but mismatched net
    (ambiguous, not confirmed flat) must keep its pre-fix behaviour —
    stays HELD, retried next sweep, no CANCELLED transition."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=-1, multiplier=100)
    mock_broker = MagicMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.algo.order_events.write_event",
               new_callable=AsyncMock) as mock_write:
        result = await m.release_held_order(501, actor="auto-release")

    assert result["status"] == "HELD"
    assert row.status == "HELD"
    assert row.hold_json == "{}"  # unchanged
    mock_write.assert_not_called()


@pytest.mark.asyncio
async def test_release_refuses_when_positions_data_is_stale():
    """A degraded/substituted positions read must fail closed instead of
    comparing against a possibly-outdated last-known-good frame."""
    from backend.api.algo import order_release as m

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    frame.attrs["stale"] = True
    mock_broker = MagicMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
        result = await m.release_held_order(501, actor="operator")

    assert result["ok"] is False
    assert "stale" in result["reason"] or "unavailable" in result["reason"]
    assert row.status == "HELD"


# ── Fix 2 — release_held_order must clear hold_json ─────────────────────
#
# orders_held.py's list_held query matches `status == "HELD" OR
# hold_json IS NOT NULL`. release_held_order set status="OPEN" but never
# cleared hold_json, so a released expiry-close row stayed stuck in
# HeldOrdersCard forever (both Release and Cancel on it then 409'd,
# "not HELD").

def _list_held_predicate_matches(row) -> bool:
    """Mirrors orders_held.py:list_held's SQLAlchemy filter
    (`or_(AlgoOrder.status == "HELD", AlgoOrder.hold_json.isnot(None))`)
    as a plain Python predicate over an already-fetched row."""
    return row.status == "HELD" or row.hold_json is not None


@pytest.mark.asyncio
async def test_release_clears_hold_json_so_row_no_longer_matches_list_held():
    from backend.api.algo import order_release as m
    from datetime import datetime, timezone
    from backend.api.algo.order_hold import HoldCategory, hold_record

    row = _held_expiry_row(hold_json=hold_record(
        HoldCategory.EXPIRY_CLOSE, "expiry close", "CHASE_MED", None,
        datetime.now(timezone.utc),
    ))
    assert _list_held_predicate_matches(row) is True  # sanity: starts HELD

    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote.return_value = {
        "MCX:CRUDEOIL26OCT8600CE": {
            "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
            "last_price": 100.1,
            "lower_circuit_limit": 50.0,
            "upper_circuit_limit": 200.0,
        }
    }

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock), \
         patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                    {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
         patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
         patch("backend.api.algo.chase.chase_order", new_callable=AsyncMock):
        result = await m.release_held_order(501, actor="operator")
        await asyncio.sleep(0)

    assert result["ok"] is True
    assert row.status == "OPEN"
    assert row.hold_json is None
    assert _list_held_predicate_matches(row) is False


# ── P1 fix (2026-10 audit) — manual-vs-agent origin on resumed chase ────
#
# `alert_utils._classify_order_origin_label()` treats `agent_id is not
# None` as "this order was agent-fired". A manually-placed order's
# `AlgoOrder.agent_id` is NOT None — it's the real id of the synthetic
# "manual" Agent row (MANUAL_AGENT). `release_held_order` must collapse
# that sentinel id back to None before threading it into the resumed
# `chase_order()` call, or a failure alert for an originally-manual
# order would be mislabeled `[Agent]` instead of `[Manual]`.

@pytest.mark.asyncio
async def test_release_held_order_resumes_manual_order_with_agent_id_collapsed_to_none():
    from backend.api.algo import order_release as m

    row = _held_expiry_row(agent_id=99)
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote.return_value = {
        "MCX:CRUDEOIL26OCT8600CE": {
            "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
            "last_price": 100.1,
            "lower_circuit_limit": 50.0,
            "upper_circuit_limit": 200.0,
        }
    }
    mock_chase_order = AsyncMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock), \
         patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                    {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
         patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
         patch("backend.api.algo.chase.chase_order", mock_chase_order), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug",
               new=AsyncMock(return_value=99)):
        result = await m.release_held_order(501, actor="operator")
        await asyncio.sleep(0)

    assert result["ok"] is True
    mock_chase_order.assert_called_once()
    assert mock_chase_order.call_args.kwargs["agent_id"] is None


@pytest.mark.asyncio
async def test_release_held_order_resumes_real_agent_order_with_agent_id_preserved():
    from backend.api.algo import order_release as m

    row = _held_expiry_row(agent_id=7)
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote.return_value = {
        "MCX:CRUDEOIL26OCT8600CE": {
            "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
            "last_price": 100.1,
            "lower_circuit_limit": 50.0,
            "upper_circuit_limit": 200.0,
        }
    }
    mock_chase_order = AsyncMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock), \
         patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                    {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
         patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
         patch("backend.api.algo.chase.chase_order", mock_chase_order), \
         patch("backend.api.algo.agent_engine.get_agent_id_by_slug",
               new=AsyncMock(return_value=99)):
        result = await m.release_held_order(501, actor="operator")
        await asyncio.sleep(0)

    assert result["ok"] is True
    mock_chase_order.assert_called_once()
    assert mock_chase_order.call_args.kwargs["agent_id"] == 7


# ─────────────────────────────────────────────────────────────────────────
# R4 (2026-11-29 audit fix): release_held_order must mark chase-active
# BEFORE the OPEN-status commit, matching release_repeated_rejection_
# hold's already-correct ordering — and the spawned _chase_released task
# must release that mark in a `finally`, mirroring _resume_chase_after_hold.
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_release_held_order_marks_chase_active_before_commit():
    """Without the fix, the row commits status='OPEN' with no active-chase
    marker set — leaving a window where the ~3s /chases/active reconcile
    sweep could see an OPEN row with a stale broker_order_id and flip it
    to REJECTED before the resumed chase_order() call ever starts."""
    from backend.api.algo import order_release as m
    from backend.api.algo.chase import is_chase_active

    row = _held_expiry_row()
    mock_session = _mock_session(row)
    frame = _mcx_positions_frame(quantity_lots=1, multiplier=100)
    mock_broker = MagicMock()
    mock_broker.quote.return_value = {
        "MCX:CRUDEOIL26OCT8600CE": {
            "depth": {"buy": [{"price": 100.0}], "sell": [{"price": 100.2}]},
            "last_price": 100.1,
            "lower_circuit_limit": 50.0,
            "upper_circuit_limit": 200.0,
        }
    }
    observed = {}

    async def _snapshot_at_commit():
        observed["active_at_commit"] = is_chase_active(row.id)

    mock_session.commit.side_effect = _snapshot_at_commit

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.brokers.get_broker", return_value=mock_broker), \
         patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]), \
         patch("backend.api.routes.orders_helpers._ensure_tick_index", new_callable=AsyncMock), \
         patch.dict("backend.api.routes.orders_helpers._TICK_INDEX",
                    {("MCX", "CRUDEOIL26OCT8600CE"): 0.1}, clear=True), \
         patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock), \
         patch("backend.api.algo.chase.chase_order", new_callable=AsyncMock):
        result = await m.release_held_order(row.id, actor="operator")
        # Mark must already be set by the time status="OPEN" is committed.
        assert observed.get("active_at_commit") is True
        await asyncio.sleep(0)

    assert result["ok"] is True
    # The spawned _chase_released task's `finally` must release the mark
    # once chase_order() (mocked, returns instantly) has run.
    assert is_chase_active(row.id) is False


@pytest.mark.asyncio
async def test_chase_released_unmarks_active_even_when_chase_order_raises():
    """`_chase_released`'s own `finally` must call `_ch_mark_chase_
    inactive` even when `chase_order()` itself raises — otherwise the
    pre-emptive mark `release_held_order` takes leaks forever, hiding the
    row from `_recover_stuck_open_agent_close_rows`'s stuck-OPEN sweep."""
    from backend.api.algo import order_release as m
    from backend.api.algo.chase import _ch_mark_chase_active, is_chase_active

    _ch_mark_chase_active(90210)
    assert is_chase_active(90210) is True

    with patch("backend.api.algo.chase.chase_order",
               new_callable=AsyncMock, side_effect=RuntimeError("boom")):
        await m._chase_released(
            90210, "ZG0790", "CRUDEOIL26OCT8600CE", "MCX", "SELL", 100,
            "NRML", level="high",
        )

    assert is_chase_active(90210) is False
