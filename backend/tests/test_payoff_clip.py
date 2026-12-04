"""Tests for the payoff-clip video generator.

- `backend/api/algo/payoff_clip.py` — reconstruction (`daily_book` as the
  per-day truth source, `broker_pnl_history` tradebook rows for trade/
  settlement labelling and today's live extension, today's `AlgoOrder`
  fills), the at-expiry curve builder (`render_frame_curve`), and the
  matplotlib + ffmpeg render pipeline (`generate_clip_video`).
- `backend/api/routes/derivatives.py` — auth (strict JWT, never demo),
  RBAC account-scoping (mirrors `/api/positions`), and account-masking
  guarantees.

DB tests use a real in-memory SQLite engine (the established pattern in
this test suite — see `test_daily_snapshot.py` / `test_dhan_pnl_reconciliation.py`)
with the real `DailyBook` / `AlgoOrder` ORM tables plus a raw `Table` for
`broker_pnl_history` substituting plain `JSON` for the Postgres-only
`JSONB` type on `raw_row` (confirmed working for both read and write —
`JSONB`'s result/bind processing falls through to generic JSON handling
regardless of the column's own declared type, so selecting the real
`BrokerPnlHistory` ORM entity against this schema round-trips `raw_row`
as a dict with no special-casing needed).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import (
    JSON, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo import payoff_clip as pc
from backend.api.models import AlgoOrder, Base, DailyBook, FoEntryBaseline


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture
# ---------------------------------------------------------------------------

def _build_broker_pnl_history_table(meta: MetaData) -> Table:
    return Table(
        "broker_pnl_history", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("broker", String(16), nullable=False, server_default="kite"),
        Column("account", String(16), nullable=False),
        Column("segment", String(16), nullable=False),
        Column("report_type", String(16), nullable=False),
        Column("dedup_key", String(256), nullable=False),
        Column("symbol", String(64)),
        Column("exchange", String(16)),
        Column("instrument_type", String(16)),
        Column("symbol_root", String(64)),
        Column("expiry", Date),
        Column("trade_date", Date),
        Column("trade_id", String(64)),
        Column("order_id", String(64)),
        Column("pull_range_start", Date),
        Column("pull_range_end", Date),
        Column("buy_qty", Numeric),
        Column("sell_qty", Numeric),
        Column("buy_value", Numeric),
        Column("sell_value", Numeric),
        Column("realized_pnl", Numeric),
        Column("raw_row", JSON, nullable=False, default=dict),
        Column("synced_at", DateTime(timezone=True)),
        Column("updated_at", DateTime(timezone=True)),
        UniqueConstraint("account", "report_type", "dedup_key"),
    )


@pytest_asyncio.fixture
async def clip_session_factory():
    meta = MetaData()
    _build_broker_pnl_history_table(meta)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[DailyBook.__table__, AlgoOrder.__table__, FoEntryBaseline.__table__],
        )
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


def _dbook(account, d, symbol, qty, avg_cost, *, exchange="MCX", ltp=0.0, lot_size=100):
    lots = int(qty / lot_size) if lot_size else qty
    return DailyBook(
        date=d, account=account, segment="commodity", kind="positions",
        symbol=symbol, exchange=exchange, qty=qty, lots=lots or 1,
        lot_size=lot_size, avg_cost=avg_cost, ltp=ltp,
        captured_at=datetime(d.year, d.month, d.day, 10, tzinfo=timezone.utc),
    )


def _entry_baseline(
    algo_order_id, account, symbol, *, exchange="MCX", side="BUY", quantity=1,
    fill_price=1.0, underlying_exchange="MCX", underlying_symbol="XFUT",
    underlying_price=100.0, filled_at=None, session_date=None, source="test",
):
    fa = filled_at or datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    return FoEntryBaseline(
        algo_order_id=algo_order_id, account=account, symbol=symbol, exchange=exchange,
        side=side, quantity=quantity, fill_price=fill_price,
        underlying_exchange=underlying_exchange, underlying_symbol=underlying_symbol,
        underlying_price=underlying_price, filled_at=fa,
        session_date=session_date or fa.date(), source=source,
    )


async def _seed(session_factory, rows):
    async with session_factory() as session:
        for r in rows:
            session.add(r)
        await session.commit()


def _patch_async_session(session_factory):
    return patch("backend.api.database.async_session", new=session_factory)


def _patch_today(fixed_date: date):
    fake_now = MagicMock()
    fake_now.date.return_value = fixed_date
    return patch(
        "backend.shared.helpers.date_time_utils.timestamp_indian",
        new=lambda: fake_now,
    )


# ---------------------------------------------------------------------------
# reconstruct_position_timeline — closed position appears then disappears
# ---------------------------------------------------------------------------

class TestClosedPositionAppearsThenDisappears:
    @pytest.mark.asyncio
    async def test_leg_present_while_open_absent_once_flat(self, clip_session_factory):
        account = "ZG0790"
        sym = "GOLD26SEP153000PE"
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 9, 18), sym, -100, 2150.0, ltp=974.5),
            _dbook(account, date(2026, 9, 19), sym, -100, 2150.0, ltp=1090.0),
            _dbook(account, date(2026, 9, 22), sym, 0, 2150.0, ltp=0.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 9, 25)):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 9, 18), date(2026, 9, 24),
            )

        assert len(frames) == 2, [f.as_of for f in frames]
        assert frames[0].as_of == date(2026, 9, 18)
        assert frames[1].as_of == date(2026, 9, 22)

        open_leg = next(l for l in frames[0].legs if l["symbol"] == sym)
        assert open_leg["qty"] == -100

        closed_curve = pc.render_frame_curve(frames[1].legs)
        assert closed_curve is None, "a fully-flat frame must render no curve at all"

        open_curve = pc.render_frame_curve(frames[0].legs)
        assert open_curve is not None
        assert open_curve["active_legs"] == 1


# ---------------------------------------------------------------------------
# render_frame_curve — futures leg is linear
# ---------------------------------------------------------------------------

class TestFuturesLegLinear:
    def test_pure_futures_curve_matches_qty_times_spot_minus_entry(self):
        legs = [{
            "symbol": "GOLDM26DECFUT", "qty": -40, "avg_cost": 125001.0,
            "exchange": "MCX", "ltp": 125000.0,
        }]
        result = pc.render_frame_curve(legs)
        assert result is not None
        assert result["spot_is_real"] is True
        assert result["spot"] == pytest.approx(125000.0)

        for point in result["curve"]:
            expected = -40 * (point["spot"] - 125001.0)
            assert point["expiry_value"] == pytest.approx(expected, abs=0.5)

    def test_futures_curve_is_a_straight_line(self):
        legs = [{"symbol": "CRUDEOIL26DECFUT", "qty": 2, "avg_cost": 6500.0,
                  "exchange": "MCX", "ltp": 6600.0}]
        result = pc.render_frame_curve(legs)
        ys = [p["expiry_value"] for p in result["curve"]]
        # second differences of a straight line are ~0
        diffs = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
        second_diffs = [diffs[i + 1] - diffs[i] for i in range(len(diffs) - 1)]
        assert all(abs(d) < 1e-6 for d in second_diffs)


# ---------------------------------------------------------------------------
# render_frame_curve — mixed options + futures book
# ---------------------------------------------------------------------------

class TestMixedBookRendersOneCombinedCurve:
    def test_combined_curve_equals_manual_sum(self):
        legs = [
            {"symbol": "GOLDM26DECFUT", "qty": -40, "avg_cost": 125001.0,
             "exchange": "MCX", "ltp": 125000.0},
            {"symbol": "GOLD26NOV123000CE", "qty": -100, "avg_cost": 2805.5,
             "exchange": "MCX", "ltp": 713.0},
        ]
        result = pc.render_frame_curve(legs)
        assert result is not None
        assert result["active_legs"] == 2
        assert result["spot_is_real"] is True

        from backend.api.algo.derivatives import multileg_payoff_curve
        manual = multileg_payoff_curve(
            [
                {"kind": "fut", "qty": -40, "entry_price": 125001.0},
                {"kind": "opt", "qty": -100, "entry_price": 2805.5,
                 "strike": 123000.0, "opt_type": "CE", "is_mcx": True},
            ],
            S=125000.0, span_pct=pc.SPOT_SPAN_PCT, points=pc.CURVE_POINTS, eval_T=None,
        )
        assert [p["expiry_value"] for p in result["curve"]] == pytest.approx(
            [p["expiry_value"] for p in manual],
        )

    def test_flat_legs_are_excluded_from_the_combined_curve(self):
        legs = [
            {"symbol": "GOLDM26DECFUT", "qty": 0, "avg_cost": 125001.0,
             "exchange": "MCX", "ltp": 125000.0},
            {"symbol": "GOLD26NOV123000CE", "qty": -100, "avg_cost": 2805.5,
             "exchange": "MCX", "ltp": 713.0},
        ]
        result = pc.render_frame_curve(legs)
        assert result["active_legs"] == 1


# ---------------------------------------------------------------------------
# No fabricated vol — eval_T always None, today_value never read
# ---------------------------------------------------------------------------

class TestNoFabricatedVolatility:
    def test_curve_legs_never_carry_sigma_or_t_years(self):
        legs = [{"symbol": "GOLD26NOV123000CE", "qty": -100, "avg_cost": 2805.5,
                 "exchange": "MCX", "ltp": 713.0}]
        with patch("backend.api.algo.derivatives.multileg_payoff_curve") as mocked:
            mocked.return_value = [{"spot": 1.0, "today_value": 0.0, "expiry_value": 0.0}]
            pc.render_frame_curve(legs)
            call_kwargs = mocked.call_args.kwargs
            assert call_kwargs.get("eval_T") is None
            curve_legs_arg = mocked.call_args.args[0]
            for leg in curve_legs_arg:
                assert "sigma" not in leg
                assert "T_years" not in leg

    def test_today_value_field_is_never_consulted(self):
        legs = [{"symbol": "GOLD26NOV123000CE", "qty": -100, "avg_cost": 2805.5,
                 "exchange": "MCX", "ltp": 713.0}]
        result = pc.render_frame_curve(legs)
        assert result is not None
        for point in result["curve"]:
            assert set(point.keys()) == {"spot", "expiry_value"}


# ---------------------------------------------------------------------------
# Settlement vs trade labelling (devolvement / expiry)
# ---------------------------------------------------------------------------

class TestSettlementLabelling:
    @pytest.mark.asyncio
    async def test_change_with_no_tradebook_row_is_labelled_settlement(self, clip_session_factory):
        account = "ZG0790"
        await _seed(clip_session_factory, [
            # Seed row — strictly before start_date, establishes the
            # pre-existing open leg so 11-26 itself carries forward
            # unchanged (no frame) and only the real 11-27 devolvement
            # produces a change.
            _dbook(account, date(2026, 11, 25), "GOLDM26NOV122000CE", -30, 1655.17, ltp=1200.0, lot_size=10),
            _dbook(account, date(2026, 11, 26), "GOLDM26NOV122000CE", -30, 1655.17, ltp=1211.0, lot_size=10),
            _dbook(account, date(2026, 11, 27), "GOLDM26NOV122000CE", 0, 1655.17, ltp=2386.5, lot_size=10),
            _dbook(account, date(2026, 11, 27), "GOLDM26DECFUT", -40, 125001.0, ltp=125000.0, lot_size=10),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 28)):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLDM", date(2026, 11, 26), date(2026, 11, 27),
            )
        settlement_frames = [f for f in frames if f.event_type == "settlement"]
        assert len(settlement_frames) == 1
        assert settlement_frames[0].as_of == date(2026, 11, 27)
        fut_leg = next(l for l in settlement_frames[0].legs if l["symbol"] == "GOLDM26DECFUT")
        assert fut_leg["qty"] == -40

    @pytest.mark.asyncio
    async def test_change_with_a_tradebook_row_is_labelled_trade(self, clip_session_factory):
        from backend.api.models import BrokerPnlHistory
        from backend.shared.helpers import utils as utils_mod

        account = "ZG0790"
        sym = "GOLD26SEP153000PE"
        await _seed(clip_session_factory, [
            # Seed row before start_date, same convention as above.
            _dbook(account, date(2026, 9, 17), sym, 0, 2150.0, ltp=0.0),
            _dbook(account, date(2026, 9, 18), sym, -100, 2150.0, ltp=974.5),
            # BrokerPnlHistory.account is ALWAYS the masked form in real
            # data (confirmed against prod — see the module docstring in
            # models.py) — "ZG####" is `mask_account("ZG0790")`'s output
            # whether registered or not; it is registered below so the
            # Bug-3 fix's `is_account_registered()` gate doesn't skip
            # this account's tradebook attribution (that gate has its
            # own dedicated unregistered-account test elsewhere).
            BrokerPnlHistory(
                broker="kite", account="ZG####", segment="commodities",
                report_type="tradebook", dedup_key="t1", symbol=sym,
                exchange="MCX", trade_date=date(2026, 9, 18),
                trade_id="t1", order_id="o1",
                sell_qty=100, sell_value=97450.0,
                raw_row={"price": "974.5", "order_execution_time": "2026-09-18T09:13:14"},
            ),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 9, 20)), \
             patch.object(utils_mod, "_REGISTRY", {account: "ZG####"}):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 9, 18), date(2026, 9, 18),
            )
        assert len(frames) == 1
        assert frames[0].event_type == "trade"


# ---------------------------------------------------------------------------
# Frame-count cap — 422 territory, never an OOM
# ---------------------------------------------------------------------------

class TestFrameCapEnforced:
    @pytest.mark.asyncio
    async def test_too_many_change_days_raises_frame_cap_exceeded(self, clip_session_factory):
        from datetime import timedelta

        account = "ZG0790"
        sym = "GOLD26SEP153000PE"
        rows = []
        start = date(2026, 9, 1)
        end = start + timedelta(days=pc.MAX_FRAMES + 4)
        for i in range(pc.MAX_FRAMES + 5):
            d = start + timedelta(days=i)
            qty = -100 if i % 2 == 0 else -200  # alternate so every day really changes
            rows.append(_dbook(account, d, sym, qty, 2150.0, ltp=1000.0))
        await _seed(clip_session_factory, rows)

        with _patch_async_session(clip_session_factory), _patch_today(end + timedelta(days=1)):
            with pytest.raises(pc.FrameCapExceeded) as exc_info:
                await pc.reconstruct_position_timeline([account], "GOLD", start, end)
        assert exc_info.value.count > pc.MAX_FRAMES


# ---------------------------------------------------------------------------
# Today's unsynced AlgoOrder fills extend the timeline
# ---------------------------------------------------------------------------

class TestTodayBucket:
    @pytest.mark.asyncio
    async def test_live_filled_algo_order_today_produces_a_today_frame(self, clip_session_factory):
        account = "ZG0790"
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
        ])
        async with clip_session_factory() as session:
            session.add(AlgoOrder(
                account=account, symbol=sym, exchange="MCX",
                transaction_type="BUY", quantity=100, filled_quantity=100,
                fill_price=1200.0, status="FILLED", mode="live", engine="manual",
                created_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
                filled_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
            ))
            await session.commit()

        with _patch_async_session(clip_session_factory), _patch_today(today):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 11, 26), today,
            )

        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg = next(l for l in today_frames[0].legs if l["symbol"] == sym)
        assert leg["qty"] == 100

    @pytest.mark.asyncio
    async def test_algo_order_already_synced_to_tradebook_is_not_double_counted(self, clip_session_factory):
        from backend.api.models import BrokerPnlHistory
        from backend.shared.helpers import utils as utils_mod

        account = "ZG0790"
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            BrokerPnlHistory(
                broker="kite", account="ZG####", segment="commodities",
                report_type="tradebook", dedup_key="t-today", symbol=sym,
                exchange="MCX", trade_date=today, trade_id="t-today", order_id="O-SAME",
                buy_qty=100, buy_value=120000.0,
                raw_row={"price": "1200.0", "order_execution_time": f"{today.isoformat()}T09:00:00"},
            ),
        ])
        async with clip_session_factory() as session:
            session.add(AlgoOrder(
                account=account, symbol=sym, exchange="MCX",
                transaction_type="BUY", quantity=100, filled_quantity=100,
                fill_price=1200.0, status="FILLED", mode="live", engine="manual",
                broker_order_id="O-SAME",
                created_at=datetime(today.year, today.month, today.day, 9, tzinfo=timezone.utc),
                filled_at=datetime(today.year, today.month, today.day, 9, tzinfo=timezone.utc),
            ))
            await session.commit()

        # Registered so this account's tradebook row is safe to
        # attribute -- this test is specifically about the
        # same-order-id dedup between a synced tradebook row and the
        # matching AlgoOrder fill, which only engages at all once the
        # tradebook side is actually queried (see Bug 3's
        # `is_account_registered()` gate, tested on its own elsewhere).
        with _patch_async_session(clip_session_factory), _patch_today(today), \
             patch.object(utils_mod, "_REGISTRY", {account: "ZG####"}):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 11, 26), today,
            )
        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg = next(l for l in today_frames[0].legs if l["symbol"] == sym)
        # If double-counted this would be 200, not 100.
        assert leg["qty"] == 100


# ---------------------------------------------------------------------------
# _enrich_frames_with_order_overlay — end-to-end, both the "today" frame
# AND an ordinary historical frame get the real-fill overlay when a
# matching fo_entry_baselines row exists (2026-12-03 addition)
# ---------------------------------------------------------------------------

class TestEntryBaselineOrderOverlayEndToEnd:
    @pytest.mark.asyncio
    async def test_today_frame_gets_order_overlay_and_real_entry_spot(self, clip_session_factory):
        account = "ZG0790"
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
        ])
        async with clip_session_factory() as session:
            algo_order = AlgoOrder(
                account=account, symbol=sym, exchange="MCX",
                transaction_type="BUY", quantity=100, filled_quantity=100,
                fill_price=1200.0, status="FILLED", mode="live", engine="manual",
                created_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
                filled_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
            )
            session.add(algo_order)
            await session.flush()
            session.add(_entry_baseline(
                algo_order.id, account, sym, side="BUY", quantity=100, fill_price=1200.0,
                underlying_price=1495.0,
                filled_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
                session_date=today,
            ))
            await session.commit()

        with _patch_async_session(clip_session_factory), _patch_today(today):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 11, 26), today,
            )

        today_frame = next(f for f in frames if f.event_type == "today")
        assert len(today_frame.order_overlay) == 1
        assert today_frame.order_overlay[0]["side"] == "BUY"
        assert today_frame.order_overlay[0]["fill_price"] == 1200.0
        assert today_frame.entry_spot == 1495.0

    @pytest.mark.asyncio
    async def test_historical_transition_frame_also_gets_order_overlay(self, clip_session_factory):
        """Broadened scope (2026-12-03): NOT just the 'today' frame --
        any ordinary historical day's transition frame benefits once a
        matching fo_entry_baselines row exists for that exact day."""
        account = "ZG0790"
        sym = "GOLD26NOV123000PE"
        change_day = date(2026, 11, 20)
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 11, 19), sym, 0, 0.0, ltp=0.0),
            _dbook(account, change_day, sym, -100, 963.0, ltp=1000.0),
        ])
        async with clip_session_factory() as session:
            algo_order = AlgoOrder(
                account=account, symbol=sym, exchange="MCX",
                transaction_type="SELL", quantity=100, filled_quantity=100,
                fill_price=963.0, status="FILLED", mode="live", engine="manual",
                created_at=datetime(change_day.year, change_day.month, change_day.day, 10, tzinfo=timezone.utc),
                filled_at=datetime(change_day.year, change_day.month, change_day.day, 10, tzinfo=timezone.utc),
            )
            session.add(algo_order)
            await session.flush()
            session.add(_entry_baseline(
                algo_order.id, account, sym, side="SELL", quantity=100, fill_price=963.0,
                underlying_price=974.5,
                filled_at=datetime(change_day.year, change_day.month, change_day.day, 10, tzinfo=timezone.utc),
                session_date=change_day,
            ))
            await session.commit()

        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 28)):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 11, 19), date(2026, 11, 28),
            )

        hist_frame = next(f for f in frames if f.as_of == change_day)
        assert len(hist_frame.order_overlay) == 1
        assert hist_frame.order_overlay[0]["side"] == "SELL"
        assert hist_frame.entry_spot == 974.5

    @pytest.mark.asyncio
    async def test_frame_with_no_matching_row_falls_back_unchanged(self, clip_session_factory):
        """A day with a real position change but NO captured
        fo_entry_baselines row (e.g. pre-dating this feature) keeps
        today's existing position-shaped display -- `order_overlay`
        stays empty and `entry_spot` stays `None`."""
        account = "ZG0790"
        sym = "GOLD26NOV123000PE"
        change_day = date(2026, 11, 20)
        await _seed(clip_session_factory, [
            _dbook(account, date(2026, 11, 19), sym, 0, 0.0, ltp=0.0),
            _dbook(account, change_day, sym, -100, 963.0, ltp=1000.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 28)):
            frames = await pc.reconstruct_position_timeline(
                [account], "GOLD", date(2026, 11, 19), date(2026, 11, 28),
            )
        hist_frame = next(f for f in frames if f.as_of == change_day)
        assert hist_frame.order_overlay == []
        assert hist_frame.entry_spot is None


# ---------------------------------------------------------------------------
# Multi-account combining — reconstruct_position_timeline(accounts: list[str])
# ---------------------------------------------------------------------------

class TestMultiAccountCombining:
    @pytest.mark.asyncio
    async def test_two_accounts_each_holding_a_leg_combine_into_one_curve(self, clip_session_factory):
        """Two different accounts each hold a leg of the SAME underlying
        on the SAME day -- both legs must appear in the one combined
        frame, summed correctly in the payoff math, never one
        overwriting the other (the whole point of keying `running` by
        `(account, symbol)` instead of bare `symbol`)."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        d = date(2026, 11, 26)
        await _seed(clip_session_factory, [
            _dbook(acct_a, d, "GOLD26DECFUT", -40, 125001.0, ltp=125000.0, lot_size=10),
            _dbook(acct_b, d, "GOLD26NOV123000CE", -100, 2805.5, ltp=713.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 27)):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", d, d,
            )
        assert len(frames) == 1
        legs = frames[0].legs
        assert len(legs) == 2
        leg_a = next(l for l in legs if l["account"] == acct_a)
        leg_b = next(l for l in legs if l["account"] == acct_b)
        assert leg_a["symbol"] == "GOLD26DECFUT" and leg_a["qty"] == -40
        assert leg_b["symbol"] == "GOLD26NOV123000CE" and leg_b["qty"] == -100

        combined = pc.render_frame_curve(legs)
        assert combined is not None
        assert combined["active_legs"] == 2

        from backend.api.algo.derivatives import multileg_payoff_curve
        manual = multileg_payoff_curve(
            [
                {"kind": "fut", "qty": -40, "entry_price": 125001.0},
                {"kind": "opt", "qty": -100, "entry_price": 2805.5,
                 "strike": 123000.0, "opt_type": "CE", "is_mcx": True},
            ],
            S=125000.0, span_pct=pc.SPOT_SPAN_PCT, points=pc.CURVE_POINTS, eval_T=None,
        )
        assert [p["expiry_value"] for p in combined["curve"]] == pytest.approx(
            [p["expiry_value"] for p in manual],
        )

    @pytest.mark.asyncio
    async def test_a_day_only_one_account_changes_still_emits_both_accounts_state(self, clip_session_factory):
        """On a date where only account A's leg actually changes,
        account B's unchanged (carried-forward) leg must still appear in
        the emitted frame -- a frame always reflects the CURRENT combined
        state of every account, not just whichever one moved that day."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        sym_a = "GOLD26NOV123000CE"
        sym_b = "GOLD26NOV124000PE"
        await _seed(clip_session_factory, [
            # Seed day (before start_date) -- both accounts already open.
            _dbook(acct_a, date(2026, 11, 24), sym_a, -100, 2805.5, ltp=700.0),
            _dbook(acct_b, date(2026, 11, 24), sym_b, 50, 610.0, ltp=600.0),
            # start_date=25th: A's qty changes, B's row is an unchanged
            # carry-forward (same qty/avg_cost as the seed day).
            _dbook(acct_a, date(2026, 11, 25), sym_a, -150, 2805.5, ltp=720.0),
            _dbook(acct_b, date(2026, 11, 25), sym_b, 50, 610.0, ltp=605.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 26)):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 11, 25), date(2026, 11, 25),
            )
        # A nonzero seed state (both legs already open the day before
        # start_date) always produces its own 'seed' frame -- see
        # `_build_history_frames()`'s docstring; this is unchanged,
        # pre-existing single-account behaviour, not new. The frame
        # that matters for THIS test is the one for the requested
        # start_date itself (2026-11-25), i.e. the LAST frame.
        assert len(frames) == 2
        assert frames[0].event_type == "seed"
        legs = frames[-1].legs
        leg_a = next(l for l in legs if l["account"] == acct_a)
        leg_b = next(l for l in legs if l["account"] == acct_b)
        assert leg_a["qty"] == -150  # the account that actually changed
        assert leg_b["qty"] == 50    # unchanged, but still present

    @pytest.mark.asyncio
    async def test_divergent_per_account_seed_dates_both_seed_correctly(self, clip_session_factory):
        """Account A's last daily_book row before start_date is much
        earlier than account B's -- each account must still seed from
        its OWN latest pre-start_date row, not be silently dropped
        because its own seed date isn't the single most-recent one."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        sym_a = "GOLD26NOV123000CE"
        sym_b = "GOLD26DEC124000CE"
        await _seed(clip_session_factory, [
            # A's last known row is well before start_date; nothing
            # later exists for A at all (a genuine divergent history).
            _dbook(acct_a, date(2026, 11, 10), sym_a, -100, 2805.5, ltp=700.0),
            # B's last known row is right before start_date.
            _dbook(acct_b, date(2026, 11, 24), sym_b, 60, 905.0, ltp=850.0),
            # start_date itself: only B has a change.
            _dbook(acct_b, date(2026, 11, 25), sym_b, 80, 905.0, ltp=860.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 26)):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 11, 25), date(2026, 11, 25),
            )
        # The seed frame itself (dated at the LATEST of the two
        # per-account seed dates, 2026-11-24) must already carry BOTH
        # accounts' legs -- A seeded from 11-10, B seeded from 11-24.
        assert len(frames) == 2
        seed_frame = frames[0]
        assert seed_frame.event_type == "seed"
        assert seed_frame.as_of == date(2026, 11, 24)
        seed_leg_a = next(l for l in seed_frame.legs if l["account"] == acct_a)
        assert seed_leg_a["qty"] == -100

        # A's leg must have survived the seed step (still -100), summed
        # alongside B's changed leg (80) in the frame for the requested
        # start_date itself.
        legs = frames[-1].legs
        leg_a = next(l for l in legs if l["account"] == acct_a)
        leg_b = next(l for l in legs if l["account"] == acct_b)
        assert leg_a["qty"] == -100
        assert leg_b["qty"] == 80

    @pytest.mark.asyncio
    async def test_masked_account_collision_skips_tradebook_not_algo_order(self, clip_session_factory):
        """Two raw accounts that mask to the SAME string (the
        unregistered-fallback collision case) must never have their
        tradebook rows double-counted or misattributed. A real,
        AMBIGUOUS tradebook row under the colliding mask must be
        skipped entirely for BOTH accounts (never applied to either,
        never double-applied to one) -- only each account's own
        AlgoOrder fills (which are keyed on the real raw account, never
        the mask) still apply correctly. A WARNING naming the colliding
        mask must be logged."""
        from backend.api.models import AlgoOrder, BrokerPnlHistory
        from backend.shared.helpers.utils import mask_account

        acct_a, acct_b = "ZZ0001", "ZZ0002"  # both mask to the same fallback pattern
        collided_mask = mask_account(acct_a)
        assert collided_mask == mask_account(acct_b), (
            "test fixture assumption: these two codes must collide under "
            "the unregistered-fallback mask_account() pattern"
        )
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(acct_a, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            _dbook(acct_b, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            # An AMBIGUOUS tradebook row under the colliding mask --
            # without the collision guard, this row would be pulled by
            # BOTH accounts' tradebook query (since the query only
            # filters on the masked string), double-counting account A
            # (its own AlgoOrder fill PLUS this phantom tradebook fill)
            # and fabricating a position for account B out of thin air.
            BrokerPnlHistory(
                broker="kite", account=collided_mask, segment="commodities",
                report_type="tradebook", dedup_key="t-collision", symbol=sym,
                exchange="MCX", trade_date=today, trade_id="t-collision", order_id="O-PHANTOM",
                buy_qty=100, buy_value=120000.0,
                raw_row={"price": "1200.0", "order_execution_time": f"{today.isoformat()}T08:00:00"},
            ),
        ])
        async with clip_session_factory() as session:
            session.add(AlgoOrder(
                account=acct_a, symbol=sym, exchange="MCX",
                transaction_type="BUY", quantity=100, filled_quantity=100,
                fill_price=1200.0, status="FILLED", mode="live", engine="manual",
                broker_order_id="O-REAL",
                created_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
                filled_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
            ))
            await session.commit()

        with _patch_async_session(clip_session_factory), _patch_today(today), \
             patch.object(pc.logger, "warning") as warn_mock:
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 11, 26), today,
            )

        warn_texts = [str(c.args[0]) for c in warn_mock.call_args_list]
        assert any(collided_mask in t for t in warn_texts), warn_texts

        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg_a = next(l for l in today_frames[0].legs if l["account"] == acct_a)
        # Account A's own AlgoOrder fill still applies normally -- NOT
        # doubled by the phantom tradebook row under the colliding mask.
        assert leg_a["qty"] == 100
        # Account B has no AlgoOrder of its own and the tradebook row is
        # skipped for the colliding mask -- it must NEVER pick up the
        # phantom +100 from account A's tradebook row.
        leg_b = next((l for l in today_frames[0].legs if l["account"] == acct_b), None)
        assert leg_b is None or leg_b["qty"] == 0

    @pytest.mark.asyncio
    async def test_expired_leg_zeroes_without_retroactively_mutating_an_earlier_emitted_frame(
        self, clip_session_factory,
    ):
        """A leg whose contract genuinely expires with no trailing
        qty=0 row (the real prod defect `_expire_past_dated_legs()`
        guards against) must still zero out correctly in a LATER frame,
        AND the earlier frame (built before the expiry) must keep
        showing the real open quantity it had at the time -- never
        retroactively rewritten by a later in-place mutation of a
        shared dict object."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        sym_a = "GOLD26SEP153000PE"   # expires well before the later frame
        sym_b = "GOLD26NOV124000CE"
        await _seed(clip_session_factory, [
            _dbook(acct_a, date(2026, 9, 18), sym_a, -100, 2150.0, ltp=974.5),
            _dbook(acct_b, date(2026, 9, 18), sym_b, 50, 610.0, ltp=600.0),
            # A's row never appears again (genuine expiry w/ no trailing
            # qty=0 row); B changes on 11-20, well after A's own expiry.
            _dbook(acct_b, date(2026, 11, 20), sym_b, 70, 610.0, ltp=650.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 21)):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 9, 18), date(2026, 11, 20),
            )
        # start_date coincides with the very first daily_book row for
        # both accounts, so there is no row strictly BEFORE start_date
        # and no 'seed' frame is produced -- the opening state is
        # instead captured by the first main-loop frame itself. That's
        # the "earlier frame" this test cares about.
        assert len(frames) >= 2
        earlier_frame = frames[0]
        later_frame = frames[-1]
        assert later_frame is not earlier_frame

        seed_leg_a = next(l for l in earlier_frame.legs if l["account"] == acct_a)
        assert seed_leg_a["qty"] == -100, (
            "the earlier frame's own leg value must never be retroactively "
            "zeroed by a later _expire_past_dated_legs() call mutating a "
            "shared dict object"
        )
        # In the later frame, A's expired leg really is zero (dropped
        # from the combined curve) while B's change is reflected. The
        # key always stays in `running` (zeroed, never deleted), so it
        # must be present -- a soft "if present" guard here would hide
        # a real regression.
        later_leg_b = next(l for l in later_frame.legs if l["account"] == acct_b)
        assert later_leg_b["qty"] == 70
        later_leg_a = next((l for l in later_frame.legs if l["account"] == acct_a), None)
        assert later_leg_a is not None and later_leg_a["qty"] == 0


# ---------------------------------------------------------------------------
# P1 bug fixes (2026-12-01 code-review audit of the multi-account feature)
# ---------------------------------------------------------------------------
#
# Bug 1 — spot anchor was last-write-wins across accounts' FUT legs,
# iteration-order-dependent. Fix: `_select_anchor_future_symbol()`
# routes through the shared `resolve_mcx_option_underlying_future()`.
#
# Bug 2 — `_apply_events_to_state()` raised `TypeError` sorting a mixed
# naive/aware datetime list, the normal case for a multi-account
# request where one account has a synced tradebook row today and
# another has an unsynced live `AlgoOrder` fill. Fix: `_coerce_aware_ist()`.
#
# Bug 3 — `_today_tradebook_events(masked_account)` could leak an
# UNREQUESTED account's tradebook rows into a requested account's
# curve whenever the two happened to collide under `mask_account()`'s
# unregistered-fallback scalar mask. Fix: `_apply_today_fills()` now
# skips tradebook attribution for any UNREGISTERED account, a
# per-account check independent of what else was requested.

from types import SimpleNamespace as _NS


def _fake_fut(sym: str, underlying: str, expiry_iso: str) -> _NS:
    return _NS(s=sym, u=underlying, e="MCX", t="FUT", x=expiry_iso)


def _fake_opt(sym: str, underlying: str, expiry_iso: str, opt_type: str = "PE") -> _NS:
    return _NS(s=sym, u=underlying, e="MCX", t=opt_type, x=expiry_iso)


class TestSpotAnchorDeterministicAcrossAccounts:
    """Bug 1 — two accounts holding different-month FUT legs for the
    same root must resolve to ONE deterministic anchor, via the shared
    resolver, never by whichever leg happened to iterate last."""

    def _items(self):
        return [
            _fake_fut("GOLD26DECFUT", "GOLD", "2026-12-04"),
            _fake_fut("GOLD27FEBFUT", "GOLD", "2027-02-05"),
            # Real case from derivatives.resolve_mcx_option_underlying_future's
            # own docstring / the live-sweep-confirmed cross-resolver test:
            # a Nov-expiry GOLD option devolves into the DEC future, not
            # the nearer-in-symbol-text Feb one.
            _fake_opt("GOLD26NOV130000PE", "GOLD", "2026-11-27"),
        ]

    def test_resolves_to_the_option_devolvement_future_regardless_of_leg_order(self):
        legs_forward = [
            {"account": "ACCT_A", "symbol": "GOLD26DECFUT", "qty": -40,
             "avg_cost": 125001.0, "exchange": "MCX", "ltp": 125000.0},
            {"account": "ACCT_B", "symbol": "GOLD27FEBFUT", "qty": -20,
             "avg_cost": 130500.0, "exchange": "MCX", "ltp": 130000.0},
            {"account": "ACCT_A", "symbol": "GOLD26NOV130000PE", "qty": -100,
             "avg_cost": 2800.0, "exchange": "MCX", "ltp": 700.0},
        ]
        legs_reversed = list(reversed(legs_forward))

        with patch("backend.api.cache.peek_stale", return_value=_NS(items=self._items())):
            result_forward = pc.render_frame_curve(legs_forward)
            result_reversed = pc.render_frame_curve(legs_reversed)

        assert result_forward is not None and result_reversed is not None
        # The Dec future is the real devolvement target of the Nov
        # option -- its own ltp (125000), never the Feb future's
        # (130000), and the SAME answer regardless of leg order.
        assert result_forward["spot"] == pytest.approx(125000.0)
        assert result_reversed["spot"] == pytest.approx(125000.0)
        assert result_forward["spot_is_real"] is True
        assert result_reversed["spot_is_real"] is True

    def test_resolver_actually_decides_not_just_front_month_coincidence(self):
        """Discriminating case: a Dec-expiry option whose REAL
        devolvement target is the FEB future, not the nearer Dec one
        (`GOLD26DECFUT`'s own expiry, 2026-12-04, is strictly BEFORE
        the option's real expiry, 2026-12-31 -- it does not qualify).
        A naive "earliest-held-future" / front-month fallback would
        wrongly pick Dec here; only the real resolver call gets this
        right. Proves the resolver path is actually exercised, not
        merely coincidentally agreeing with the front-month fallback
        (as the Nov-option case above does)."""
        items = [
            _fake_fut("GOLD26DECFUT", "GOLD", "2026-12-04"),
            _fake_fut("GOLD27FEBFUT", "GOLD", "2027-02-05"),
            _fake_opt("GOLD26DEC130000PE", "GOLD", "2026-12-31"),
        ]
        legs_forward = [
            {"account": "ACCT_A", "symbol": "GOLD26DECFUT", "qty": -40,
             "avg_cost": 125001.0, "exchange": "MCX", "ltp": 125000.0},
            {"account": "ACCT_B", "symbol": "GOLD27FEBFUT", "qty": -20,
             "avg_cost": 130500.0, "exchange": "MCX", "ltp": 130000.0},
            {"account": "ACCT_A", "symbol": "GOLD26DEC130000PE", "qty": -100,
             "avg_cost": 2800.0, "exchange": "MCX", "ltp": 700.0},
        ]
        legs_reversed = list(reversed(legs_forward))

        with patch("backend.api.cache.peek_stale", return_value=_NS(items=items)):
            result_forward = pc.render_frame_curve(legs_forward)
            result_reversed = pc.render_frame_curve(legs_reversed)

        assert result_forward["spot"] == pytest.approx(130000.0)
        assert result_reversed["spot"] == pytest.approx(130000.0)

    def test_resolver_fallback_to_farthest_future_is_never_accepted_as_confirmed(self):
        """When NOTHING genuinely qualifies, `resolve_mcx_option_underlying_future()`
        falls back to the farthest listed future as a best-effort
        quoting convenience -- that fallback must never be accepted
        here as a confirmed devolvement answer. With an option expiry
        LATER than every held future, the resolver's own fallback
        (Feb) is rejected, and resolution falls through to the
        deterministic front-month tie-break among the actually-held
        futures (Dec)."""
        items = [
            _fake_fut("GOLD26DECFUT", "GOLD", "2026-12-04"),
            _fake_fut("GOLD27FEBFUT", "GOLD", "2027-02-05"),
            # Expires after BOTH listed futures -- nothing qualifies.
            _fake_opt("GOLD27MAR130000PE", "GOLD", "2027-03-15"),
        ]
        legs = [
            {"account": "ACCT_A", "symbol": "GOLD26DECFUT", "qty": -40,
             "avg_cost": 125001.0, "exchange": "MCX", "ltp": 125000.0},
            {"account": "ACCT_B", "symbol": "GOLD27FEBFUT", "qty": -20,
             "avg_cost": 130500.0, "exchange": "MCX", "ltp": 130000.0},
            {"account": "ACCT_A", "symbol": "GOLD27MAR130000PE", "qty": -100,
             "avg_cost": 2800.0, "exchange": "MCX", "ltp": 700.0},
        ]

        with patch("backend.api.cache.peek_stale", return_value=_NS(items=items)):
            result = pc.render_frame_curve(legs)

        # Front-month (Dec) among the held futures, never the
        # resolver's own rejected farthest-fallback answer (Feb).
        assert result["spot"] == pytest.approx(125000.0)

    def test_pure_futures_no_options_falls_back_to_front_month_deterministically(self):
        """No option leg to drive the resolver, and a cold instruments
        cache -- still never iteration-order-dependent: the earliest
        real expiry wins, matching the "front month" convention used
        elsewhere in this codebase."""
        legs_forward = [
            {"account": "ACCT_A", "symbol": "GOLD27FEBFUT", "qty": -20,
             "avg_cost": 130500.0, "exchange": "MCX", "ltp": 130000.0},
            {"account": "ACCT_B", "symbol": "GOLD26DECFUT", "qty": -40,
             "avg_cost": 125001.0, "exchange": "MCX", "ltp": 125000.0},
        ]
        legs_reversed = list(reversed(legs_forward))

        with patch("backend.api.cache.peek_stale", return_value=None):
            result_forward = pc.render_frame_curve(legs_forward)
            result_reversed = pc.render_frame_curve(legs_reversed)

        assert result_forward["spot"] == pytest.approx(125000.0)
        assert result_reversed["spot"] == pytest.approx(125000.0)


# ---------------------------------------------------------------------------
# Bug 2 — mixed naive/aware datetime sort must neither crash nor silently
# get the chronological order wrong.
# ---------------------------------------------------------------------------

class TestMixedTimezoneEventSort:
    def test_naive_ist_and_aware_utc_events_sort_without_typeerror(self):
        """Direct unit test of `_apply_events_to_state()` -- the exact
        function whose bare `sorted(events, key=lambda e: e[0])` used
        to raise `TypeError` whenever a naive and an aware datetime
        were both present."""
        key = ("ACCT", "SYM")
        events = [
            # t1: naive IST 09:00 on 2026-11-28 -> real UTC 03:30.
            (datetime(2026, 11, 28, 9, 0, 0), "ACCT", "SYM", 100, 10.0),
            # t2: aware UTC 05:00 on 2026-11-28 -> real IST 10:30 --
            # chronologically AFTER t1.
            (datetime(2026, 11, 28, 5, 0, 0, tzinfo=timezone.utc), "ACCT", "SYM", 50, 20.0),
            # t3: naive IST 23:00 on 2026-11-28 -> real UTC 17:30 --
            # chronologically the LATEST of the three, and the one
            # whose price must win the final avg_cost reset.
            (datetime(2026, 11, 28, 23, 0, 0), "ACCT", "SYM", -200, 50.0),
        ]
        # Fed in a non-chronological input order on purpose -- the sort,
        # not the input order, must determine application order.
        shuffled = [events[2], events[0], events[1]]

        result = pc._apply_events_to_state({}, shuffled)

        leg = result[key]
        # t1 (+100@10) then t2 (+50@20, same-dir blend ->
        # (100*10+50*20)/150 = 13.333...) then t3 (-200@50, crosses
        # zero: 150-200=-50 -> avg resets to t3's own price, 50.0).
        assert leg["qty"] == -50
        assert leg["avg_cost"] == pytest.approx(50.0)

    def test_coerce_aware_ist_tags_naive_as_indian_timezone_not_utc(self):
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

        naive = datetime(2026, 11, 28, 9, 13, 14)
        coerced = pc._coerce_aware_ist(naive)
        assert coerced.tzinfo is INDIAN_TIMEZONE

        already_aware = datetime(2026, 11, 28, 9, 13, 14, tzinfo=timezone.utc)
        assert pc._coerce_aware_ist(already_aware) is already_aware

    @pytest.mark.asyncio
    async def test_two_accounts_tradebook_today_plus_algoorder_today_does_not_raise(
        self, clip_session_factory,
    ):
        """End-to-end: account A has an already-synced tradebook row
        dated today (naive timestamp), account B has an unsynced live
        `AlgoOrder` fill dated today (genuinely tz-aware timestamp,
        the real shape Postgres returns for `DateTime(timezone=True)`
        -- SQLite's own round-trip silently drops tzinfo, so
        `_today_algo_order_events()`'s real DB read is wrapped here to
        re-attach it, otherwise this test would be vacuous for the
        crash it's pinning) -- the exact multi-account scenario the
        module docstring flagged as a guaranteed `TypeError` before
        this fix.

        Also PROVES this scenario genuinely mixes naive/aware
        datetimes (rather than merely asserting "no exception", which
        could pass for the wrong reason): with `_coerce_aware_ist`
        identity-patched (undoing the fix), the SAME inputs really do
        raise `TypeError`."""
        from backend.api.models import AlgoOrder, BrokerPnlHistory
        from backend.shared.helpers import utils as utils_mod
        from backend.shared.helpers.utils import mask_account

        acct_a, acct_b = "ZG0790", "ZJ6294"
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(acct_a, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            _dbook(acct_b, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            BrokerPnlHistory(
                broker="kite", account=mask_account(acct_a), segment="commodities",
                report_type="tradebook", dedup_key="t-a-today", symbol=sym,
                exchange="MCX", trade_date=today, trade_id="t-a-today", order_id="O-A",
                buy_qty=100, buy_value=120000.0,
                raw_row={"price": "1200.0", "order_execution_time": f"{today.isoformat()}T09:00:00"},
            ),
        ])
        async with clip_session_factory() as session:
            session.add(AlgoOrder(
                account=acct_b, symbol=sym, exchange="MCX",
                transaction_type="BUY", quantity=50, filled_quantity=50,
                fill_price=1210.0, status="FILLED", mode="live", engine="manual",
                created_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
                filled_at=datetime(today.year, today.month, today.day, 10, tzinfo=timezone.utc),
            ))
            await session.commit()

        # SQLite's `DateTime(timezone=True)` round-trip drops tzinfo
        # (confirmed empirically) -- unlike real Postgres. Wrap the
        # real function so this test's AlgoOrder timestamp comes back
        # genuinely aware, exactly as it would in production.
        _orig_algo_events = pc._today_algo_order_events

        async def _algo_events_force_aware(*args, **kwargs):
            events = await _orig_algo_events(*args, **kwargs)
            return [
                (ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc),
                 symbol, delta, price)
                for ts, symbol, delta, price in events
            ]

        # Register both accounts so account A's tradebook row is safe
        # to attribute (this test is about the mixed-timestamp sort,
        # not Bug 3's unregistered-mask leak, which has its own test
        # class below).
        registry_patch = patch.object(
            utils_mod, "_REGISTRY", {acct_a: mask_account(acct_a), acct_b: "ZJ####"},
        )

        # First: prove the scenario really does mix naive + aware
        # datetimes by reverting ONLY the fix (`_coerce_aware_ist` back
        # to an identity passthrough) and confirming the old crash.
        with _patch_async_session(clip_session_factory), _patch_today(today), \
             registry_patch, \
             patch.object(pc, "_today_algo_order_events", side_effect=_algo_events_force_aware), \
             patch.object(pc, "_coerce_aware_ist", side_effect=lambda dt: dt):
            with pytest.raises(TypeError):
                await pc.reconstruct_position_timeline(
                    [acct_a, acct_b], "GOLD", date(2026, 11, 26), today,
                )

        # Now: the real, fixed code path on the identical inputs.
        with _patch_async_session(clip_session_factory), _patch_today(today), \
             registry_patch, \
             patch.object(pc, "_today_algo_order_events", side_effect=_algo_events_force_aware):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 11, 26), today,
            )

        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg_a = next(l for l in today_frames[0].legs if l["account"] == acct_a)
        leg_b = next(l for l in today_frames[0].legs if l["account"] == acct_b)
        assert leg_a["qty"] == 100
        assert leg_b["qty"] == 50


# ---------------------------------------------------------------------------
# Bug 3 — an UNREQUESTED account's tradebook rows must never leak into a
# requested account's curve just because the two happen to collide under
# mask_account()'s unregistered-fallback scalar mask.
# ---------------------------------------------------------------------------

class TestMaskedAccountCollisionWithUnrequestedAccount:
    @pytest.mark.asyncio
    async def test_unrequested_colliding_accounts_tradebook_row_does_not_leak(
        self, clip_session_factory,
    ):
        """Two real accounts collide under the scalar mask fallback.
        Only ONE of them is ever requested. The OTHER (never
        requested, never authorised for this call) has its own real
        tradebook row dated today, filed under the SAME masked string
        the requested account would also resolve to. That row must
        NEVER be attributed to the requested account -- the original
        bug only guarded a collision between two accounts BOTH present
        in the SAME request; this is the stronger, more realistic leak
        where the colliding partner was never requested at all."""
        from backend.api.models import BrokerPnlHistory
        from backend.shared.helpers.utils import mask_account

        requested_account, other_unrequested_account = "ZZ0001", "ZZ0002"
        collided_mask = mask_account(requested_account)
        assert collided_mask == mask_account(other_unrequested_account), (
            "test fixture assumption: these two codes must collide under "
            "the unregistered-fallback mask_account() pattern"
        )
        sym = "GOLD26NOV123000PE"
        today = date(2026, 11, 28)
        await _seed(clip_session_factory, [
            _dbook(requested_account, date(2026, 11, 26), sym, 0, 963.0, ltp=1500.0),
            # The OTHER, never-requested account's own real tradebook
            # row, dated today, filed under the colliding mask string.
            BrokerPnlHistory(
                broker="kite", account=collided_mask, segment="commodities",
                report_type="tradebook", dedup_key="t-other-unrequested", symbol=sym,
                exchange="MCX", trade_date=today, trade_id="t-other-unrequested",
                order_id="O-OTHER-UNREQUESTED",
                buy_qty=100, buy_value=120000.0,
                raw_row={"price": "1200.0", "order_execution_time": f"{today.isoformat()}T08:00:00"},
            ),
        ])

        with _patch_async_session(clip_session_factory), _patch_today(today), \
             patch.object(pc.logger, "warning") as warn_mock:
            frames = await pc.reconstruct_position_timeline(
                [requested_account], "GOLD", date(2026, 11, 26), today,
            )

        # The requested account is unregistered, so this is logged as
        # unsafe-to-attribute regardless of who it collides with.
        warn_texts = [str(c.args[0]) for c in warn_mock.call_args_list]
        assert any(collided_mask in t for t in warn_texts), warn_texts

        # The requested account has no AlgoOrder fills of its own and
        # (correctly) no tradebook attribution -- nothing should move
        # for it today. The other account's trade must never surface.
        today_frames = [f for f in frames if f.event_type == "today"]
        assert today_frames == [], [f.legs for f in today_frames]


# ---------------------------------------------------------------------------
# _apply_signed_delta — running-average-cost convention
# ---------------------------------------------------------------------------

class TestApplySignedDelta:
    def test_opening_from_flat(self):
        qty, avg = pc._apply_signed_delta(0, 0.0, 100, 50.0)
        assert (qty, avg) == (100, 50.0)

    def test_increase_same_direction_blends_average(self):
        qty, avg = pc._apply_signed_delta(100, 50.0, 100, 70.0)
        assert qty == 200
        assert avg == pytest.approx(60.0)

    def test_pure_reduction_keeps_average(self):
        qty, avg = pc._apply_signed_delta(100, 50.0, -40, 999.0)
        assert qty == 60
        assert avg == pytest.approx(50.0)

    def test_landing_exactly_flat_clears_quantity(self):
        qty, avg = pc._apply_signed_delta(100, 50.0, -100, 70.0)
        assert qty == 0

    def test_crossing_zero_resets_average_to_trade_price(self):
        qty, avg = pc._apply_signed_delta(100, 50.0, -150, 70.0)
        assert qty == -50
        assert avg == pytest.approx(70.0)


# ---------------------------------------------------------------------------
# Account masking — no raw account code anywhere in a rendered frame
# ---------------------------------------------------------------------------

class TestAccountMaskingInFrames:
    def test_rendered_title_text_never_contains_the_raw_account(self):
        import matplotlib.text

        raw_account = "ZG0790"
        masked_account = "ZG####"
        payload = {
            "spot": 125000.0, "spot_is_real": True,
            "curve": [{"spot": 124000.0, "expiry_value": 10.0},
                      {"spot": 126000.0, "expiry_value": -10.0}],
            "as_of": "2026-11-27", "event_type": "settlement",
        }
        fig = pc._build_frame_figure(payload, masked_account=masked_account, underlying="GOLD")
        texts = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
        joined = "\n".join(texts)
        assert raw_account not in joined
        assert masked_account in joined

    def test_generate_clip_video_produces_a_valid_mp4_with_masked_title_only(self, tmp_path):
        payload = {
            "spot": 125000.0, "spot_is_real": True,
            "curve": [{"spot": s, "expiry_value": float(s) - 125000.0}
                      for s in range(124000, 126000, 500)],
            "as_of": "2026-11-27", "event_type": "settlement",
        }
        video_bytes = pc.generate_clip_video([payload], masked_account="ZG####", underlying="GOLD")
        assert isinstance(video_bytes, bytes)
        assert len(video_bytes) > 1000
        # MP4 files start with an ftyp box a few bytes in.
        assert b"ftyp" in video_bytes[:64]
        assert b"ZG0790" not in video_bytes


# ---------------------------------------------------------------------------
# reconstruct_position_timeline — changed_legs (transition-leg diffing)
# ---------------------------------------------------------------------------

class TestChangedLegsTransitionDiff:
    """`TimelineFrame.changed_legs` must carry ONLY the leg(s) that
    actually caused a given frame -- never the full currently-held book
    (`legs`, which stays unaffected and still carries the combined
    state -- see `TestMultiAccountCombining` above, which already pins
    that `legs` is unchanged)."""

    @pytest.mark.asyncio
    async def test_seed_frame_has_no_changed_legs(self, clip_session_factory):
        acct = "ZG0790"
        sym = "GOLD26NOV123000CE"
        await _seed(clip_session_factory, [
            _dbook(acct, date(2026, 11, 20), sym, -100, 2805.5, ltp=700.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 26)):
            frames = await pc.reconstruct_position_timeline(
                [acct], "GOLD", date(2026, 11, 25), date(2026, 11, 25),
            )
        seed_frame = next(f for f in frames if f.event_type == "seed")
        assert seed_frame.changed_legs == []
        # `legs` on the seed frame still carries the full seeded state.
        assert len(seed_frame.legs) == 1

    @pytest.mark.asyncio
    async def test_only_the_account_that_actually_changed_is_in_changed_legs(
        self, clip_session_factory,
    ):
        """Mirrors `TestMultiAccountCombining::test_a_day_only_one_account_changes_...`
        -- same fixture shape, but asserting `changed_legs` instead of
        `legs`. Account B's leg is unchanged on the requested day and
        must NOT appear in `changed_legs`, even though it still appears
        (correctly) in `legs`."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        sym_a, sym_b = "GOLD26NOV123000CE", "GOLD26NOV124000PE"
        await _seed(clip_session_factory, [
            _dbook(acct_a, date(2026, 11, 24), sym_a, -100, 2805.5, ltp=700.0),
            _dbook(acct_b, date(2026, 11, 24), sym_b, 50, 610.0, ltp=600.0),
            _dbook(acct_a, date(2026, 11, 25), sym_a, -150, 2805.5, ltp=720.0),
            _dbook(acct_b, date(2026, 11, 25), sym_b, 50, 610.0, ltp=605.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 26)):
            frames = await pc.reconstruct_position_timeline(
                [acct_a, acct_b], "GOLD", date(2026, 11, 25), date(2026, 11, 25),
            )
        changed_frame = frames[-1]
        assert len(changed_frame.legs) == 2            # full combined state, both accounts
        assert len(changed_frame.changed_legs) == 1    # only the leg that moved
        only_changed = changed_frame.changed_legs[0]
        assert only_changed["account"] == acct_a
        assert only_changed["symbol"] == sym_a
        assert only_changed["qty"] == -150

    @pytest.mark.asyncio
    async def test_both_accounts_opening_on_the_same_day_both_appear_in_changed_legs(
        self, clip_session_factory,
    ):
        """When two accounts genuinely open on the SAME day (both moved
        from flat to a real position), both legitimately count as
        "changed" -- `changed_legs` is a real diff, not hardcoded to
        length 1."""
        acct_a, acct_b = "ZG0790", "ZJ6294"
        d = date(2026, 11, 26)
        await _seed(clip_session_factory, [
            _dbook(acct_a, d, "GOLD26DECFUT", -40, 125001.0, ltp=125000.0, lot_size=10),
            _dbook(acct_b, d, "GOLD26NOV123000CE", -100, 2805.5, ltp=713.0),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 27)):
            frames = await pc.reconstruct_position_timeline([acct_a, acct_b], "GOLD", d, d)
        assert len(frames) == 1
        assert len(frames[0].changed_legs) == 2
        accounts_changed = {l["account"] for l in frames[0].changed_legs}
        assert accounts_changed == {acct_a, acct_b}

    @pytest.mark.asyncio
    async def test_today_frame_changed_legs_is_only_todays_fill_not_carried_legs(
        self, clip_session_factory,
    ):
        """The 'today' frame (extended via live AlgoOrder fills) must
        narrow `changed_legs` to just the symbol that actually filled
        today -- a different, already-held, unchanged symbol for the
        same account must not appear in it."""
        acct = "ZG0790"
        held_sym = "GOLD26NOV123000CE"       # already held, unchanged today
        new_sym = "GOLD26NOV124000PE"        # fills today
        await _seed(clip_session_factory, [
            _dbook(acct, date(2026, 11, 25), held_sym, -100, 2805.5, ltp=700.0),
        ])
        async with clip_session_factory() as session:
            session.add(AlgoOrder(
                account=acct, symbol=new_sym, exchange="MCX",
                transaction_type="BUY", quantity=50, filled_quantity=50,
                fill_price=610.0, status="FILLED", mode="live", engine="manual",
                created_at=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc),
                filled_at=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc),
            ))
            await session.commit()
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 11, 26)):
            frames = await pc.reconstruct_position_timeline(
                [acct], "GOLD", date(2026, 11, 25), date(2026, 11, 26),
            )
        today_frame = next(f for f in frames if f.event_type == "today")
        assert len(today_frame.changed_legs) == 1
        assert today_frame.changed_legs[0]["symbol"] == new_sym
        # The held, unchanged leg is still part of the full combined
        # book for the curve, just not in changed_legs.
        held_in_legs = [l for l in today_frame.legs if l["symbol"] == held_sym]
        assert len(held_in_legs) == 1


