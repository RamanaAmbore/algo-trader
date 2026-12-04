"""Tests for `backend/api/algo/entry_baseline.py` — write-side capture
(`_capture_one` / `schedule_entry_baseline_capture`) and read-side
batched lookup (`fetch_entry_baseline_rows`).

DB tests use a real in-memory SQLite engine (the established pattern in
this test suite — see `test_payoff_clip.py` / `test_daily_snapshot.py`)
with the real `FoEntryBaseline` / `AlgoOrder` ORM tables.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo import entry_baseline as eb
from backend.api.models import AlgoOrder, Base, FoEntryBaseline

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def eb_session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[AlgoOrder.__table__, FoEntryBaseline.__table__],
        )
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield session_factory
    await engine.dispose()


async def _seed_algo_order(session_factory, *, order_id: int, account="ZG0790",
                            symbol="GOLD26DECFUT", exchange="MCX", side="BUY", qty=1) -> None:
    async with session_factory() as session:
        session.add(AlgoOrder(
            id=order_id, account=account, symbol=symbol, exchange=exchange,
            transaction_type=side, quantity=qty, status="FILLED",
        ))
        await session.commit()


def _patch_async_session(session_factory):
    return patch("backend.api.database.async_session", new=session_factory)


def _spec(**overrides) -> dict:
    base = {
        "algo_order_id": 1,
        "account": "ZG0790",
        "symbol": "GOLD26DEC126000CE",
        "exchange": "MCX",
        "side": "BUY",
        "quantity": 1,
        "fill_price": 234.5,
        "mode": "live",
        "filled_at": datetime.now(timezone.utc),
        "source": "test",
    }
    base.update(overrides)
    return base


async def _rows(session_factory) -> list:
    async with session_factory() as session:
        res = await session.execute(select(FoEntryBaseline))
        return list(res.scalars().all())


def _fake_quote_broker(last_price: float):
    broker = MagicMock()
    broker.quote.return_value = {"MCX:GOLD26DECFUT": {"last_price": last_price}}
    return broker


# ---------------------------------------------------------------------------
# _capture_one — write-time filter skip branches
# ---------------------------------------------------------------------------

class TestCaptureOneSkipBranches:
    async def test_non_live_mode_is_skipped(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory):
            await eb._capture_one(_spec(mode="paper"))
        assert await _rows(eb_session_factory) == []

    async def test_zero_fill_price_is_skipped(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory):
            await eb._capture_one(_spec(fill_price=0.0))
        assert await _rows(eb_session_factory) == []

    async def test_zero_quantity_is_skipped(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory):
            await eb._capture_one(_spec(quantity=0))
        assert await _rows(eb_session_factory) == []

    async def test_equity_symbol_is_skipped(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1, symbol="RELIANCE")
        with _patch_async_session(eb_session_factory):
            await eb._capture_one(_spec(symbol="RELIANCE", exchange="NSE"))
        assert await _rows(eb_session_factory) == []

    async def test_capture_never_raises_on_internal_exception(self, eb_session_factory):
        """A malformed spec (missing algo_order_id) must log + swallow,
        never propagate — this is scheduled from a fire-and-forget task
        with no caller watching its result."""
        with _patch_async_session(eb_session_factory):
            await eb._capture_one({"mode": "live", "fill_price": 1.0, "quantity": 1,
                                    "symbol": "GOLD26DEC126000CE"})
        # No exception raised is the assertion; nothing to check further.


# ---------------------------------------------------------------------------
# _capture_one — intent is no longer part of the filter at all
# ---------------------------------------------------------------------------

class TestEveryFillCapturedRegardlessOfIntent:
    async def test_a_closing_style_fill_is_captured_same_as_an_opening_one(self, eb_session_factory):
        """There is no `intent` key anywhere in the spec shape this
        module reads — a closing SELL fill is captured identically to an
        opening BUY fill. Regression guard for the (reverted) original
        design that skipped `intent == "close"`."""
        await _seed_algo_order(eb_session_factory, order_id=1, side="SELL")
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)):
            await eb._capture_one(_spec(algo_order_id=1, side="SELL"))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].side == "SELL"


# ---------------------------------------------------------------------------
# _capture_one — options resolve a separate underlying spot quote
# ---------------------------------------------------------------------------

class TestOptionUnderlyingResolution:
    async def test_successful_quote_populates_underlying_fields(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)):
            await eb._capture_one(_spec(algo_order_id=1))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_exchange == "MCX"
        assert rows[0].underlying_price == 2650.0
        assert rows[0].fill_price == 234.5
        assert rows[0].quantity == 1

    async def test_stale_fill_skips_spot_but_still_inserts_order_shape_row(self, eb_session_factory):
        """The staleness guard gates the SPOT fetch only — order-shape
        fields (side/quantity/fill_price) must still be captured."""
        await _seed_algo_order(eb_session_factory, order_id=1)
        old_filled_at = datetime.now(timezone.utc) - timedelta(seconds=400)
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)) as get_broker:
            await eb._capture_one(_spec(algo_order_id=1, filled_at=old_filled_at))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_price is None
        assert rows[0].underlying_exchange is None
        assert rows[0].fill_price == 234.5
        assert rows[0].side == "BUY"
        get_broker.return_value.quote.assert_not_called()

    async def test_missing_filled_at_is_treated_as_stale(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)):
            await eb._capture_one(_spec(algo_order_id=1, filled_at=None))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_price is None

    async def test_quote_failure_leaves_underlying_fields_null(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        broker = MagicMock()
        broker.quote.side_effect = RuntimeError("broker down")
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker", return_value=broker):
            await eb._capture_one(_spec(algo_order_id=1))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_price is None


# ---------------------------------------------------------------------------
# _capture_one — a futures fill is its own underlying reference
# ---------------------------------------------------------------------------

class TestFuturesOwnPriceIsTheUnderlying:
    async def test_mcx_future_uses_its_own_fill_price_no_quote_fetch(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1, symbol="GOLD26DECFUT")
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker") as get_broker:
            await eb._capture_one(_spec(algo_order_id=1, symbol="GOLD26DECFUT", fill_price=126000.0))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_exchange == "MCX"
        assert rows[0].underlying_symbol == "GOLD26DECFUT"
        assert rows[0].underlying_price == 126000.0
        get_broker.assert_not_called()

    async def test_nfo_future_also_uses_its_own_fill_price_no_quote_fetch(self, eb_session_factory):
        """Same convention applies to a non-MCX future (NIFTY futures) —
        this codebase's own established rule (`positions.py:
        _model_price_futures_leg`'s "a future's basis to spot is assumed
        constant") is exchange-agnostic, not MCX-only."""
        await _seed_algo_order(eb_session_factory, order_id=1, symbol="NIFTY26DECFUT", exchange="NFO")
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker") as get_broker:
            await eb._capture_one(_spec(
                algo_order_id=1, symbol="NIFTY26DECFUT", exchange="NFO", fill_price=24500.0,
            ))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_exchange == "NFO"
        assert rows[0].underlying_price == 24500.0
        get_broker.assert_not_called()


# ---------------------------------------------------------------------------
# ON CONFLICT (algo_order_id) DO NOTHING — idempotency against duplicate
# postback delivery
# ---------------------------------------------------------------------------

class TestIdempotency:
    async def test_duplicate_capture_for_same_algo_order_id_is_a_no_op(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1)
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)):
            await eb._capture_one(_spec(algo_order_id=1, fill_price=234.5))
            await eb._capture_one(_spec(algo_order_id=1, fill_price=999.0))  # different price, same order id
        rows = await _rows(eb_session_factory)
        assert len(rows) == 1
        assert rows[0].fill_price == 234.5  # first write wins, second silently dropped


# ---------------------------------------------------------------------------
# schedule_entry_baseline_capture — fire-and-forget scheduling
# ---------------------------------------------------------------------------

class TestScheduleEntryBaselineCapture:
    async def test_schedules_one_task_per_spec_and_they_complete(self, eb_session_factory):
        await _seed_algo_order(eb_session_factory, order_id=1, symbol="GOLD26DECFUT")
        await _seed_algo_order(eb_session_factory, order_id=2, symbol="GOLD26DEC126000CE")
        specs = [
            _spec(algo_order_id=1, symbol="GOLD26DECFUT", fill_price=126000.0),
            _spec(algo_order_id=2, symbol="GOLD26DEC126000CE"),
        ]
        with _patch_async_session(eb_session_factory), \
             patch("backend.brokers.registry.get_market_data_broker",
                   return_value=_fake_quote_broker(2650.0)):
            eb.schedule_entry_baseline_capture(specs)
            # Allow both fire-and-forget tasks to actually run.
            await asyncio.gather(*list(eb._ENTRY_BASELINE_TASKS))
        rows = await _rows(eb_session_factory)
        assert len(rows) == 2

    async def test_schedule_is_a_plain_sync_function(self):
        """Mirrors `orders_postback.py:_pb_schedule_followup_verify` —
        callers that are about to close their own session must be able
        to call this with no `await`."""
        import inspect
        assert not inspect.iscoroutinefunction(eb.schedule_entry_baseline_capture)


# ---------------------------------------------------------------------------
# fetch_entry_baseline_rows — batched read-side lookup
# ---------------------------------------------------------------------------

class TestFetchEntryBaselineRows:
    async def test_rows_sorted_most_recent_first_within_a_key(self, eb_session_factory):
        today = date(2026, 12, 3)
        async with eb_session_factory() as session:
            session.add_all([
                AlgoOrder(id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                          transaction_type="BUY", quantity=1, status="FILLED"),
                AlgoOrder(id=2, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                          transaction_type="BUY", quantity=1, status="FILLED"),
            ])
            session.add_all([
                FoEntryBaseline(
                    algo_order_id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                    side="BUY", quantity=1, fill_price=10.0, underlying_price=100.0,
                    underlying_exchange="MCX", underlying_symbol="XFUT",
                    filled_at=datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc),
                    session_date=today, source="test",
                ),
                FoEntryBaseline(
                    algo_order_id=2, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                    side="BUY", quantity=1, fill_price=11.0, underlying_price=101.0,
                    underlying_exchange="MCX", underlying_symbol="XFUT",
                    filled_at=datetime(2026, 12, 3, 10, 30, tzinfo=timezone.utc),
                    session_date=today, source="test",
                ),
            ])
            await session.commit()
            keys = {("ZG0790", "X26DEC100CE", today)}
            out = await eb.fetch_entry_baseline_rows(session, keys)
        assert len(out[("ZG0790", "X26DEC100CE", today)]) == 2
        first, second = out[("ZG0790", "X26DEC100CE", today)]
        assert first["fill_price"] == 11.0  # most recent (10:30) first
        assert second["fill_price"] == 10.0

    async def test_exact_tuple_match_excludes_a_different_session_date(self, eb_session_factory):
        async with eb_session_factory() as session:
            session.add(AlgoOrder(id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                                   transaction_type="BUY", quantity=1, status="FILLED"))
            session.add(FoEntryBaseline(
                algo_order_id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                side="BUY", quantity=1, fill_price=10.0, underlying_price=100.0,
                underlying_exchange="MCX", underlying_symbol="XFUT",
                filled_at=datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="test",
            ))
            await session.commit()
            keys = {("ZG0790", "X26DEC100CE", date(2026, 12, 3))}
            out = await eb.fetch_entry_baseline_rows(session, keys)
        assert out == {}

    async def test_exchange_is_not_part_of_the_lookup_key(self, eb_session_factory):
        """A leg seeded with no `exchange` yet (e.g. a flat->nonzero leg
        in `payoff_clip.py`'s in-memory running dict, which starts
        `exchange=""`) must still match a captured row whose own
        `exchange` is populated — the key is `(account, symbol,
        session_date)` only."""
        today = date(2026, 12, 3)
        async with eb_session_factory() as session:
            session.add(AlgoOrder(id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                                   transaction_type="BUY", quantity=1, status="FILLED"))
            session.add(FoEntryBaseline(
                algo_order_id=1, account="ZG0790", symbol="X26DEC100CE", exchange="MCX",
                side="BUY", quantity=1, fill_price=10.0, underlying_price=100.0,
                underlying_exchange="MCX", underlying_symbol="XFUT",
                filled_at=datetime(2026, 12, 3, 9, 30, tzinfo=timezone.utc),
                session_date=today, source="test",
            ))
            await session.commit()
            keys = {("ZG0790", "X26DEC100CE", today)}
            out = await eb.fetch_entry_baseline_rows(session, keys)
        assert len(out[("ZG0790", "X26DEC100CE", today)]) == 1

    async def test_empty_keys_returns_empty_dict_with_no_query(self, eb_session_factory):
        async with eb_session_factory() as session:
            out = await eb.fetch_entry_baseline_rows(session, set())
        assert out == {}

    async def test_db_failure_returns_empty_dict_never_raises(self):
        bad_session = AsyncMock()
        bad_session.execute.side_effect = RuntimeError("db down")
        out = await eb.fetch_entry_baseline_rows(bad_session, {("A", "B", date(2026, 1, 1))})
        assert out == {}
