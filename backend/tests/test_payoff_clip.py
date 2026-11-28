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
from backend.api.models import AlgoOrder, Base, DailyBook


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
            Base.metadata.create_all, tables=[DailyBook.__table__, AlgoOrder.__table__],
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
                account, "GOLD", date(2026, 9, 18), date(2026, 9, 24),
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
                account, "GOLDM", date(2026, 11, 26), date(2026, 11, 27),
            )
        settlement_frames = [f for f in frames if f.event_type == "settlement"]
        assert len(settlement_frames) == 1
        assert settlement_frames[0].as_of == date(2026, 11, 27)
        fut_leg = next(l for l in settlement_frames[0].legs if l["symbol"] == "GOLDM26DECFUT")
        assert fut_leg["qty"] == -40

    @pytest.mark.asyncio
    async def test_change_with_a_tradebook_row_is_labelled_trade(self, clip_session_factory):
        from backend.api.models import BrokerPnlHistory

        account = "ZG0790"
        sym = "GOLD26SEP153000PE"
        await _seed(clip_session_factory, [
            # Seed row before start_date, same convention as above.
            _dbook(account, date(2026, 9, 17), sym, 0, 2150.0, ltp=0.0),
            _dbook(account, date(2026, 9, 18), sym, -100, 2150.0, ltp=974.5),
            # BrokerPnlHistory.account is ALWAYS the masked form in real
            # data (confirmed against prod — see the module docstring in
            # models.py) — "ZG####" is mask_account("ZG0790")'s
            # unregistered-fallback output, matching real prod rows.
            BrokerPnlHistory(
                broker="kite", account="ZG####", segment="commodities",
                report_type="tradebook", dedup_key="t1", symbol=sym,
                exchange="MCX", trade_date=date(2026, 9, 18),
                trade_id="t1", order_id="o1",
                sell_qty=100, sell_value=97450.0,
                raw_row={"price": "974.5", "order_execution_time": "2026-09-18T09:13:14"},
            ),
        ])
        with _patch_async_session(clip_session_factory), _patch_today(date(2026, 9, 20)):
            frames = await pc.reconstruct_position_timeline(
                account, "GOLD", date(2026, 9, 18), date(2026, 9, 18),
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
                await pc.reconstruct_position_timeline(account, "GOLD", start, end)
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
                account, "GOLD", date(2026, 11, 26), today,
            )

        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg = next(l for l in today_frames[0].legs if l["symbol"] == sym)
        assert leg["qty"] == 100

    @pytest.mark.asyncio
    async def test_algo_order_already_synced_to_tradebook_is_not_double_counted(self, clip_session_factory):
        from backend.api.models import BrokerPnlHistory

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

        with _patch_async_session(clip_session_factory), _patch_today(today):
            frames = await pc.reconstruct_position_timeline(
                account, "GOLD", date(2026, 11, 26), today,
            )
        today_frames = [f for f in frames if f.event_type == "today"]
        assert len(today_frames) == 1
        leg = next(l for l in today_frames[0].legs if l["symbol"] == sym)
        # If double-counted this would be 200, not 100.
        assert leg["qty"] == 100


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
        from backend.api.routes.derivatives import _resolve_account_scope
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
                await _resolve_account_scope(request, "NOT-A-REAL-ACCOUNT")
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_out_of_assigned_scope_is_403(self):
        from backend.api.routes.derivatives import _resolve_account_scope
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
                await _resolve_account_scope(request, "ZG0790")
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_trader_within_assigned_scope_resolves(self):
        from backend.api.routes.derivatives import _resolve_account_scope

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
            result = await _resolve_account_scope(request, "ZG0790")
        assert result == "ZG0790"

    @pytest.mark.asyncio
    async def test_masked_account_input_resolves_to_raw_code(self):
        from backend.api.routes.derivatives import _resolve_account_scope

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
            result = await _resolve_account_scope(request, "ZG####")
        assert result == "ZG0790"

    @pytest.mark.asyncio
    async def test_admin_role_is_rejected_by_view_derivatives_cap(self):
        from backend.api.routes.derivatives import _resolve_account_scope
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
                await _resolve_account_scope(request, "ZG0790")
        assert exc_info.value.status_code == 403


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

        req = PayoffClipRequest(underlying="GOLD", account="ZG0790")
        assert req.include_closed is True
        assert req.start_date is None
        assert req.end_date is None

    def test_decodes_iso_date_strings(self):
        import msgspec
        from backend.api.routes.derivatives import PayoffClipRequest

        decoded = msgspec.json.decode(
            b'{"underlying":"GOLD","account":"ZG0790","start_date":"2026-04-01","end_date":"2026-11-28"}',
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

        data = PayoffClipRequest(underlying="GOLD", account="ZG0790")
        with patch(
            "backend.api.routes.derivatives._resolve_account_scope",
            new=AsyncMock(return_value="ZG0790"),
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
            underlying="GOLD", account="ZG0790",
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

        data = PayoffClipRequest(underlying="GOLD", account="ZG0790")
        with patch(
            "backend.api.routes.derivatives._resolve_account_scope",
            new=AsyncMock(return_value="ZG0790"),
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

        data = PayoffClipRequest(underlying="GOLD", account="ZJ6294")
        with patch(
            "backend.api.routes.derivatives._resolve_account_scope",
            new=AsyncMock(side_effect=HTTPException(status_code=403, detail="nope")),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await DerivativesController.payoff_clip.fn(
                    self=None, request=self._request(role="trader"), data=data,
                )
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_successful_response_is_a_masked_mp4_download(self):
        from backend.api.routes.derivatives import DerivativesController, PayoffClipRequest
        from backend.api.algo.payoff_clip import TimelineFrame

        data = PayoffClipRequest(underlying="GOLD", account="ZG0790")
        frame = TimelineFrame(
            as_of=date(2026, 11, 27), event_type="settlement",
            legs=[{"symbol": "GOLDM26DECFUT", "qty": -40, "avg_cost": 125001.0,
                   "exchange": "MCX", "ltp": 125000.0}],
        )
        with patch(
            "backend.api.routes.derivatives._resolve_account_scope",
            new=AsyncMock(return_value="ZG0790"),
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
        assert response.headers["Content-Disposition"] == 'attachment; filename="payoff-clip-gold.mp4"'