# ---------------------------------------------------------------------------
# _compute_breakevens — pure interpolation, mirrors OptionsPayoff.svelte's
# adjustedBreakevens derivation exactly
# ---------------------------------------------------------------------------

class TestComputeBreakevens:
    def test_long_call_breakeven_matches_hand_computed_strike_plus_premium(self):
        # max(spot-100, 0) - 10 -> breakeven at spot=110.
        curve = [{"spot": float(s), "expiry_value": max(s - 100, 0) - 10}
                  for s in range(80, 141, 2)]
        assert pc._compute_breakevens(curve) == pytest.approx([110.0])

    def test_long_put_breakeven_matches_hand_computed_strike_minus_premium(self):
        # max(100-spot, 0) - 10 -> breakeven at spot=90.
        curve = [{"spot": float(s), "expiry_value": max(100 - s, 0) - 10}
                  for s in range(60, 121, 2)]
        assert pc._compute_breakevens(curve) == pytest.approx([90.0])

    def test_straddle_has_two_breakevens(self):
        curve = [{"spot": float(s), "expiry_value": max(s - 100, 0) + max(100 - s, 0) - 20}
                  for s in range(50, 151, 2)]
        assert pc._compute_breakevens(curve) == pytest.approx([80.0, 120.0])

    def test_exact_zero_grid_point_is_deduped_not_emitted_twice(self):
        curve = [
            {"spot": 98.0, "expiry_value": -2.0},
            {"spot": 100.0, "expiry_value": 0.0},
            {"spot": 102.0, "expiry_value": 2.0},
        ]
        assert pc._compute_breakevens(curve) == pytest.approx([100.0])

    def test_no_crossing_returns_empty_list(self):
        curve = [{"spot": float(s), "expiry_value": 10.0 + s} for s in range(0, 10)]
        assert pc._compute_breakevens(curve) == []

    def test_degenerate_curve_under_two_points_returns_empty_list(self):
        assert pc._compute_breakevens([]) == []
        assert pc._compute_breakevens([{"spot": 1.0, "expiry_value": 0.0}]) == []


