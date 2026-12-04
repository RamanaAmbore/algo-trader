"""Tests for `backend/api/algo/entry_baseline_reconcile.py` — the
POSITION-CHANGE-TRANSITION-grained backfill/outside-platform-trade
reconciliation job (2026-12 correction of the original per-fill design).

DB tests use a real in-memory SQLite engine, mirroring the established
fixture pattern in `test_payoff_clip.py` (a raw `Table` for
`broker_pnl_history` substituting plain `JSON` for the Postgres-only
`JSONB` on `raw_row`) plus `BrokerAccount`/`FoEntryBaseline` ORM tables.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import (
    JSON, Boolean, Column, Date, DateTime, Integer, MetaData, Numeric, String,
    Table, Text, UniqueConstraint,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo import entry_baseline_reconcile as tr
from backend.api.algo import payoff_clip as pc
from backend.api.models import AlgoOrder, Base, BrokerAccount, DailyBook, FoEntryBaseline

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Shared in-memory SQLite fixture (mirrors test_payoff_clip.py's own)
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


def _build_broker_accounts_table(meta: MetaData) -> Table:
    """SQLite-compatible substitute for `BrokerAccount.__table__` --
    `extra_config` is Postgres-only JSONB (SQLite's DDL compiler can't
    render it), so this mirrors every real column with JSON in its
    place, same precedent as `_build_broker_pnl_history_table()` above.
    ORM `select(BrokerAccount)` against this table works because the
    full real column set is present with compatible types."""
    return Table(
        "broker_accounts", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("account", String(32), nullable=False),
        Column("broker_id", String(32), nullable=False, default="zerodha_kite"),
        Column("api_key", Text, nullable=False),
        Column("api_secret_enc", Text, nullable=False),
        Column("password_enc", Text, nullable=False),
        Column("totp_token_enc", Text, nullable=False),
        Column("source_ip", String(64)),
        Column("is_active", Boolean, nullable=False, default=True),
        Column("notes", Text),
        Column("client_id", String(64)),
        Column("access_token_enc", Text),
        Column("priority", Integer, nullable=False, default=100),
        Column("extra_config", JSON, nullable=False, default=dict),
        Column("historical_data_enabled", Boolean, nullable=False, default=True),
        Column("poll_priority", String(8), nullable=False, default="hot"),
        Column("auto_downgrade_enabled", Boolean, nullable=False, default=False),
        Column("auto_downgraded_at", DateTime(timezone=True)),
        Column("auto_downgrade_reason", Text),
        Column("circuit_breaker_enabled", Boolean, nullable=False, default=False),
        Column("display_order", Integer, nullable=False, default=500),
        Column("created_at", DateTime(timezone=True)),
        Column("updated_at", DateTime(timezone=True)),
    )


def _build_settings_table(meta: MetaData) -> Table:
    """SQLite-compatible substitute for `Setting.__table__` -- `schema`
    is Postgres-only JSONB, same precedent as the other substitute
    tables above. `_tr_read_mtd_synced_through()` reads this table
    directly (bypassing `settings.get_string()`'s in-process cache --
    see that function's own docstring for why), so tests seed a real
    row here rather than patching `get_string`."""
    return Table(
        "settings", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("category", String(32), nullable=False),
        Column("key", String(128), nullable=False, unique=True),
        Column("value_type", String(16), nullable=False),
        Column("value", Text, nullable=False, default=""),
        Column("default_value", Text, nullable=False, default=""),
        Column("description", Text, nullable=False, default=""),
        Column("schema", JSON),
        Column("units", String(16)),
        Column("updated_at", DateTime(timezone=True)),
    )


async def _seed_mtd_marker(session_factory, value: str) -> None:
    """Seeds the Kite tradebook sync's own 'synced through' marker as a
    real `settings` row -- `_tr_read_mtd_synced_through()` SELECTs this
    table directly, never `get_string()`."""
    from sqlalchemy import insert
    async with session_factory() as session:
        table = Base.metadata.tables["settings"]
        await session.execute(insert(table).values(
            category="task_markers", key=tr._MTD_SYNCED_THROUGH_KEY,
            value_type="string", value=value, default_value="",
        ))
        await session.commit()


@pytest_asyncio.fixture
async def rc_session_factory():
    meta = MetaData()
    _build_broker_pnl_history_table(meta)
    _build_broker_accounts_table(meta)
    _build_settings_table(meta)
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


def _patch_async_session(session_factory):
    return patch("backend.api.database.async_session", new=session_factory)


def _dbook(account, d, symbol, qty, avg_cost=100.0, *, exchange="MCX", ltp=0.0, lot_size=100):
    lots = int(qty / lot_size) if lot_size else qty
    return DailyBook(
        date=d, account=account, segment="commodity", kind="positions",
        symbol=symbol, exchange=exchange, qty=qty, lots=lots or 1,
        lot_size=lot_size, avg_cost=avg_cost, ltp=ltp,
        captured_at=datetime(d.year, d.month, d.day, 10, tzinfo=timezone.utc),
    )


def _broker_account(account, broker_id="zerodha_kite", is_active=True):
    return BrokerAccount(
        account=account, broker_id=broker_id, api_key="x", api_secret_enc="x",
        password_enc="x", totp_token_enc="x", is_active=is_active,
    )


async def _seed(session_factory, rows):
    async with session_factory() as session:
        for r in rows:
            session.add(r)
        await session.commit()


async def _tradebook_row(session_factory, *, account_masked, symbol, trade_date,
                          exec_time, price, trade_id, qty=50, buy=True, exchange="MCX",
                          instrument_type="future", symbol_root="GOLD"):
    """Confirmed against a live prod `broker_pnl_history` row
    (2026-12-03): `raw_row['order_execution_time']` is a NAIVE
    ISO-8601 string with no offset (e.g. `"2026-11-27T23:07:07"`),
    never a timezone-aware one -- `exec_time`'s tzinfo (if any) is
    stripped here so every caller's wall-clock digits land in the raw
    row exactly as Kite's own export shapes them, matching
    `_tradebook_event_timestamp()`'s/`_coerce_aware_ist()`'s own
    "naive == IST wall-clock" convention."""
    from sqlalchemy import insert
    naive_exec = exec_time.replace(tzinfo=None) if exec_time.tzinfo else exec_time
    async with session_factory() as session:
        table = Base.metadata.tables["broker_pnl_history"]
        await session.execute(insert(table).values(
            broker="kite", account=account_masked, segment="commodities",
            report_type="tradebook", dedup_key=f"dedup-{trade_id}",
            symbol=symbol, exchange=exchange, instrument_type=instrument_type,
            symbol_root=symbol_root, trade_date=trade_date,
            trade_id=trade_id, order_id=f"ord-{trade_id}",
            buy_qty=qty if buy else 0, sell_qty=0 if buy else qty,
            buy_value=qty * price if buy else 0, sell_value=0 if buy else qty * price,
            raw_row={"price": str(price), "order_execution_time": naive_exec.isoformat()},
        ))
        await session.commit()


async def _rows(session_factory) -> list:
    from sqlalchemy import select
    async with session_factory() as session:
        res = await session.execute(select(FoEntryBaseline))
        return list(res.scalars().all())


def _registry_patch(mapping: dict):
    """Mirrors test_payoff_clip.py's own `patch.object(utils_mod,
    "_REGISTRY", ...)` precedent -- both `mask_account()` and
    `is_account_registered()` read this dict directly."""
    import backend.shared.helpers.utils as utils_mod
    return patch.object(utils_mod, "_REGISTRY", mapping)


# ---------------------------------------------------------------------------
# Schema — nullable algo_order_id, trade_id, reconcile_key dedup
# ---------------------------------------------------------------------------

class TestSchema:
    async def test_null_algo_order_id_with_trade_id_is_accepted(self, rc_session_factory):
        await _seed(rc_session_factory, [
            FoEntryBaseline(
                algo_order_id=None, account="ZG0790", symbol="GOLD26DECFUT",
                exchange="MCX", side="BUY", quantity=1, fill_price=100.0,
                filled_at=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="tradebook_reconcile",
                trade_id="T1", reconcile_key="ZG0790|GOLD26DECFUT|2026-12-01",
            ),
        ])
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        assert rows[0].algo_order_id is None
        assert rows[0].trade_id == "T1"

    async def test_reconcile_key_conflict_is_a_no_op(self, rc_session_factory):
        """`ON CONFLICT (reconcile_key) DO NOTHING` -- the reconcile
        path's own idempotency, independent of `algo_order_id`."""
        with _patch_async_session(rc_session_factory):
            await tr._tr_insert_row(
                algo_order_id=None, account="ZG0790", symbol="GOLD26DECFUT",
                exchange="MCX", side="BUY", quantity=50, fill_price=100.0,
                underlying_exchange=None, underlying_symbol=None, underlying_price=None,
                filled_at=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="tradebook_reconcile",
                trade_id="T1", reconcile_key="ZG0790|GOLD26DECFUT|2026-12-01",
            )
            await tr._tr_insert_row(
                algo_order_id=None, account="ZG0790", symbol="GOLD26DECFUT",
                exchange="MCX", side="BUY", quantity=999, fill_price=999.0,
                underlying_exchange=None, underlying_symbol=None, underlying_price=None,
                filled_at=datetime(2026, 12, 1, 11, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="tradebook_reconcile",
                trade_id="T2", reconcile_key="ZG0790|GOLD26DECFUT|2026-12-01",
            )
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        assert rows[0].quantity == 50  # first write wins

    async def test_multiple_null_reconcile_keys_coexist(self, rc_session_factory):
        """Every LIVE-path row leaves `reconcile_key` NULL -- SQL NULLs
        never conflict with each other under a UNIQUE constraint, so
        two live rows (and a reconcile row) can all coexist."""
        with _patch_async_session(rc_session_factory):
            await tr._tr_insert_row(
                algo_order_id=None, account="ZG0790", symbol="A26DECFUT",
                exchange="MCX", side="BUY", quantity=1, fill_price=1.0,
                underlying_exchange=None, underlying_symbol=None, underlying_price=None,
                filled_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="kite_postback",
                trade_id=None, reconcile_key=None,
            )
            await tr._tr_insert_row(
                algo_order_id=None, account="ZG0790", symbol="B26DECFUT",
                exchange="MCX", side="BUY", quantity=1, fill_price=1.0,
                underlying_exchange=None, underlying_symbol=None, underlying_price=None,
                filled_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="kite_postback",
                trade_id=None, reconcile_key=None,
            )
        rows = await _rows(rc_session_factory)
        assert len(rows) == 2


# ---------------------------------------------------------------------------
# _tr_process_leg_transition — the per-transition unit
# ---------------------------------------------------------------------------

class TestProcessLegTransition:
    async def test_zero_delta_is_skipped(self, rc_session_factory):
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session, {"account": "ZG0790", "symbol": "X26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {("ZG0790", "X26DECFUT"): 50}, stats, {}, "X",
                )
        assert stats["skipped_zero_delta"] == 1
        assert await _rows(rc_session_factory) == []

    async def test_already_existing_row_is_skipped(self, rc_session_factory):
        await _seed(rc_session_factory, [
            FoEntryBaseline(
                algo_order_id=None, account="ZG0790", symbol="X26DECFUT", exchange="MCX",
                side="BUY", quantity=50, fill_price=100.0,
                filled_at=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
                session_date=date(2026, 12, 1), source="kite_postback",
            ),
        ])
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session, {"account": "ZG0790", "symbol": "X26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {}, stats, {}, "X",
                )
        assert stats["skipped_existing"] == 1
        assert len(await _rows(rc_session_factory)) == 1

    async def test_no_tradebook_trade_found_is_skipped_as_settlement_only(self, rc_session_factory):
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session, {"account": "ZG0790", "symbol": "X26DECFUT", "exchange": "MCX", "qty": 0},
                    date(2026, 12, 1), {("ZG0790", "X26DECFUT"): 50}, stats, {}, "X",
                )
        assert stats["skipped_no_trade"] == 1
        assert await _rows(rc_session_factory) == []

    async def test_unregistered_account_skips_tradebook_attribution(self, rc_session_factory):
        """No `_registry_patch` -- account is NOT registered, matching
        `_apply_today_fills()`'s own fail-safe (never guess, never
        attribute a row that might belong to a different real account)."""
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session, {"account": "ZG0790", "symbol": "X26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {}, stats, {}, "X",
                )
        assert stats["skipped_unregistered_account"] == 1
        assert await _rows(rc_session_factory) == []

    async def test_future_leg_uses_own_trade_price_no_historical_fetch(self, rc_session_factory):
        exec_ts = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=126000.0,
            trade_id="T1", symbol_root="GOLD", instrument_type="future",
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday") as fetch:
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DECFUT"): 0}, stats, {}, "GOLD",
                )
        fetch.assert_not_called()
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        row = rows[0]
        assert row.account == "ZG0790"          # raw, never masked
        assert row.side == "BUY"
        assert row.quantity == 50
        assert row.fill_price == 126000.0
        assert row.underlying_exchange == "MCX"
        assert row.underlying_symbol == "GOLD26DECFUT"
        assert row.underlying_price == 126000.0
        assert row.trade_id == "T1"
        assert row.reconcile_key == "ZG0790|GOLD26DECFUT|2026-12-01"
        assert row.algo_order_id is None
        assert row.source == "tradebook_reconcile"
        assert stats["inserted"] == 1

    async def test_option_leg_resolves_historical_spot_via_get_or_fetch_intraday(self, rc_session_factory):
        exec_ts = datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DEC126000CE",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=234.5,
            trade_id="T2", symbol_root="GOLD", instrument_type="option",
        )
        bars = [
            {"bar_ts": "2026-12-01T09:30:00+00:00", "open": 1, "high": 1, "low": 1, "close": 126100.0, "volume": 1},
            {"bar_ts": "2026-12-01T10:00:00+00:00", "open": 1, "high": 1, "low": 1, "close": 126300.0, "volume": 1},
        ]
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday",
                   new=AsyncMock(return_value=bars)), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD26DECFUT"):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DEC126000CE"): 0}, stats, {}, "GOLD",
                )
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        row = rows[0]
        assert row.fill_price == 234.5
        assert row.underlying_symbol == "GOLD26DECFUT"
        # 09:30 bar is closer to the 09:45 trigger than the 10:00 bar.
        assert row.underlying_price == 126100.0
        assert stats["degraded_no_spot"] == 0

    async def test_option_leg_degrades_to_null_spot_when_intraday_is_empty(self, rc_session_factory):
        """The lookback-too-old / expired-anchor-token case -- confirmed
        (`_get_today_token_map`/`_broker_fetch_sync`) to converge on an
        empty `[]` result; this must still INSERT the order-shape row,
        never retried again once inserted."""
        exec_ts = datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DEC126000CE",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=234.5,
            trade_id="T2", symbol_root="GOLD", instrument_type="option",
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday",
                   new=AsyncMock(return_value=[])), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD26DECFUT"), \
             patch("backend.api.algo.symbol_resolver.list_active_futures",
                   new=AsyncMock(return_value=[])):
            # list_active_futures=[] -- the broker-health probe stays
            # silent (an instruments-cache-cold condition, never evidence
            # of a broker outage), so this stays a genuine, definitive miss.
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DEC126000CE"): 0}, stats, {}, "GOLD",
                )
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        assert rows[0].underlying_exchange is None
        assert rows[0].underlying_symbol is None
        assert rows[0].underlying_price is None
        assert rows[0].fill_price == 234.5       # order-shape fields intact
        assert rows[0].quantity == 1
        assert stats["degraded_no_spot"] == 1
        assert stats["inserted"] == 1

    async def test_option_leg_broker_error_defers_rather_than_inserting_degraded_row(self, rc_session_factory):
        """A RAISED exception from `get_or_fetch_intraday()` (the
        transient-outage / Kite-token-rollover shape) must NOT be
        treated the same as a definitive empty-bars miss -- no row is
        inserted at all this run, so a later healthy run gets a real
        chance to resolve the spot instead of it being permanently
        baked in as null."""
        exec_ts = datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DEC126000CE",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=234.5,
            trade_id="T2", symbol_root="GOLD", instrument_type="option",
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday",
                   new=AsyncMock(side_effect=RuntimeError("kite connection down"))), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD26DECFUT"):
            async with rc_session_factory() as session:
                had_error = await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DEC126000CE"): 0}, stats, {}, "GOLD",
                )
        assert had_error is True
        assert await _rows(rc_session_factory) == []
        assert stats["inserted"] == 0
        assert stats["degraded_no_spot"] == 0
        assert stats["deferred_broker_error"] == 1

    async def test_late_mcx_evening_trade_session_matches_trade_date(self, rc_session_factory):
        """Confirmed against a real prod `broker_pnl_history` row
        (2026-12-03): a 23:07 IST MCX trade's own `trade_date` is the
        SAME calendar day -- the session-mismatch guard must not reject
        a genuine same-day late-evening fill."""
        exec_ts = datetime(2026, 11, 27, 23, 7, 7)  # naive == IST wall-clock
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLDM26NOV124000CE",
            trade_date=date(2026, 11, 27), exec_time=exec_ts, price=45.5,
            trade_id="T-LATE", symbol_root="GOLDM", instrument_type="option",
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday",
                   new=AsyncMock(return_value=[])), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLDM26NOVFUT"), \
             patch("backend.api.algo.symbol_resolver.list_active_futures",
                   new=AsyncMock(return_value=[])):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLDM26NOV124000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 11, 27), {("ZG0790", "GOLDM26NOV124000CE"): 0}, stats, {}, "GOLDM",
                )
        assert stats["skipped_session_mismatch"] == 0
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        assert rows[0].session_date == date(2026, 11, 27)

    async def test_sell_delta_resolves_side_sell_and_magnitude(self, rc_session_factory):
        """Reducing a long position: delta<0 -> SELL, quantity=|delta|,
        never the resultant position quantity."""
        exec_ts = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=125000.0,
            trade_id="T3", symbol_root="GOLD", instrument_type="future", buy=False,
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}):
            async with rc_session_factory() as session:
                await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DECFUT", "exchange": "MCX", "qty": 20},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DECFUT"): 50}, stats, {}, "GOLD",
                )
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        assert rows[0].side == "SELL"
        assert rows[0].quantity == 30


def _fresh_stats() -> dict:
    return {
        "transitions_considered": 0, "inserted": 0, "skipped_existing": 0,
        "skipped_no_trade": 0, "skipped_session_mismatch": 0,
        "skipped_zero_delta": 0, "skipped_unregistered_account": 0,
        "degraded_no_spot": 0, "deferred_broker_error": 0,
    }


# ---------------------------------------------------------------------------
# Environmental conditions defer (never permanently skip) -- post-review fix
# ---------------------------------------------------------------------------

class TestEnvironmentalConditionsDefer:
    async def test_existing_row_check_raising_defers_rather_than_skips(self, rc_session_factory):
        """A DB blip on the existing-row check must never be treated as
        either 'safe to proceed' or 'permanently done' -- it defers."""
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}):
            async with rc_session_factory() as session:
                with patch.object(session, "execute", side_effect=RuntimeError("db blip")):
                    had_error = await tr._tr_process_leg_transition(
                        session,
                        {"account": "ZG0790", "symbol": "GOLD26DECFUT", "exchange": "MCX", "qty": 50},
                        date(2026, 12, 1), {("ZG0790", "GOLD26DECFUT"): 0}, stats, {}, "GOLD",
                    )
        assert had_error is True
        assert stats["deferred_broker_error"] == 1
        assert stats["skipped_existing"] == 0
        assert await _rows(rc_session_factory) == []

    async def test_tradebook_lookup_raising_defers_rather_than_skips(self, rc_session_factory):
        """A DB blip on the tradebook lookup itself must defer, never be
        recorded as a genuine 'no trade exists' (settlement-only) answer."""
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.algo.entry_baseline_reconcile._tr_fetch_symbol_trades",
                   new=AsyncMock(side_effect=RuntimeError("db blip"))):
            async with rc_session_factory() as session:
                had_error = await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DECFUT"): 0}, stats, {}, "GOLD",
                )
        assert had_error is True
        assert stats["deferred_broker_error"] == 1
        assert stats["skipped_no_trade"] == 0
        assert await _rows(rc_session_factory) == []

    async def test_unregistered_account_also_defers_belt_and_suspenders(self, rc_session_factory):
        """Registration absence is treated as a defer too (confirmed via
        live log evidence that registration already agrees with the Kite
        sync script's own masks for both tracked accounts today -- this
        is defense-in-depth, not a known-live gap)."""
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory):
            async with rc_session_factory() as session:
                had_error = await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DECFUT", "exchange": "MCX", "qty": 50},
                    date(2026, 12, 1), {}, stats, {}, "GOLD",
                )
        assert had_error is True
        assert stats["skipped_unregistered_account"] == 1
        assert stats["deferred_broker_error"] == 1


# ---------------------------------------------------------------------------
# Broker-health probe -- the real fix for the token-rollover risk
# ---------------------------------------------------------------------------

class TestBrokerHealthProbe:
    async def test_probe_confirms_unhealthy_defers_rather_than_null_spot_insert(self, rc_session_factory):
        """Empty bars for the real leg AND an empty probe result (the
        front-month future ALSO has no data) -- genuine evidence of a
        broker outage, not a definitive miss. Must defer, never insert."""
        exec_ts = datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DEC126000CE",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=234.5,
            trade_id="T2", symbol_root="GOLD", instrument_type="option",
        )
        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday",
                   new=AsyncMock(return_value=[])), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD26DECFUT"), \
             patch("backend.api.algo.symbol_resolver.list_active_futures",
                   new=AsyncMock(return_value=["GOLD26DECFUT"])):
            async with rc_session_factory() as session:
                had_error = await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DEC126000CE"): 0}, stats, {}, "GOLD",
                )
        assert had_error is True
        assert stats["inserted"] == 0
        assert stats["degraded_no_spot"] == 0
        assert stats["deferred_broker_error"] == 1
        assert await _rows(rc_session_factory) == []

    async def test_probe_confirms_healthy_proceeds_with_null_spot_insert(self, rc_session_factory):
        """Empty bars for the real leg, but the probe's OWN front-month
        future genuinely has data -- the broker is healthy, so the
        leg's own empty result is a real, definitive miss (e.g. an
        expired/rolled contract) and the null-spot row is inserted."""
        exec_ts = datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DEC126000CE",
            trade_date=date(2026, 12, 1), exec_time=exec_ts, price=234.5,
            trade_id="T2", symbol_root="GOLD", instrument_type="option",
        )
        probe_bars = [{"bar_ts": "2026-12-02T09:30:00+00:00", "open": 1, "high": 1, "low": 1, "close": 127000.0, "volume": 1}]
        call_log: list = []

        async def fake_fetch(sym, exch, on_date, **kw):
            call_log.append((sym, exch, on_date))
            if sym == "GOLD26DEC126000CE" or on_date == date(2026, 12, 1):
                return []
            return probe_bars

        stats = _fresh_stats()
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.api.persistence.intraday_store.get_or_fetch_intraday", new=fake_fetch), \
             patch("backend.api.algo.derivatives.option_underlying_quote_key",
                   return_value="MCX:GOLD26DECFUT"), \
             patch("backend.api.algo.symbol_resolver.list_active_futures",
                   new=AsyncMock(return_value=["GOLD26DECFUT"])):
            async with rc_session_factory() as session:
                had_error = await tr._tr_process_leg_transition(
                    session,
                    {"account": "ZG0790", "symbol": "GOLD26DEC126000CE", "exchange": "MCX", "qty": 1},
                    date(2026, 12, 1), {("ZG0790", "GOLD26DEC126000CE"): 0}, stats, {}, "GOLD",
                )
        assert had_error is False
        assert stats["inserted"] == 1
        assert stats["degraded_no_spot"] == 1
        rows = await _rows(rc_session_factory)
        assert rows[0].underlying_price is None
        # The probe really ran a SECOND fetch (the front-month future).
        assert len(call_log) == 2

    async def test_probe_is_memoized_once_per_exchange_per_run(self, rc_session_factory):
        """Two legs needing a probe on the SAME exchange must only
        trigger ONE real probe call -- the second reuses the cached
        verdict."""
        probe_calls: list = []

        async def fake_list_active_futures(root, exchange, limit=1):
            probe_calls.append((root, exchange))
            return []  # instruments cache cold -- probe stays silent (healthy=True)

        probe_cache: dict = {}
        with patch("backend.api.algo.symbol_resolver.list_active_futures", new=fake_list_active_futures):
            healthy1 = await tr._tr_probe_broker_health(probe_cache, "GOLD", "MCX")
            healthy2 = await tr._tr_probe_broker_health(probe_cache, "SILVER", "MCX")
        assert healthy1 is True
        assert healthy2 is True
        assert len(probe_calls) == 1  # memoized by exchange, not re-run for a second root


# ---------------------------------------------------------------------------
# Kite-only scope
# ---------------------------------------------------------------------------

class TestKiteOnlyScope:
    async def test_kite_accounts_resolves_only_zerodha_kite_broker_id(self, rc_session_factory):
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _broker_account("ZJ6294", "kite"),
            _broker_account("DH3747", "dhan"),
            _broker_account("GR87DF", "groww"),
            _broker_account("ZX9999", "zerodha_kite", is_active=False),
        ])
        async with rc_session_factory() as session:
            kite, non_kite = await tr._tr_kite_accounts(session)
        assert kite == ["ZG0790", "ZJ6294"]
        assert non_kite == 2  # DH3747 + GR87DF (ZX9999 excluded entirely, inactive)

    async def test_run_logs_and_counts_non_kite_accounts_without_processing_them(self, rc_session_factory):
        await _seed(rc_session_factory, [
            _broker_account("DH3747", "dhan"),
            _broker_account("GR87DF", "groww"),
        ])
        with _patch_async_session(rc_session_factory):
            stats = await tr.run_entry_baseline_reconciliation()
        assert stats["non_kite_accounts_skipped"] == 2
        assert stats["roots_considered"] == 0  # no Kite accounts at all -> nothing to scan


# ---------------------------------------------------------------------------
# Cursor + batch pacing
# ---------------------------------------------------------------------------

class TestCursorAndPacing:
    async def test_cursor_round_trips(self):
        async def _noop(*a, **k):
            return None
        with patch("backend.shared.helpers.settings.set_string", new=AsyncMock()) as set_mock, \
             patch("backend.shared.helpers.settings.get_string", return_value="2026-11-01"):
            got = tr._tr_read_cursor("GOLD")
            assert got == date(2026, 11, 1)
            await tr._tr_write_cursor("GOLD", date(2026, 11, 2))
            set_mock.assert_awaited_once()
            args, kwargs = set_mock.call_args
            assert args[0] == "task_markers.entry_baseline_reconcile_cursor_GOLD"
            assert args[1] == "2026-11-02"
            assert kwargs["category"] == "task_markers"

    async def test_malformed_cursor_value_returns_none(self):
        with patch("backend.shared.helpers.settings.get_string", return_value="not-a-date"):
            assert tr._tr_read_cursor("GOLD") is None

    async def test_root_already_caught_up_through_yesterday_is_skipped(self, rc_session_factory):
        today = date(2026, 12, 3)
        yesterday = today - timedelta(days=1)
        stats = {"roots_fully_caught_up": 0}
        with patch("backend.shared.helpers.settings.get_string", return_value=yesterday.isoformat()):
            async with rc_session_factory() as session:
                await tr._tr_process_root(session, ["ZG0790"], "GOLD", yesterday, [80], stats, {})
        assert stats["roots_fully_caught_up"] == 1

    async def test_batch_budget_caps_transitions_considered_per_run(self, rc_session_factory):
        """Three real daily_book transition days for one root, budget=1
        -- only ONE is considered this run. The cursor DOES advance past
        that one genuinely completed frame (the stall fix below) -- it
        is the WINDOW's own end that is never blindly advanced to."""
        await _seed(rc_session_factory, [
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 80),
            _dbook("ZG0790", date(2026, 11, 6), "GOLD26DECFUT", 0),
        ])
        stats = _fresh_stats()
        stats["windows_processed"] = 0
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()) as set_mock:
            async with rc_session_factory() as session:
                budget = [1]
                await tr._tr_process_root(
                    session, ["ZG0790"], "GOLD", date(2026, 11, 10), budget, stats, {},
                )
        assert stats["transitions_considered"] == 1
        set_mock.assert_awaited_once()
        args, _ = set_mock.call_args
        assert args[1] == "2026-11-02"  # the ONE completed frame -- never the full window end (11-10)

    async def test_batch_budget_exhaustion_mid_window_still_advances_past_completed_frames(self, rc_session_factory):
        """The stall/starvation fix: budget is charged per LEG, but the
        cursor advances past every FULLY-completed frame even when the
        window as a whole can't finish -- so a root with more changed
        days than one run's budget still makes guaranteed forward
        progress every run, rather than being stuck re-processing frame
        0 forever while starving every root that sorts after it."""
        await _seed(rc_session_factory, [
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 80),
            _dbook("ZG0790", date(2026, 11, 6), "GOLD26DECFUT", 0),
        ])
        stats = _fresh_stats()
        stats["windows_processed"] = 0
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()) as set_mock:
            async with rc_session_factory() as session:
                # Budget=2 lets the first TWO real transition days (Nov 2
                # and Nov 4) complete, but not the third (Nov 6).
                budget = [2]
                await tr._tr_process_root(
                    session, ["ZG0790"], "GOLD", date(2026, 11, 10), budget, stats, {},
                )
        assert stats["transitions_considered"] == 2
        set_mock.assert_awaited_once()
        args, _ = set_mock.call_args
        assert args[1] == "2026-11-04"  # advanced past the 2 completed frames, not the whole window

    async def test_full_window_under_budget_advances_cursor(self, rc_session_factory):
        await _seed(rc_session_factory, [
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0),
        ])
        stats = _fresh_stats()
        stats["windows_processed"] = 0
        with _patch_async_session(rc_session_factory), _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()) as set_mock:
            async with rc_session_factory() as session:
                budget = [80]
                await tr._tr_process_root(
                    session, ["ZG0790"], "GOLD", date(2026, 11, 10), budget, stats, {},
                )
        assert stats["transitions_considered"] == 2  # both real change-days visited
        assert set_mock.await_count >= 1

    async def test_quiet_root_after_full_window_completion_still_reaches_a_much_later_transition(self, rc_session_factory):
        """Pins the OTHER half of the stall fix: on a FULLY-completed
        window (no budget exhaustion, no broker error), the cursor must
        advance to the window's own END, never just the last real
        transition's own date -- otherwise a root that opens, closes,
        then stays flat for over a `_WINDOW_DAYS` span gets its cursor
        stuck at the close date FOREVER, and a genuinely new transition
        landing ~40 days later (well past the first 25-day window) is
        never reached by any later run."""
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "AAA26DECFUT", 50, exchange="MCX"),
            _dbook("ZG0790", date(2026, 11, 4), "AAA26DECFUT", 0, exchange="MCX"),
            _dbook("ZG0790", date(2026, 12, 14), "AAA26DECFUT", 30, exchange="MCX"),
        ])
        for d, price in [(date(2026, 11, 2), 100.0), (date(2026, 11, 4), 110.0), (date(2026, 12, 14), 120.0)]:
            await _tradebook_row(
                rc_session_factory, account_masked="Z1####", symbol="AAA26DECFUT",
                trade_date=d, exec_time=datetime(d.year, d.month, d.day, 9, 30),
                price=price, trade_id=f"T-{d}", symbol_root="AAA", instrument_type="future",
            )
        await _seed_mtd_marker(rc_session_factory, "2026-12-20")
        cursor_store: dict = {}

        async def fake_set_string(key, value, **kw):
            cursor_store[key] = value

        def fake_get_string(key, default=""):
            return cursor_store.get(key, default)

        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", side_effect=fake_get_string), \
             patch("backend.shared.helpers.settings.set_string", side_effect=fake_set_string):
            stats1 = await tr.run_entry_baseline_reconciliation()
            stats2 = await tr.run_entry_baseline_reconciliation()

        rows = await _rows(rc_session_factory)
        assert (("AAA26DECFUT", date(2026, 12, 14)) in {(r.symbol, r.session_date) for r in rows})
        assert stats1["inserted"] + stats2["inserted"] == 3
        # The cursor genuinely reached yesterday -- the root is caught up,
        # never stuck at the Nov 4 close.
        assert cursor_store[tr._tr_cursor_key("AAA")] == "2026-12-20"

    async def test_second_run_after_budget_exhaustion_finishes_the_remaining_root(self, rc_session_factory):
        """End-to-end confirmation of the stall fix across two runs with
        a tiny shared budget: root A (3 transition days) and root B
        (1 transition day), B sorting after A. The first run must not
        starve B forever -- it should make progress on A and leave B for
        a later run, and a second run must finish both."""
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "AAA26DECFUT", 50, exchange="MCX"),
            _dbook("ZG0790", date(2026, 11, 4), "AAA26DECFUT", 80, exchange="MCX"),
            _dbook("ZG0790", date(2026, 11, 6), "AAA26DECFUT", 0, exchange="MCX"),
            _dbook("ZG0790", date(2026, 11, 3), "BBB26DECFUT", 10, exchange="MCX"),
        ])
        for sym, d, price in [
            ("AAA26DECFUT", date(2026, 11, 2), 100.0), ("AAA26DECFUT", date(2026, 11, 4), 110.0),
            ("AAA26DECFUT", date(2026, 11, 6), 120.0), ("BBB26DECFUT", date(2026, 11, 3), 50.0),
        ]:
            await _tradebook_row(
                rc_session_factory, account_masked="Z1####", symbol=sym,
                trade_date=d, exec_time=datetime(d.year, d.month, d.day, 9, 30, tzinfo=timezone.utc),
                price=price, trade_id=f"T-{sym}-{d}", symbol_root=sym[:3],
                instrument_type="future",
            )
        # Seed the Kite tradebook sync's own "synced through" marker so
        # this run's upper bound isn't capped below yesterday (2026-11-09)
        # -- see the "Tradebook-sync-lag safety" addition.
        await _seed_mtd_marker(rc_session_factory, "2026-11-09")
        cursor_store: dict = {}

        async def fake_set_string(key, value, **kw):
            cursor_store[key] = value

        def fake_get_string(key, default=""):
            return cursor_store.get(key, default)

        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", side_effect=fake_get_string), \
             patch("backend.shared.helpers.settings.set_string", side_effect=fake_set_string), \
             patch("backend.api.algo.entry_baseline_reconcile.DEFAULT_BATCH_SIZE", 1):
            stats1 = await tr.run_entry_baseline_reconciliation(batch_size=1)
            stats2 = await tr.run_entry_baseline_reconciliation(batch_size=1)
            stats3 = await tr.run_entry_baseline_reconciliation(batch_size=1)
            stats4 = await tr.run_entry_baseline_reconciliation(batch_size=1)

        rows = await _rows(rc_session_factory)
        symbols_captured = {(r.symbol, r.session_date) for r in rows}
        # All 4 real transitions across BOTH roots eventually reconciled --
        # root B ("BBB") is never starved by root A's longer backlog.
        assert ("BBB26DECFUT", date(2026, 11, 3)) in symbols_captured
        assert len(rows) == 4
        total_inserted = stats1["inserted"] + stats2["inserted"] + stats3["inserted"] + stats4["inserted"]
        assert total_inserted == 4


# ---------------------------------------------------------------------------
# FrameCapExceeded handling (defensive -- window size should never trip it)
# ---------------------------------------------------------------------------

class TestFrameCapExceededHandling:
    async def test_frame_cap_exceeded_leaves_cursor_unmoved(self, rc_session_factory):
        stats = {"transitions_considered": 0}
        budget = [80]
        with patch(
            "backend.api.algo.payoff_clip.reconstruct_position_timeline",
            new=AsyncMock(side_effect=pc.FrameCapExceeded(99)),
        ):
            async with rc_session_factory() as session:
                ok, safe_through = await tr._tr_process_window(
                    session, ["ZG0790"], "GOLD", date(2026, 11, 1), date(2026, 11, 25),
                    budget, stats, {},
                )
        assert ok is False
        assert safe_through is None


# ---------------------------------------------------------------------------
# End-to-end: a real missing transition gets reconciled through the full
# run_entry_baseline_reconciliation() entry point
# ---------------------------------------------------------------------------

class TestSyncedThroughBypassesStaleProcessCache:
    async def test_marker_is_read_directly_from_db_not_through_a_stale_get_string_cache(
        self, rc_session_factory,
    ):
        """Pins the cross-process cache-staleness fix: the marker is
        written by a SEPARATE OS subprocess (the Kite Console sync
        script), so `settings.get_string()`'s in-process `_CACHE` in
        `ramboq_api` can be frozen at a stale (or missing) value for
        the whole life of the process. A real `settings` row in the DB
        must be honoured even when `get_string` itself is patched to
        return a STALE/empty value for every key -- proving the read
        goes through a direct SELECT, never through that cache."""
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50, 125000.0),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0, 0.0),
        ])
        exec_ts = datetime(2026, 11, 4, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 11, 4), exec_time=exec_ts, price=125500.0,
            trade_id="T9", symbol_root="GOLD", instrument_type="future", buy=False, qty=50,
        )
        # Seed a REAL, FRESH marker row -- but patch get_string to return
        # the stale/empty "as if this process never reloaded its cache"
        # answer for EVERY key, simulating exactly the cross-process trap.
        await _seed_mtd_marker(rc_session_factory, "2026-11-09")
        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", return_value="STALE-OR-MISSING"), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()):
            stats = await tr.run_entry_baseline_reconciliation()
        assert stats["inserted"] == 1


class TestEndToEnd:
    async def test_missing_transition_is_reconciled_end_to_end(self, rc_session_factory):
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50, 125000.0),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0, 0.0),
        ])
        exec_ts = datetime(2026, 11, 4, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 11, 4), exec_time=exec_ts, price=125500.0,
            trade_id="T9", symbol_root="GOLD", instrument_type="future", buy=False, qty=50,
        )
        await _seed_mtd_marker(rc_session_factory, "2026-11-09")
        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()):
            stats = await tr.run_entry_baseline_reconciliation()

        assert stats["inserted"] == 1
        rows = await _rows(rc_session_factory)
        assert len(rows) == 1
        row = rows[0]
        assert row.account == "ZG0790"
        assert row.symbol == "GOLD26DECFUT"
        assert row.session_date == date(2026, 11, 4)
        assert row.side == "SELL"
        assert row.quantity == 50
        assert row.fill_price == 125500.0
        assert row.trade_id == "T9"
        assert row.algo_order_id is None
        assert row.reconcile_key == "ZG0790|GOLD26DECFUT|2026-11-04"

    async def test_missing_synced_through_marker_skips_the_whole_run(self, rc_session_factory):
        """No `kite_console_pnl_sync` marker yet (fresh deploy) -- this
        job must never guess an upper bound; it skips entirely rather
        than trusting potentially-unsynced tradebook data."""
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50, 125000.0),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0, 0.0),
        ])
        exec_ts = datetime(2026, 11, 4, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 11, 4), exec_time=exec_ts, price=125500.0,
            trade_id="T9", symbol_root="GOLD", instrument_type="future", buy=False, qty=50,
        )
        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()) as set_mock:
            stats = await tr.run_entry_baseline_reconciliation()
        assert stats["inserted"] == 0
        assert await _rows(rc_session_factory) == []
        set_mock.assert_not_awaited()

    async def test_synced_through_marker_caps_the_upper_bound(self, rc_session_factory):
        """A transition dated AFTER the sync's own 'synced through'
        marker must not be reconciled this run -- its own tradebook rows
        cannot yet be trusted to be complete, even though they happen to
        already be present in this test's fixture."""
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50, 125000.0),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0, 0.0),
        ])
        exec_ts = datetime(2026, 11, 4, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 11, 4), exec_time=exec_ts, price=125500.0,
            trade_id="T9", symbol_root="GOLD", instrument_type="future", buy=False, qty=50,
        )
        await _seed_mtd_marker(rc_session_factory, "2026-11-03")
        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", return_value=""), \
             patch("backend.shared.helpers.settings.set_string", new=AsyncMock()):
            stats = await tr.run_entry_baseline_reconciliation()
        assert stats["inserted"] == 0
        assert await _rows(rc_session_factory) == []

    async def test_second_run_does_not_duplicate_the_same_transition(self, rc_session_factory):
        await _seed(rc_session_factory, [
            _broker_account("ZG0790", "zerodha_kite"),
            _dbook("ZG0790", date(2026, 11, 2), "GOLD26DECFUT", 50, 125000.0),
            _dbook("ZG0790", date(2026, 11, 4), "GOLD26DECFUT", 0, 0.0),
        ])
        exec_ts = datetime(2026, 11, 4, 9, 30, tzinfo=timezone.utc)
        await _tradebook_row(
            rc_session_factory, account_masked="Z1####", symbol="GOLD26DECFUT",
            trade_date=date(2026, 11, 4), exec_time=exec_ts, price=125500.0,
            trade_id="T9", symbol_root="GOLD", instrument_type="future", buy=False, qty=50,
        )
        await _seed_mtd_marker(rc_session_factory, "2026-11-09")
        cursor_store = {}

        async def fake_set_string(key, value, **kw):
            cursor_store[key] = value

        def fake_get_string(key, default=""):
            return cursor_store.get(key, default)

        with _patch_async_session(rc_session_factory), \
             _registry_patch({"ZG0790": "Z1####"}), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                   return_value=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)), \
             patch("backend.shared.helpers.settings.get_string", side_effect=fake_get_string), \
             patch("backend.shared.helpers.settings.set_string", side_effect=fake_set_string):
            await tr.run_entry_baseline_reconciliation()
            stats2 = await tr.run_entry_baseline_reconciliation()

        assert stats2["inserted"] == 0
        assert len(await _rows(rc_session_factory)) == 1