# ---------------------------------------------------------------------------
# _build_transition_rows — masked, capped display rows for changed_legs
# ---------------------------------------------------------------------------

class TestBuildTransitionRows:
    def test_single_leg_is_masked_and_side_derived_from_qty_sign(self):
        from backend.shared.helpers.utils import mask_account

        raw_account = "ZG0790"
        rows = pc._build_transition_rows([
            {"account": raw_account, "symbol": "GOLD26DECFUT", "qty": 10, "avg_cost": 125000.0},
        ])
        assert len(rows) == 1
        row = rows[0]
        assert row["symbol"] == "GOLD26DECFUT"
        assert row["qty"] == 10
        assert row["avg_cost"] == 125000.0
        assert row["side"] == "BUY"
        assert row["account"] == mask_account(raw_account)
        assert raw_account not in row["account"]

    def test_negative_qty_is_sell(self):
        rows = pc._build_transition_rows(
            [{"account": "ZG0790", "symbol": "X", "qty": -10, "avg_cost": 1.0}],
        )
        assert rows[0]["side"] == "SELL"

    def test_zero_qty_is_closed(self):
        rows = pc._build_transition_rows(
            [{"account": "ZG0790", "symbol": "X", "qty": 0, "avg_cost": 1.0}],
        )
        assert rows[0]["side"] == "CLOSED"

    def test_empty_input_returns_empty_list(self):
        assert pc._build_transition_rows([]) == []

    def test_many_legs_respects_the_cap_with_a_plus_n_more_row(self):
        changed = [
            {"account": "ZG0790", "symbol": f"SYM{i}", "qty": i + 1, "avg_cost": 1.0}
            for i in range(pc.MAX_TRANSITION_LEGS + 3)
        ]
        rows = pc._build_transition_rows(changed)
        assert len(rows) == pc.MAX_TRANSITION_LEGS + 1
        assert rows[-1]["symbol"] == "+3 more"
        assert rows[-1]["qty"] is None
        assert rows[-1]["account"] == ""
        # Every real row is still masked; nothing silently dropped
        # without accounting for it in the "+N more" count.
        for row in rows[:-1]:
            assert row["account"] != "ZG0790"

    def test_missing_account_key_does_not_crash_and_masks_to_empty(self):
        # Mirrors the shape used elsewhere in this test file where a
        # leg dict carries no "account" key at all.
        rows = pc._build_transition_rows(
            [{"symbol": "GOLDM26DECFUT", "qty": -40, "avg_cost": 125001.0}],
        )
        assert rows[0]["account"] == ""


# ---------------------------------------------------------------------------
# render_frame_curve — transition_legs / breakevens wiring
# ---------------------------------------------------------------------------

class TestRenderFrameCurveTransitionWiring:
    def test_changed_legs_defaults_to_none_and_yields_empty_transition_legs(self):
        """Backward-compat: every PRE-EXISTING call site/test in this
        file calls `render_frame_curve(legs)` with a single positional
        arg -- must keep working unchanged, with an empty overlay."""
        legs = [{"symbol": "GOLD26DECFUT", "qty": 10, "avg_cost": 125000.0, "ltp": 126000.0}]
        result = pc.render_frame_curve(legs)
        assert result is not None
        assert result["transition_legs"] == []

    def test_changed_legs_produces_masked_transition_rows(self):
        raw_account = "ZG0790"
        legs = [{"account": raw_account, "symbol": "GOLD26DECFUT", "qty": 10,
                  "avg_cost": 125000.0, "ltp": 126000.0}]
        result = pc.render_frame_curve(legs, changed_legs=[dict(legs[0])])
        assert result is not None
        assert len(result["transition_legs"]) == 1
        row = result["transition_legs"][0]
        assert row["symbol"] == "GOLD26DECFUT"
        assert raw_account not in row["account"]
        assert raw_account not in repr(result)

    def test_breakevens_present_for_a_single_future_leg_at_its_own_entry_price(self):
        # A pure futures leg's payoff is qty*(spot-entry) -- a straight
        # line crossing zero exactly at its own entry price.
        legs = [{"symbol": "GOLD26DECFUT", "qty": 10, "avg_cost": 125000.0, "ltp": 125000.0}]
        result = pc.render_frame_curve(legs)
        assert result is not None
        assert result["breakevens"] == pytest.approx([125000.0], abs=1.0)


# ---------------------------------------------------------------------------
# render_frame_curve / _build_transition_rows — order overlay + entry_spot
# (2026-12-03 addition — real captured fill replaces the fabricated
# strike-mean placeholder and the resultant-position-shaped overlay)
# ---------------------------------------------------------------------------

class TestOrderOverlayAndEntrySpotWiring:
    def test_order_overlay_replaces_position_shaped_transition_legs(self):
        raw_account = "ZG0790"
        # `changed_legs` carries the resultant (CLOSED) position state --
        # a fully-flat leg list has no curve_legs at all, so the HELD
        # leg list passed as `legs` below is what the curve itself
        # renders from; what this test actually checks is the
        # transition_legs shape, which must come from `order_overlay`.
        changed_legs = [{"account": raw_account, "symbol": "GOLD26DEC126000CE", "qty": 0, "avg_cost": 0.0}]
        order_overlay = [{
            "account": raw_account, "symbol": "GOLD26DEC126000CE",
            "side": "SELL", "quantity": 1, "fill_price": 240.0,
        }]
        legs_held = [{"account": raw_account, "symbol": "GOLD26DEC126000CE", "qty": -1,
                       "avg_cost": 240.0, "ltp": 230.0}]
        result = pc.render_frame_curve(legs_held, changed_legs=changed_legs, order_overlay=order_overlay)
        assert result is not None
        assert len(result["transition_legs"]) == 1
        row = result["transition_legs"][0]
        assert row["side"] == "SELL"
        assert row["qty"] == -1          # TRADE qty, signed by side -- not the resultant position qty
        assert row["avg_cost"] == 240.0  # the FILL price, not a resultant average cost
        assert raw_account not in row["account"]
        assert raw_account not in repr(result)

    def test_empty_order_overlay_falls_back_to_byte_identical_position_rows(self):
        """`order_overlay=[]`/`None` must produce the EXACT same
        transition_legs shape as before this feature existed -- no new
        `kind` key, no behavioural change."""
        raw_account = "ZG0790"
        legs = [{"account": raw_account, "symbol": "GOLD26DECFUT", "qty": 10,
                  "avg_cost": 125000.0, "ltp": 126000.0}]
        changed_legs = [dict(legs[0])]
        result_none = pc.render_frame_curve(legs, changed_legs=changed_legs, order_overlay=None)
        result_empty = pc.render_frame_curve(legs, changed_legs=changed_legs, order_overlay=[])
        expected = {
            "symbol": "GOLD26DECFUT", "qty": 10, "avg_cost": 125000.0,
            "side": "BUY", "account": "ZG####",
        }
        assert result_none["transition_legs"] == [expected]
        assert result_empty["transition_legs"] == [expected]

    def test_entry_spot_overrides_fabricated_strike_mean_when_no_real_spot(self):
        """Pure options, no futures leg -- `_resolve_curve_spot()` would
        fall back to the strike-mean placeholder (`spot_is_real=False`);
        `entry_spot` must override it to a REAL value."""
        legs = [{"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "qty": -1,
                  "avg_cost": 240.0, "ltp": 230.0}]
        no_entry = pc.render_frame_curve(legs)
        assert no_entry["spot_is_real"] is False

        with_entry = pc.render_frame_curve(legs, entry_spot=125500.0)
        assert with_entry["spot_is_real"] is True
        assert with_entry["spot"] == 125500.0

    def test_entry_spot_never_overrides_a_real_futures_ltp(self):
        """A frame with a real futures leg already resolves a REAL spot
        from that leg's own LTP -- `entry_spot` must never override it,
        even when one was captured."""
        legs = [
            {"account": "ZG0790", "symbol": "GOLD26DECFUT", "qty": 1,
             "avg_cost": 125000.0, "ltp": 126000.0},
            {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "qty": -1,
             "avg_cost": 240.0, "ltp": 230.0},
        ]
        result = pc.render_frame_curve(legs, entry_spot=999999.0)
        assert result["spot_is_real"] is True
        assert result["spot"] == 126000.0  # the real futures LTP, never the entry_spot override

    def test_order_overlay_header_differs_from_position_header(self):
        order_rows = pc._build_order_overlay_rows([{
            "account": "ZG0790", "symbol": "GOLD26DEC126000CE",
            "side": "SELL", "quantity": 1, "fill_price": 240.0,
        }])
        position_rows = pc._build_transition_rows(
            [{"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "qty": -1, "avg_cost": 240.0}],
        )
        assert "SELL" in pc._format_transition_row(order_rows[0])
        assert "SELL" in pc._format_transition_row(position_rows[0])
        assert order_rows[0]["kind"] == "order"
        assert "kind" not in position_rows[0]


# ---------------------------------------------------------------------------
# _build_frame_figure — legend, breakeven markers, spot/zero styling
# ---------------------------------------------------------------------------

class TestFrameFigureLegendAndMarkers:
    def _payload(self, **overrides):
        base = {
            "spot": 125000.0, "spot_is_real": True,
            "curve": [{"spot": float(s), "expiry_value": float(s) - 125000.0}
                      for s in range(120000, 131000, 1000)],
            "breakevens": [125000.0],
            "transition_legs": [],
            "as_of": "2026-11-27", "event_type": "settlement",
        }
        base.update(overrides)
        return base

    def test_legend_shows_exp_pnl_label(self):
        fig = pc._build_frame_figure(self._payload(), masked_account="ZG####", underlying="GOLD")
        ax = fig.axes[0]
        labels = [t.get_text() for t in ax.get_legend().get_texts()]
        assert "Exp P&L" in labels

    def test_legend_shows_breakeven_once_even_with_two_markers(self):
        payload = self._payload(breakevens=[122000.0, 128000.0])
        fig = pc._build_frame_figure(payload, masked_account="ZG####", underlying="GOLD")
        ax = fig.axes[0]
        labels = [t.get_text() for t in ax.get_legend().get_texts()]
        assert labels.count("Breakeven") == 1
        breakeven_lines = [a for a in ax.get_lines() if (a.get_gid() or "").startswith("breakeven-")]
        assert len(breakeven_lines) == 2

    def test_legend_omits_breakeven_and_spot_when_neither_is_drawn(self):
        payload = self._payload(breakevens=[], spot_is_real=False)
        fig = pc._build_frame_figure(payload, masked_account="ZG####", underlying="GOLD")
        ax = fig.axes[0]
        labels = [t.get_text() for t in ax.get_legend().get_texts()]
        assert "Breakeven" not in labels
        assert "Spot" not in labels
        assert "Exp P&L" in labels

    def test_spot_marker_is_cyan_not_amber_and_distinct_from_breakeven(self):
        """Regression: the spot marker used to be amber/dotted, the
        SAME colour as the breakeven marker -- indistinguishable on a
        rendered frame. Must now be cyan, and never equal to the
        breakeven marker's colour."""
        fig = pc._build_frame_figure(self._payload(), masked_account="ZG####", underlying="GOLD")
        ax = fig.axes[0]
        spot_lines = [a for a in ax.get_lines() if a.get_gid() == "spot-marker"]
        breakeven_lines = [a for a in ax.get_lines() if (a.get_gid() or "").startswith("breakeven-")]
        assert len(spot_lines) == 1
        assert len(breakeven_lines) == 1
        assert spot_lines[0].get_color().lower() == "#22d3ee"
        assert breakeven_lines[0].get_color().lower() != spot_lines[0].get_color().lower()

    def test_zero_pnl_line_still_drawn(self):
        """Regression guard for item 4 -- the zero-P&L reference line
        must still be present after the legend/breakeven/overlay work."""
        fig = pc._build_frame_figure(self._payload(), masked_account="ZG####", underlying="GOLD")
        ax = fig.axes[0]
        zero_lines = [a for a in ax.get_lines() if a.get_gid() == "zero-line"]
        assert len(zero_lines) == 1
        assert zero_lines[0].get_ydata()[0] == 0

    def test_breakeven_label_text_shows_rupee_spot_level(self):
        fig = pc._build_frame_figure(self._payload(), masked_account="ZG####", underlying="GOLD")
        import matplotlib.text
        texts = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
        assert any("₹125,000" in t for t in texts)


# ---------------------------------------------------------------------------
# Position overlay — transition-leg rows render; account always masked
# ---------------------------------------------------------------------------

class TestTransitionOverlayRendering:
    def test_single_transition_leg_renders_symbol_qty_avg_side_masked_account(self):
        from backend.shared.helpers.utils import mask_account
        import matplotlib.text

        raw_account = "ZG0790"
        leg_mask = mask_account(raw_account)
        legs = [{"account": raw_account, "symbol": "GOLD26DECFUT", "qty": 10,
                  "avg_cost": 125000.0, "ltp": 126000.0}]
        payload = pc.render_frame_curve(legs, changed_legs=[dict(legs[0])])
        payload["as_of"] = "2026-11-27"
        payload["event_type"] = "trade"

        # Deliberately a DIFFERENT masked label for the title/legend
        # (`masked_account` is a SEPARATE, caller-supplied display
        # value for the whole clip -- see `routes/derivatives.py`'s
        # joined multi-account label), so this test's presence check
        # below cannot be satisfied by the title alone -- the leg's own
        # mask can only come from the overlay row itself.
        fig = pc._build_frame_figure(payload, masked_account="TITLE-DUMMY-ACCT", underlying="GOLD")
        texts = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
        joined = "\n".join(texts)
        overlay_line = next(t for t in texts if "GOLD26DECFUT" in t)

        assert raw_account not in joined
        assert leg_mask in overlay_line
        assert "GOLD26DECFUT" in joined
        assert "BUY" in joined
        # qty is in CONTRACTS, never mislabelled as "lot" (see
        # CLAUDE.md's "Option qty vs lot_size" guard).
        assert "lot" not in joined.lower()

    def test_no_transition_legs_draws_no_overlay_text(self):
        import matplotlib.text

        legs = [{"symbol": "GOLD26DECFUT", "qty": 10, "avg_cost": 125000.0, "ltp": 126000.0}]
        payload = pc.render_frame_curve(legs)  # no changed_legs -> empty overlay
        payload["as_of"] = "2026-11-27"
        payload["event_type"] = "seed"

        fig = pc._build_frame_figure(payload, masked_account="ZG####", underlying="GOLD")
        texts = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
        assert not any("Position change" in t for t in texts)

    def test_many_changed_legs_respects_cap_without_crashing_or_leaking_raw_accounts(self):
        """A rare multi-symbol-same-day transition must still render
        (never crash), stay capped, and never leak ANY of the extra,
        dropped legs' raw account codes either."""
        import matplotlib.text
        from backend.shared.helpers.utils import mask_account

        raw_accounts = [f"ZG07{90 + i}" for i in range(pc.MAX_TRANSITION_LEGS + 3)]
        changed_legs = [
            {"account": acct, "symbol": f"GOLD26DEC{12000 + i * 100}CE", "qty": i + 1, "avg_cost": 100.0}
            for i, acct in enumerate(raw_accounts)
        ]
        legs = changed_legs  # full book == the changed legs here, for simplicity
        payload = pc.render_frame_curve(legs, changed_legs=changed_legs)
        assert payload is not None
        payload["as_of"] = "2026-11-27"
        payload["event_type"] = "trade"

        fig = pc._build_frame_figure(payload, masked_account="ZG####", underlying="GOLD")
        texts = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
        joined = "\n".join(texts)
        for raw in raw_accounts:
            assert raw not in joined
        assert "+3 more" in joined

        canvas = _canvas_draw(fig)
        assert canvas.shape == (pc.VIDEO_H, pc.VIDEO_W, 4)


def _canvas_draw(fig):
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    return np.asarray(canvas.buffer_rgba())


# ---------------------------------------------------------------------------
# Route-level auth + RBAC (backend/api/routes/derivatives.py)
# ---------------------------------------------------------------------------

class TestRouteGuardWiring:
    def test_controller_uses_strict_jwt_guard_not_demo(self):
        from backend.api.routes.derivatives import DerivativesController
        from backend.api.auth_guard import jwt_guard

        assert DerivativesController.guards == [jwt_guard]


class TestAccountScopeResolution:
    def _fake_broker_account_rows(self, codes):
        class _Row:
            def __init__(self, acct):
                self._acct = acct

            def __getitem__(self, idx):
                return self._acct

        class _FakeResult:
            def __init__(self, codes):
                self._codes = codes

            def all(self):
                return [(c,) for c in self._codes]

        return _FakeResult(codes)

    @pytest.mark.asyncio
    async def test_unresolvable_account_is_403(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from litestar.exceptions import HTTPException

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(return_value=self._fake_broker_account_rows(["ZG0790"]))
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "trader", "sub": "trader1"}

        with patch("backend.api.database.async_session", return_value=fake_cm):
            with pytest.raises(HTTPException) as exc_info:
                await _resolve_accounts_scope(request, ["NOT-A-REAL-ACCOUNT"])
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_empty_accounts_list_is_422(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from litestar.exceptions import HTTPException

        request = MagicMock()
        request.state.token_payload = {"role": "trader", "sub": "trader1"}

        with pytest.raises(HTTPException) as exc_info:
            await _resolve_accounts_scope(request, [])
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_trader_out_of_assigned_scope_is_403(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from litestar.exceptions import HTTPException

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "trader", "sub": "trader1"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch("backend.api.rbac.resolve_role_from_connection", return_value="trader"), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="trader",
             ), \
             patch(
                 "backend.api.routes.derivatives.user_scope_for_connection",
                 new=AsyncMock(return_value=(["ZJ6294"], [])),
             ):
            with pytest.raises(HTTPException) as exc_info:
                await _resolve_accounts_scope(request, ["ZG0790"])
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_within_assigned_scope_resolves(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "trader", "sub": "trader1"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="trader",
             ), \
             patch(
                 "backend.api.routes.derivatives.user_scope_for_connection",
                 new=AsyncMock(return_value=(["ZG0790"], [])),
             ):
            result = await _resolve_accounts_scope(request, ["ZG0790"])
        assert result == ["ZG0790"]

    @pytest.mark.asyncio
    async def test_masked_account_input_resolves_to_raw_code(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "designated", "sub": "owner"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="designated",
             ):
            result = await _resolve_accounts_scope(request, ["ZG####"])
        assert result == ["ZG0790"]

    @pytest.mark.asyncio
    async def test_admin_role_is_rejected_by_view_derivatives_cap(self):
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from litestar.exceptions import HTTPException

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(return_value=self._fake_broker_account_rows(["ZG0790"]))
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "admin", "sub": "admin1"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="admin",
             ):
            with pytest.raises(HTTPException) as exc_info:
                await _resolve_accounts_scope(request, ["ZG0790"])
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_multi_account_resolves_both_when_both_authorised(self):
        """Two distinct, valid accounts both resolve -- the normal
        combined-clip case."""
        from backend.api.routes.derivatives import _resolve_accounts_scope

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "designated", "sub": "owner"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="designated",
             ):
            result = await _resolve_accounts_scope(request, ["ZG0790", "ZJ6294"])
        assert result == ["ZG0790", "ZJ6294"]

    @pytest.mark.asyncio
    async def test_multi_account_fails_whole_request_when_one_is_out_of_scope(self):
        """A trader authorised for ZG0790 but NOT ZJ6294 requesting both
        gets a 403 for the WHOLE request -- never a clip built from only
        the authorised one."""
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from litestar.exceptions import HTTPException

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "trader", "sub": "trader1"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="trader",
             ), \
             patch(
                 "backend.api.routes.derivatives.user_scope_for_connection",
                 new=AsyncMock(return_value=(["ZG0790"], [])),
             ):
            with pytest.raises(HTTPException) as exc_info:
                await _resolve_accounts_scope(request, ["ZG0790", "ZJ6294"])
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_duplicate_raw_and_masked_form_of_same_account_collapses_to_one(self):
        """Requesting the same account once raw and once masked dedupes
        to a single entry, resolved AFTER both forms are individually
        validated."""
        from backend.api.routes.derivatives import _resolve_accounts_scope

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows(["ZG0790", "ZJ6294"]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "designated", "sub": "owner"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="designated",
             ):
            result = await _resolve_accounts_scope(request, ["ZG0790", "ZG####"])
        assert result == ["ZG0790"]

    @pytest.mark.asyncio
    async def test_ambiguous_masked_collision_fails_closed_never_first_match_wins(self):
        """Sibling bug to Bug 3: two roster accounts collide under
        `mask_account()`'s unregistered-fallback scalar mask. Resolving
        a masked-form request to "whichever roster entry iterates
        first" could silently pick the WRONG real account. The whole
        request must fail closed (403), never guess."""
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from backend.shared.helpers.utils import mask_account
        from litestar.exceptions import HTTPException

        acct_x, acct_y = "ZZ0001", "ZZ0002"
        collided_mask = mask_account(acct_x)
        assert collided_mask == mask_account(acct_y), (
            "test fixture assumption: these two codes must collide under "
            "the unregistered-fallback mask_account() pattern"
        )

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows([acct_x, acct_y]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "designated", "sub": "owner"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="designated",
             ):
            with pytest.raises(HTTPException) as exc_info:
                await _resolve_accounts_scope(request, [collided_mask])
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_exact_raw_match_is_never_blocked_by_an_unrelated_masked_collision(self):
        """An exact RAW account match must resolve immediately and
        never be treated as ambiguous, even when OTHER roster accounts
        happen to collide with each other under the masked form."""
        from backend.api.routes.derivatives import _resolve_accounts_scope
        from backend.shared.helpers.utils import mask_account

        acct_x, acct_y = "ZZ0001", "ZZ0002"
        assert mask_account(acct_x) == mask_account(acct_y)

        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(
            return_value=self._fake_broker_account_rows([acct_x, acct_y]),
        )
        fake_cm = AsyncMock()
        fake_cm.__aenter__.return_value = fake_session
        fake_cm.__aexit__.return_value = False

        request = MagicMock()
        request.state.token_payload = {"role": "designated", "sub": "owner"}

        with patch("backend.api.database.async_session", return_value=fake_cm), \
             patch(
                 "backend.api.routes.derivatives.resolve_role_from_connection",
                 return_value="designated",
             ):
            result = await _resolve_accounts_scope(request, [acct_x])
        assert result == [acct_x]


class TestUnauthenticatedGuard:
    @pytest.mark.asyncio
    async def test_jwt_guard_rejects_a_request_with_no_authorization_header(self):
        from backend.api.auth_guard import jwt_guard
        from litestar.exceptions import NotAuthorizedException

        conn = MagicMock()
        conn.headers = {}
        with pytest.raises(NotAuthorizedException):
            await jwt_guard(conn, None)


class TestPayoffClipRequestShape:
    def test_include_closed_defaults_true(self):
        from backend.api.routes.derivatives import PayoffClipRequest

        req = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790"])
        assert req.include_closed is True
        assert req.start_date is None
        assert req.end_date is None

    def test_decodes_iso_date_strings(self):
        import msgspec
        from backend.api.routes.derivatives import PayoffClipRequest

        decoded = msgspec.json.decode(
            b'{"underlying":"GOLD","accounts":["ZG0790"],"start_date":"2026-04-01","end_date":"2026-11-28"}',
            type=PayoffClipRequest,
        )
        assert decoded.start_date == date(2026, 4, 1)
        assert decoded.end_date == date(2026, 11, 28)


# ---------------------------------------------------------------------------
# Full route handler — 404 / 422 / 403 exercised end-to-end via `.fn()`,
# the established pattern for testing a Litestar handler's raw coroutine
# without booting a full app (see test_nav_compute_route.py).
# ---------------------------------------------------------------------------

class TestPayoffClipHandlerEndToEnd:
    def _request(self, role="designated"):
        req = MagicMock()
        req.state.token_payload = {"role": role, "sub": f"{role}-user"}
        return req

    @pytest.mark.asyncio
    async def test_404_when_no_frames_found(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from litestar.exceptions import HTTPException

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790"])
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=AsyncMock(return_value=[]),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await DerivativesController.payoff_clip.fn(
                    self=None, request=self._request(), data=data,
                )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_422_when_start_after_end(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from litestar.exceptions import HTTPException

        data = PayoffClipRequest(
            underlying="GOLD", accounts=["ZG0790"],
            start_date=date(2026, 11, 28), end_date=date(2026, 1, 1),
        )
        with pytest.raises(HTTPException) as exc_info:
            await DerivativesController.payoff_clip.fn(
                self=None, request=self._request(), data=data,
            )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_422_when_frame_cap_exceeded(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from backend.api.algo.payoff_clip import FrameCapExceeded
        from litestar.exceptions import HTTPException

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790"])
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=AsyncMock(side_effect=FrameCapExceeded(99)),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await DerivativesController.payoff_clip.fn(
                    self=None, request=self._request(), data=data,
                )
        assert exc_info.value.status_code == 422

    @pytest.mark.asyncio
    async def test_403_propagates_from_account_scope_resolution(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from litestar.exceptions import HTTPException

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZJ6294"])
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(side_effect=HTTPException(status_code=403, detail="nope")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await DerivativesController.payoff_clip.fn(
                    self=None, request=self._request(role="trader"), data=data,
                )
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_multi_account_rbac_failure_never_reaches_reconstruct(self):
        """When ONE of two requested accounts is out of the caller's
        scope, the whole request fails 403 BEFORE
        `reconstruct_position_timeline` is ever called -- pinning the
        no-partial-leak behaviour, not just the status code. A clip
        built from only the authorised account, with no indication the
        other one was dropped, would be the real failure mode here."""
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from litestar.exceptions import HTTPException

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790", "ZJ6294"])
        reconstruct_mock = AsyncMock()
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(side_effect=HTTPException(status_code=403, detail="nope")),
        ), patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=reconstruct_mock,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await DerivativesController.payoff_clip.fn(
                    self=None, request=self._request(role="trader"), data=data,
                )
        assert exc_info.value.status_code == 403
        reconstruct_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_successful_response_is_a_masked_mp4_download(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from backend.api.algo.payoff_clip import TimelineFrame

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790"])
        frame = TimelineFrame(
            as_of=date(2026, 11, 27), event_type="settlement",
            legs=[{"symbol": "GOLDM26DECFUT", "qty": -40, "avg_cost": 125001.0,
                   "exchange": "MCX", "ltp": 125000.0}],
        )
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=AsyncMock(return_value=[frame]),
        ):
            response = await DerivativesController.payoff_clip.fn(
                self=None, request=self._request(), data=data,
            )
        assert response.media_type == "video/mp4"
        assert b"ZG0790" not in response.content
        assert "ZG0790" not in response.headers["Content-Disposition"]
        # 2026-12-04 (operator): ramboq_<underlying>_clip_<timestamp>.mp4
        assert re.match(
            r'attachment; filename="ramboq_gold_clip_\d{4}-\d{2}-\d{2}-\d{6}\.mp4"',
            response.headers["Content-Disposition"],
        )

    @pytest.mark.asyncio
    async def test_multi_account_success_passes_a_joined_masked_label_and_account_agnostic_filename(self):
        """Two accounts resolved -- `generate_clip_video()` must receive
        ONE joined masked label (never a raw account anywhere), and the
        filename stays `ramboq_{underlying}_clip_{timestamp}.mp4` --
        account-agnostic regardless of how many accounts resolved."""
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from backend.api.algo.payoff_clip import TimelineFrame

        data = PayoffClipRequest(underlying="GOLD", accounts=["ZG0790", "ZJ6294"])
        leg = {"account": "ZG0790", "symbol": "GOLD26DECFUT", "qty": -40,
               "avg_cost": 125001.0, "exchange": "MCX", "ltp": 125000.0}
        frame = TimelineFrame(
            as_of=date(2026, 11, 27), event_type="settlement",
            legs=[leg],
            # The only path that ever carries `changed_legs` from the
            # reconstruction layer into `render_frame_curve()` is THIS
            # route's own wiring (`curve = render_frame_curve(fr.legs,
            # changed_legs=fr.changed_legs)`) -- a revert of that one
            # keyword argument would silently drop the whole position
            # overlay feature while every OTHER test in this file (which
            # all call `render_frame_curve()` directly) kept passing.
            # This test is the end-to-end proof that the wiring is real.
            changed_legs=[dict(leg)],
        )
        with patch(
            "backend.api.routes.derivatives._resolve_accounts_scope",
            new=AsyncMock(return_value=["ZG0790", "ZJ6294"]),
        ), patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=AsyncMock(return_value=[frame]),
        ), patch(
            "backend.api.algo.payoff_clip.generate_clip_video",
        ) as generate_mock:
            generate_mock.return_value = b"fake-mp4-bytes"
            response = await DerivativesController.payoff_clip.fn(
                self=None, request=self._request(), data=data,
            )
        assert response.media_type == "video/mp4"
        assert re.match(
            r'attachment; filename="ramboq_gold_clip_\d{4}-\d{2}-\d{2}-\d{6}\.mp4"',
            response.headers["Content-Disposition"],
        )
        call_args, call_kwargs = generate_mock.call_args
        assert call_kwargs["masked_account"] == "ZG####, ZJ####"
        assert "ZG0790" not in call_kwargs["masked_account"]
        assert "ZJ6294" not in call_kwargs["masked_account"]

        # The payloads actually handed to `generate_clip_video()` --
        # i.e. the exact dicts `_build_frame_figure()` would render --
        # must carry the masked transition overlay, and must never
        # leak either raw account anywhere in that whole structure.
        payloads = call_args[0]
        assert len(payloads) == 1
        assert payloads[0]["transition_legs"] == [{
            "symbol": "GOLD26DECFUT", "qty": -40, "avg_cost": 125001.0,
            "side": "SELL", "account": "ZG####",
        }]
        assert "ZG0790" not in repr(payloads)
        assert "ZJ6294" not in repr(payloads)
