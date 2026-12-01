"""Tests for the Dhan derived-realized-P&L FIFO engine
(`backend.api.algo.pnl_history`'s "Dhan-only: realized P&L derived via
FIFO" section, 2026-11-30).

Mirrors `backend/tests/test_dhan_pnl_reconciliation.py`'s own SQLite
in-memory harness and real-roster `mask_account()` conventions for the
DB-adjacent tests; the FIFO engine itself (`_fifo_process_dhan_group`
and its two helpers) is pure and tested with zero DB access.

Scope covered here:
  - Contract-identity/metadata parsing helpers (`_dhan_security_key`,
    `_dhan_contract_expiry`'s `"1970-01-01"` sentinel,
    `_dhan_underlying_root`) against the REAL anomalous raw-row shapes
    confirmed live in prod on 2026-11-30 (`securityId="0"`, empty
    `symbol` column on every Dhan tradebook row).
  - The pure FIFO engine: open-then-close round trip, a short option
    expiring OTM with no closing trade, a short option expiring ITM
    with no closing trade, a position with no matching opening trade
    (daily_book seed available vs. excluded-and-logged), and multiple
    partial fills draining a lot in FIFO order.
  - `report_type='pnl_derived'` — never `'pnl'` — on every row this
    section writes, and that `get_accumulated_pnl()` /
    `nav._fetch_pnl_coverage()` structurally never see those rows
    (both hardcode `report_type == "pnl"`).
  - An end-to-end regression against the EXACT real raw-row shapes
    pulled from prod `broker_pnl_history` on 2026-11-30 (DH6847's
    INDIGO 4100/4300 PUT pair, DH3747's E2E Networks bonus credit).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import (
    JSON, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, text as _sqltext,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.algo import pnl_history as m
from backend.shared.helpers.utils import mask_account as _mask_account
from backend.shared.helpers.utils import register_accounts as _register_accounts

_register_accounts(["DH6847", "DH3747", "ZG0790"])
_DH6847_MASKED = _mask_account("DH6847")
_DH3747_MASKED = _mask_account("DH3747")


@pytest.fixture(autouse=True)
def _fresh_account_registry():
    """Same guard `test_dhan_pnl_reconciliation.py` already documents —
    another test module's own module-level `register_accounts()` call
    can run between collection and this file's own tests."""
    _register_accounts(["DH6847", "DH3747", "ZG0790"])
    yield


# ---------------------------------------------------------------------------
# Real raw-row fixtures — copied verbatim (field values) from a live prod
# read of `broker_pnl_history` on 2026-11-30 (see the task brief/report
# for the exact `psql` query). `securityId`/`isin`/`customSymbol`/
# `drvExpiryDate`/`drvOptionType`/`drvStrikePrice`/`exchangeTime` are the
# REAL values; nothing here is synthetic.
# ---------------------------------------------------------------------------

_REAL_INDIGO_4100_SELL = {
    "securityId": "126994", "isin": "", "instrument": "OPTSTK",
    "drvExpiryDate": "2026-06-30", "drvOptionType": "PUT", "drvStrikePrice": 4100.0,
    "customSymbol": "INDIGO 30 JUN 4100 PUT", "exchangeTime": "2026-06-08T09:18:02",
}
_REAL_INDIGO_4100_BUY = {**_REAL_INDIGO_4100_SELL, "exchangeTime": "2026-06-08T15:20:51"}
_REAL_INDIGO_4300_BUY = {
    "securityId": "127000", "isin": "", "instrument": "OPTSTK",
    "drvExpiryDate": "2026-06-30", "drvOptionType": "PUT", "drvStrikePrice": 4300.0,
    "customSymbol": "INDIGO 30 JUN 4300 PUT", "exchangeTime": "2026-06-08T09:16:16",
}
_REAL_INDIGO_4300_SELL = {**_REAL_INDIGO_4300_BUY, "exchangeTime": "2026-06-08T15:20:54"}
_REAL_E2E_BONUS_BUY = {
    "securityId": "0", "isin": "INE255Z01027", "instrument": "EQUITY",
    "drvExpiryDate": "1970-01-01", "drvOptionType": "NA", "drvStrikePrice": 0.0,
    "customSymbol": "E2E Networks", "exchangeTime": "2026-06-05T00:00:00",
}


# ---------------------------------------------------------------------------
# Pure parsing-helper tests
# ---------------------------------------------------------------------------

class TestDhanSecurityKey:
    def test_prefers_security_id(self):
        assert m._dhan_security_key(_REAL_INDIGO_4100_SELL) == "sec:126994"

    def test_security_id_zero_sentinel_falls_back_to_isin(self):
        # The real DH3747 E2E Networks bonus-credit row — securityId="0"
        # is a sentinel, not a real instrument id. Confirmed live.
        assert m._dhan_security_key(_REAL_E2E_BONUS_BUY) == "isin:INE255Z01027"

    def test_falls_back_to_custom_symbol_when_no_id_or_isin(self):
        raw = {"securityId": "0", "isin": "", "customSymbol": "SOME THING"}
        assert m._dhan_security_key(raw) == "csym:SOME THING"

    def test_unknown_when_nothing_resolves(self):
        assert m._dhan_security_key({}) == "unknown"


class TestDhanContractExpiry:
    def test_real_expiry_parses(self):
        assert m._dhan_contract_expiry(_REAL_INDIGO_4100_SELL) == date(2026, 6, 30)

    def test_1970_01_01_sentinel_is_no_expiry(self):
        # Confirmed live on every non-F&O Dhan row.
        assert m._dhan_contract_expiry(_REAL_E2E_BONUS_BUY) is None

    def test_missing_or_malformed_is_no_expiry(self):
        assert m._dhan_contract_expiry({}) is None
        assert m._dhan_contract_expiry({"drvExpiryDate": "not-a-date"}) is None


class TestDhanUnderlyingRoot:
    def test_option_custom_symbol_root(self):
        assert m._dhan_underlying_root("INDIGO 30 JUN 4100 PUT", True) == "INDIGO"

    def test_future_custom_symbol_root(self):
        assert m._dhan_underlying_root("CRUDEOIL 19 JAN FUT", True) == "CRUDEOIL"

    def test_equity_is_itself(self):
        assert m._dhan_underlying_root("E2E Networks", False) == "E2E NETWORKS"

    def test_unmatched_derivative_shape_is_none(self):
        assert m._dhan_underlying_root("garbled free text", True) is None

    def test_empty_is_none(self):
        assert m._dhan_underlying_root("", True) is None
        assert m._dhan_underlying_root(None, False) is None


class TestDhanInstrumentClassify:
    def test_option_future_equity(self):
        assert m._dhan_instrument_classify({"instrument": "OPTSTK"}) == "option"
        assert m._dhan_instrument_classify({"instrument": "FUTIDX"}) == "future"
        assert m._dhan_instrument_classify({"instrument": "EQUITY"}) == "equity"
        assert m._dhan_instrument_classify({}) == "equity"


class TestDhanExchangeTime:
    def test_parses_real_iso_timestamp(self):
        ts = m._dhan_exchange_time(_REAL_INDIGO_4100_SELL, date(2026, 6, 8))
        assert ts == datetime(2026, 6, 8, 9, 18, 2)

    def test_falls_back_to_trade_date_midnight(self):
        ts = m._dhan_exchange_time({}, date(2026, 6, 8))
        assert ts == datetime(2026, 6, 8, 0, 0, 0)

    def test_malformed_timestamp_falls_back(self):
        ts = m._dhan_exchange_time({"exchangeTime": "garbage"}, date(2026, 6, 8))
        assert ts == datetime(2026, 6, 8, 0, 0, 0)


# ---------------------------------------------------------------------------
# Pure FIFO engine tests — no DB access at all.
# ---------------------------------------------------------------------------

_OPTION_META = {
    "instrument_type": "option", "expiry": date(2026, 6, 30), "opt_type": "PUT",
    "strike": 4100.0, "custom_symbol": "X", "underlying_root": "X",
    "exchange": "NFO", "is_mcx": False, "resolved_symbol": None,
}
_EQUITY_META = {
    "instrument_type": "equity", "expiry": None, "opt_type": None, "strike": None,
    "custom_symbol": "X", "underlying_root": "X", "exchange": "NSE",
    "is_mcx": False, "resolved_symbol": None,
}


def _ev(side, qty, price, d):
    return {"side": side, "qty": qty, "price": price, "trade_date": d,
            "ts": datetime.combine(d, datetime.min.time())}


class TestFifoOpenCloseRoundTrip:
    def test_long_open_then_full_close_is_profit(self):
        events = [_ev("BUY", 100, 50.0, date(2026, 6, 1)),
                  _ev("SELL", 100, 60.0, date(2026, 6, 2))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_EQUITY_META, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        assert r.realized_pnl == pytest.approx(1000.0)
        assert r.gaps == []
        assert r.open_qty == 0.0

    def test_short_open_then_full_close_is_loss(self):
        # The real DH6847 INDIGO 4100 PUT leg: sell-to-open, then buy to
        # cover at a higher price = a loss.
        events = [_ev("SELL", 150, 32.3, date(2026, 6, 8)),
                  _ev("BUY", 150, 36.4, date(2026, 6, 8))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        assert r.realized_pnl == pytest.approx(-615.0)
        assert r.gaps == []


class TestFifoPartialFillsDrainedInOrder:
    def test_multiple_buys_partially_closed_fifo_order(self):
        # Two BUY lots at different prices, then two partial SELLs that
        # must drain the OLDEST lot first (FIFO).
        events = [
            _ev("BUY", 50, 10.0, date(2026, 6, 1)),
            _ev("BUY", 50, 20.0, date(2026, 6, 2)),
            _ev("SELL", 60, 30.0, date(2026, 6, 3)),
        ]
        r = m._fifo_process_dhan_group(
            events, group_meta=_EQUITY_META, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        # 50 units of the first (10.0) lot close fully: 50*(30-10)=1000
        # 10 units of the second (20.0) lot close: 10*(30-20)=100
        assert r.realized_pnl == pytest.approx(1100.0)
        assert r.open_qty == pytest.approx(40.0)
        assert r.open_avg_cost == pytest.approx(20.0)
        trade_closes = [e for e in r.realized_events if e["event_type"] == "trade_close"]
        assert len(trade_closes) == 2
        assert trade_closes[0]["qty"] == pytest.approx(50.0)
        assert trade_closes[1]["qty"] == pytest.approx(10.0)


class TestFifoExpiryOtmNoClosingTrade:
    def test_short_put_expires_otm_full_premium_is_profit(self):
        # Short a PUT (sell-to-open), it is never closed, and expires
        # with spot ABOVE strike (OTM for a put) -> settles at 0 ->
        # the short's full premium captured is the realized profit.
        events = [_ev("SELL", 100, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=5000.0,  # strike 4100 PUT, spot way above -> OTM
        )
        assert r.open_qty == 0.0
        assert r.realized_pnl == pytest.approx(2500.0)  # 100 * (0 - (-25.0))... see below
        settle_events = [e for e in r.realized_events if e["event_type"] == "expiry_otm"]
        assert len(settle_events) == 1
        assert r.gaps == []

    def test_long_call_expires_otm_full_premium_is_loss(self):
        meta = dict(_OPTION_META, opt_type="CALL", strike=100.0)
        events = [_ev("BUY", 10, 5.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=meta, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=50.0,  # spot well below strike -> OTM call
        )
        assert r.realized_pnl == pytest.approx(-50.0)  # 10 * (0 - 5.0)
        assert [e["event_type"] for e in r.realized_events] == ["expiry_otm"]


class TestFifoExpiryItmNoClosingTrade:
    def test_short_put_expires_itm_is_a_real_loss(self):
        # Short the 4100 PUT, never closed, spot settles BELOW strike
        # (ITM for a put) -> the short owes the intrinsic value.
        events = [_ev("SELL", 100, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=4000.0,  # strike 4100, spot 4000 -> intrinsic 100
        )
        # intrinsic = strike-spot = 100; short pnl = qty*(entry_price - settle) = 100*(25-100) = -7500
        assert r.realized_pnl == pytest.approx(-7500.0)
        assert [e["event_type"] for e in r.realized_events] == ["expiry_itm"]
        assert r.gaps == []

    def test_long_call_expires_itm_is_a_real_profit(self):
        meta = dict(_OPTION_META, opt_type="CALL", strike=100.0)
        events = [_ev("BUY", 10, 5.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=meta, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=130.0,  # intrinsic = 30
        )
        assert r.realized_pnl == pytest.approx(250.0)  # 10 * (30 - 5)
        assert [e["event_type"] for e in r.realized_events] == ["expiry_itm"]


class TestFifoExpiryUnresolvedSpotIsExcludedNotGuessed:
    def test_unresolved_spot_logs_gap_and_excludes(self):
        events = [_ev("SELL", 100, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=None,
        )
        assert r.realized_pnl == pytest.approx(0.0)
        assert r.open_qty == pytest.approx(-100.0)
        assert len(r.gaps) == 1
        assert "settlement/close price" in r.gaps[0]["reason"]

    def test_mcx_option_is_excluded_not_intrinsic_settled(self):
        meta = dict(_OPTION_META, is_mcx=True, exchange="MCX")
        events = [_ev("SELL", 10, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=meta, as_of=date(2026, 7, 1),
            seed=None, spot_lookup_value=4000.0,  # even though spot IS known
        )
        assert r.realized_pnl == pytest.approx(0.0)
        assert len(r.gaps) == 1
        assert "devolves into a future" in r.gaps[0]["reason"]

    def test_not_yet_expired_lot_is_left_open_no_settlement(self):
        events = [_ev("SELL", 100, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 6, 15),  # before expiry
            seed=None, spot_lookup_value=4000.0,
        )
        assert r.realized_pnl == pytest.approx(0.0)
        assert r.gaps == []
        assert r.open_qty == pytest.approx(-100.0)


class TestFifoMissingOpeningInventory:
    def test_equity_sell_with_no_prior_lot_and_no_seed_is_excluded(self):
        events = [_ev("SELL", 50, 100.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_EQUITY_META, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        assert r.realized_pnl == pytest.approx(0.0)
        assert r.open_qty == pytest.approx(0.0)
        assert len(r.gaps) == 1
        assert "insufficient opening inventory" in r.gaps[0]["reason"]
        assert r.gaps[0]["qty_uncovered"] == pytest.approx(50.0)

    def test_equity_sell_covered_by_seed_realizes_correctly(self):
        # Same SELL as above, but now a daily_book-derived seed covers it
        # — the real pre-window opening lot, never a guess.
        events = [_ev("SELL", 50, 100.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_EQUITY_META, as_of=date(2026, 11, 30),
            seed={"qty": 50.0, "price": 60.0}, spot_lookup_value=None,
        )
        assert r.realized_pnl == pytest.approx(2000.0)  # 50*(100-60)
        assert r.gaps == []
        assert r.open_qty == pytest.approx(0.0)

    def test_seed_partially_covers_shortfall_remainder_excluded(self):
        events = [_ev("SELL", 50, 100.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_EQUITY_META, as_of=date(2026, 11, 30),
            seed={"qty": 20.0, "price": 60.0}, spot_lookup_value=None,
        )
        # 20 units covered: 20*(100-60)=800. Remaining 30 units uncovered -> excluded.
        assert r.realized_pnl == pytest.approx(800.0)
        assert len(r.gaps) == 1
        assert r.gaps[0]["qty_uncovered"] == pytest.approx(30.0)

    def test_fo_sell_with_no_prior_lot_is_sell_to_open_not_a_gap(self):
        events = [_ev("SELL", 100, 25.0, date(2026, 6, 1))]
        r = m._fifo_process_dhan_group(
            events, group_meta=_OPTION_META, as_of=date(2026, 6, 2),
            seed=None, spot_lookup_value=None,
        )
        assert r.gaps == []
        assert r.open_qty == pytest.approx(-100.0)


# ---------------------------------------------------------------------------
# End-to-end regression against the REAL raw-row shapes from prod.
# ---------------------------------------------------------------------------

class TestEndToEndAgainstRealLiveRowShapes:
    def _rows(self):
        def wrap(account, exchange, side, qty, price, trade_date, dhan_raw):
            value = qty * price
            raw_row = {
                "price": price, "symbol": "", "exchange": exchange,
                "order_id": "1", "quantity": qty, "trade_id": "",
                "trade_date": trade_date.isoformat(), "trade_type": side,
                "_dhan_raw": dhan_raw,
            }
            return {
                "account": account, "exchange": exchange, "symbol": "",
                "trade_date": trade_date,
                "buy_qty": qty if side == "BUY" else None,
                "sell_qty": qty if side == "SELL" else None,
                "buy_value": value if side == "BUY" else None,
                "sell_value": value if side == "SELL" else None,
                "raw_row": raw_row,
            }

        d = date(2026, 6, 8)
        return [
            wrap(_DH6847_MASKED, "NFO", "SELL", 150, 32.3, d, _REAL_INDIGO_4100_SELL),
            wrap(_DH6847_MASKED, "NFO", "BUY", 150, 36.4, d, _REAL_INDIGO_4100_BUY),
            wrap(_DH6847_MASKED, "NFO", "BUY", 150, 78.9, d, _REAL_INDIGO_4300_BUY),
            wrap(_DH6847_MASKED, "NFO", "SELL", 150, 84.65, d, _REAL_INDIGO_4300_SELL),
            wrap(_DH3747_MASKED, "NSE", "BUY", 81, 0.0, date(2026, 6, 5), _REAL_E2E_BONUS_BUY),
        ]

    def test_grouping_and_fifo_matches_hand_checked_totals(self):
        groups = m._dhan_group_tradebook_rows(self._rows())
        # 3 groups: DH6847 x2 (INDIGO 4100 PUT, INDIGO 4300 PUT), DH3747 x1 (E2E).
        assert len(groups) == 3

        by_account: dict[str, float] = {}
        all_gaps: list = []
        for (acct, gkey), bucket in groups.items():
            meta = dict(bucket["meta"])
            meta["resolved_symbol"] = bucket["resolved_symbol"]
            result = m._fifo_process_dhan_group(
                bucket["events"], group_meta=meta, as_of=date(2026, 11, 30),
                seed=None, spot_lookup_value=None,
            )
            by_account[acct] = by_account.get(acct, 0.0) + result.realized_pnl
            all_gaps.extend(result.gaps)

        assert by_account[_DH6847_MASKED] == pytest.approx(247.5)
        assert by_account.get(_DH3747_MASKED, 0.0) == pytest.approx(0.0)
        # Confirmed live, 2026-11-30: neither gap class is exercised by the
        # real dataset today (every F&O leg closed via a real same-day
        # trade; every equity leg is an open-only BUY with no SELL).
        assert all_gaps == []

    def test_e2e_group_key_is_isin_not_security_id_zero(self):
        groups = m._dhan_group_tradebook_rows(self._rows())
        e2e_keys = [gkey for (acct, gkey) in groups if acct == _DH3747_MASKED]
        assert e2e_keys == ["isin:INE255Z01027"]


# ---------------------------------------------------------------------------
# `build_dedup_key` / `build_pnl_derived_sync_row` — report_type literal.
# ---------------------------------------------------------------------------

class TestPnlDerivedRowShape:
    def test_dedup_key_is_the_group_key(self):
        assert m.build_dedup_key("pnl_derived", row={"group_key": "sec:126994"}) == "sec:126994"

    def test_build_row_report_type_is_pnl_derived_never_pnl(self):
        group = {
            "group_key": "sec:126994", "segment": "derivatives", "exchange": "NFO",
            "instrument_type": "option", "underlying_root": "INDIGO",
            "expiry": date(2026, 6, 30), "realized_pnl": -615.0, "event_count": 2,
            "open_qty": 0.0, "gaps": [], "display_symbol": "INDIGO 30 JUN 4100 PUT",
        }
        row = m.build_pnl_derived_sync_row(_DH6847_MASKED, group)
        assert row["report_type"] == "pnl_derived"
        assert row["report_type"] != "pnl"
        assert row["broker"] == "dhan"
        assert row["account"] == _DH6847_MASKED
        assert row["dedup_key"] == "sec:126994"
        assert row["realized_pnl"] == pytest.approx(-615.0)
        assert row["raw_row"]["method"] == "fifo_derived_v1"


# ---------------------------------------------------------------------------
# SQLite in-memory harness — mirrors test_dhan_pnl_reconciliation.py's own
# `dhan_recon_engine`/`dhan_recon_session_factory` fixtures verbatim.
# ---------------------------------------------------------------------------

_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest_asyncio.fixture
async def derived_engine():
    meta = MetaData()
    Table(
        "broker_pnl_history", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("broker", String(16), nullable=False, server_default="kite"),
        Column("account", String(16), nullable=False),
        Column("segment", String(16), nullable=False),
        Column("report_type", String(16), nullable=False),
        Column("dedup_key", String(256), nullable=False),
        Column("symbol", String(64), nullable=True),
        Column("exchange", String(16), nullable=True),
        Column("instrument_type", String(16), nullable=True),
        Column("symbol_root", String(64), nullable=True),
        Column("expiry", Date, nullable=True),
        Column("trade_date", Date, nullable=True),
        Column("trade_id", String(64), nullable=True),
        Column("order_id", String(64), nullable=True),
        Column("pull_range_start", Date, nullable=True),
        Column("pull_range_end", Date, nullable=True),
        Column("buy_qty", Numeric, nullable=True),
        Column("sell_qty", Numeric, nullable=True),
        Column("buy_value", Numeric, nullable=True),
        Column("sell_value", Numeric, nullable=True),
        Column("realized_pnl", Numeric, nullable=True),
        Column("raw_row", JSON, nullable=False, default=dict),
        Column("synced_at", DateTime(timezone=True)),
        Column("updated_at", DateTime(timezone=True)),
        UniqueConstraint("account", "report_type", "dedup_key",
                          name="uq_broker_pnl_history_account_type_key"),
    )
    Table(
        "daily_book", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("date", Date, nullable=False),
        Column("account", String(32), nullable=False),
        Column("segment", String(16), nullable=False),
        Column("kind", String(16), nullable=False),
        Column("symbol", String(64), nullable=False),
        Column("exchange", String(16), nullable=True),
        Column("qty", Integer, nullable=False, default=0),
        Column("avg_cost", Numeric, nullable=True),
        Column("captured_at", DateTime(timezone=True), nullable=False),
        UniqueConstraint("date", "account", "kind", "symbol",
                          name="uq_daily_book_day_acct_kind_sym"),
    )
    engine = create_async_engine(_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def derived_session_factory(derived_engine, monkeypatch):
    factory = async_sessionmaker(derived_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("backend.api.database.async_session", factory)
    return factory


_PNL_DERIVED_INSERT_SQL = _sqltext("""
    INSERT INTO broker_pnl_history
        (broker, account, segment, report_type, dedup_key, symbol, exchange,
         instrument_type, symbol_root, expiry, realized_pnl, raw_row, updated_at)
    VALUES
        (:broker, :account, :segment, :report_type, :dedup_key, :symbol, :exchange,
         :instrument_type, :symbol_root, :expiry, :realized_pnl, :raw_row, :updated_at)
""")

_PNL_INSERT_SQL = _sqltext("""
    INSERT INTO broker_pnl_history
        (broker, account, segment, report_type, dedup_key, symbol, exchange,
         instrument_type, symbol_root, expiry, pull_range_start, pull_range_end,
         realized_pnl, raw_row, updated_at)
    VALUES
        (:broker, :account, :segment, :report_type, :dedup_key, :symbol, :exchange,
         :instrument_type, :symbol_root, :expiry, :pull_range_start, :pull_range_end,
         :realized_pnl, :raw_row, :updated_at)
""")

_DAILY_BOOK_INSERT_SQL = _sqltext("""
    INSERT INTO daily_book
        (date, account, segment, kind, symbol, exchange, qty, avg_cost, captured_at)
    VALUES
        (:date, :account, :segment, :kind, :symbol, :exchange, :qty, :avg_cost, :captured_at)
""")


async def _insert_pnl_derived(session, **overrides):
    defaults = dict(
        broker="dhan", account=_DH6847_MASKED, segment="derivatives",
        report_type="pnl_derived", dedup_key="sec:126994", symbol="X",
        exchange="NFO", instrument_type="option", symbol_root="INDIGO",
        expiry=date(2026, 6, 30), realized_pnl=-615.0, raw_row=json.dumps({}),
        updated_at=datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    await session.execute(_PNL_DERIVED_INSERT_SQL, defaults)


async def _insert_real_pnl(session, **overrides):
    defaults = dict(
        broker="kite", account="ZG0790", segment="derivatives",
        report_type="pnl", dedup_key="K1", symbol="X", exchange="NFO",
        instrument_type="option", symbol_root="X", expiry=None,
        pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
        realized_pnl=100.0, raw_row=json.dumps({}),
        updated_at=datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    await session.execute(_PNL_INSERT_SQL, defaults)


class TestPnlDerivedNeverLeaksIntoCoverage:
    """Gap #3 — a `pnl_derived` row must be structurally invisible to
    `get_accumulated_pnl()` and `nav._fetch_pnl_coverage()`, both of
    which hardcode `report_type == "pnl"`."""

    @pytest.mark.asyncio
    async def test_get_accumulated_pnl_ignores_pnl_derived_rows(self, derived_session_factory):
        async with derived_session_factory() as session:
            await _insert_pnl_derived(session)
            await session.commit()

        result = await m.get_accumulated_pnl(use_local_session=True)
        assert result["groups"] == {}
        assert result["overall_total"] == 0.0

    @pytest.mark.asyncio
    async def test_get_accumulated_pnl_sees_real_pnl_rows_unaffected(self, derived_session_factory):
        async with derived_session_factory() as session:
            await _insert_pnl_derived(session)  # must NOT contribute
            await _insert_real_pnl(session)     # must be the ONLY contributor
            await session.commit()

        result = await m.get_accumulated_pnl(use_local_session=True)
        assert result["overall_total"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_nav_fetch_pnl_coverage_unaffected_by_pnl_derived_rows(self, derived_session_factory):
        from backend.api.algo import nav as nav_mod

        async with derived_session_factory() as session:
            await _insert_pnl_derived(session)
            await session.commit()

        cumulative, latest_end = await nav_mod._fetch_pnl_coverage()
        # Confirmed-absent coverage ({}, not None) — same as if the Dhan
        # account had zero broker_pnl_history rows at all. A pnl_derived
        # row must never make an account look "covered".
        assert cumulative == {}
        assert latest_end == {}


class TestWriteDhanDerivedPnlRows:
    @pytest.mark.asyncio
    async def test_writes_only_pnl_derived_rows(self, derived_session_factory):
        groups = [
            {"account": _DH6847_MASKED, "group_key": "sec:126994", "segment": "derivatives",
             "exchange": "NFO", "instrument_type": "option", "underlying_root": "INDIGO",
             "expiry": date(2026, 6, 30), "realized_pnl": -615.0, "event_count": 2,
             "open_qty": 0.0, "gaps": [], "display_symbol": "INDIGO 30 JUN 4100 PUT"},
            {"account": _DH6847_MASKED, "group_key": "sec:127000", "segment": "derivatives",
             "exchange": "NFO", "instrument_type": "option", "underlying_root": "INDIGO",
             "expiry": date(2026, 6, 30), "realized_pnl": 862.5, "event_count": 2,
             "open_qty": 0.0, "gaps": [], "display_symbol": "INDIGO 30 JUN 4300 PUT"},
        ]
        async with derived_session_factory() as session:
            n = await m.write_dhan_derived_pnl_rows(session, _DH6847_MASKED, groups)
        assert n == 2

        from sqlalchemy import select, text as _t
        async with derived_session_factory() as session:
            rows = (await session.execute(_t("SELECT report_type, realized_pnl FROM broker_pnl_history"))).all()
        assert len(rows) == 2
        assert {r[0] for r in rows} == {"pnl_derived"}
        total = sum(float(r[1]) for r in rows)
        assert total == pytest.approx(247.5)

    @pytest.mark.asyncio
    async def test_rerun_replaces_rather_than_accumulates(self, derived_session_factory):
        group_v1 = [{"account": _DH6847_MASKED, "group_key": "sec:126994", "segment": "derivatives",
                      "exchange": "NFO", "instrument_type": "option", "underlying_root": "INDIGO",
                      "expiry": date(2026, 6, 30), "realized_pnl": -615.0, "event_count": 2,
                      "open_qty": 0.0, "gaps": [], "display_symbol": "X"}]
        async with derived_session_factory() as session:
            await m.write_dhan_derived_pnl_rows(session, _DH6847_MASKED, group_v1)

        # Recompute after a corrected/late-posted trade changes the figure.
        group_v2 = [{"account": _DH6847_MASKED, "group_key": "sec:126994", "segment": "derivatives",
                      "exchange": "NFO", "instrument_type": "option", "underlying_root": "INDIGO",
                      "expiry": date(2026, 6, 30), "realized_pnl": -500.0, "event_count": 3,
                      "open_qty": 0.0, "gaps": [], "display_symbol": "X"}]
        async with derived_session_factory() as session:
            await m.write_dhan_derived_pnl_rows(session, _DH6847_MASKED, group_v2)

        from sqlalchemy import text as _t
        async with derived_session_factory() as session:
            rows = (await session.execute(_t("SELECT realized_pnl FROM broker_pnl_history"))).all()
        assert len(rows) == 1
        assert float(rows[0][0]) == pytest.approx(-500.0)

    @pytest.mark.asyncio
    async def test_never_touches_another_accounts_rows(self, derived_session_factory):
        async with derived_session_factory() as session:
            await _insert_pnl_derived(session, account=_DH3747_MASKED, dedup_key="sec:999")
            await session.commit()

        async with derived_session_factory() as session:
            await m.write_dhan_derived_pnl_rows(session, _DH6847_MASKED, [])

        from sqlalchemy import text as _t
        async with derived_session_factory() as session:
            rows = (await session.execute(_t("SELECT account FROM broker_pnl_history"))).all()
        assert [r[0] for r in rows] == [_DH3747_MASKED]


class TestDefaultOpeningLotLookup:
    @pytest.mark.asyncio
    async def test_resolves_earliest_daily_book_row_before_first_trade_date(self, derived_session_factory):
        async with derived_session_factory() as session:
            await session.execute(_DAILY_BOOK_INSERT_SQL, dict(
                date=date(2026, 5, 26), account="DH3747", segment="equity",
                kind="holdings", symbol="E2E", exchange="NSE", qty=9,
                avg_cost=2737.2222, captured_at=datetime(2026, 5, 26, 9, 0, tzinfo=timezone.utc),
            ))
            await session.execute(_DAILY_BOOK_INSERT_SQL, dict(
                date=date(2026, 6, 6), account="DH3747", segment="equity",
                kind="holdings", symbol="E2E", exchange="NSE", qty=90,
                avg_cost=273.7222, captured_at=datetime(2026, 6, 6, 9, 0, tzinfo=timezone.utc),
            ))
            await session.commit()

        # The group's first real tradebook event was 2026-06-05 (E2E's
        # bonus credit) — strictly AFTER the 05-26 row, so it must seed
        # from the 05-26 row (qty=9), never the 06-06 row (which already
        # includes the 06-05 trade and would double-count it).
        meta = {"resolved_symbol": "E2E"}
        seed = await m._dhan_default_opening_lot_lookup("DH3747", meta, date(2026, 6, 5))
        assert seed == {"qty": 9.0, "price": pytest.approx(2737.2222)}

    @pytest.mark.asyncio
    async def test_same_day_daily_book_row_never_seeds_a_double_count(self, derived_session_factory):
        # Real-data-shaped case (HFCL, DH6847): the FIRST daily_book
        # positions row for a symbol can share the EXACT same date as
        # the first tradebook BUY — that row already reflects that
        # trade, so it must never be used as a PRE-window seed for an
        # event dated on or after it.
        async with derived_session_factory() as session:
            await session.execute(_DAILY_BOOK_INSERT_SQL, dict(
                date=date(2026, 6, 18), account="DH6847", segment="equity",
                kind="positions", symbol="HFCL", exchange="NSE", qty=30,
                avg_cost=196.58, captured_at=datetime(2026, 6, 18, 9, 0, tzinfo=timezone.utc),
            ))
            await session.commit()

        meta = {"resolved_symbol": "HFCL"}
        seed = await m._dhan_default_opening_lot_lookup("DH6847", meta, date(2026, 6, 18))
        assert seed is None

    @pytest.mark.asyncio
    async def test_unresolved_symbol_returns_none_without_querying(self, derived_session_factory):
        # No daily_book rows inserted at all — confirms this short-circuits
        # cleanly rather than raising on an empty table.
        meta = {"resolved_symbol": None}
        seed = await m._dhan_default_opening_lot_lookup("DH3747", meta, date(2026, 6, 5))
        assert seed is None

    @pytest.mark.asyncio
    async def test_no_matching_daily_book_row_returns_none(self, derived_session_factory):
        meta = {"resolved_symbol": "NEVER_HELD"}
        seed = await m._dhan_default_opening_lot_lookup("DH3747", meta, date(2026, 6, 5))
        assert seed is None

    @pytest.mark.asyncio
    async def test_no_before_date_bound_accepted_for_non_orchestration_callers(self, derived_session_factory):
        async with derived_session_factory() as session:
            await session.execute(_DAILY_BOOK_INSERT_SQL, dict(
                date=date(2026, 5, 26), account="DH3747", segment="equity",
                kind="holdings", symbol="E2E", exchange="NSE", qty=9,
                avg_cost=2737.2222, captured_at=datetime(2026, 5, 26, 9, 0, tzinfo=timezone.utc),
            ))
            await session.commit()
        meta = {"resolved_symbol": "E2E"}
        seed = await m._dhan_default_opening_lot_lookup("DH3747", meta)  # before_date omitted
        assert seed == {"qty": 9.0, "price": pytest.approx(2737.2222)}


class TestFifoIntradayEquityShortIsNotAGap:
    def test_intraday_sell_then_buy_cover_realizes_normally_no_gap(self):
        meta = dict(_EQUITY_META)
        events = [
            {"side": "SELL", "qty": 100, "price": 50.0, "trade_date": date(2026, 6, 1),
             "ts": datetime(2026, 6, 1, 9, 30), "product_type": "INTRADAY"},
            {"side": "BUY", "qty": 100, "price": 45.0, "trade_date": date(2026, 6, 1),
             "ts": datetime(2026, 6, 1, 15, 0), "product_type": "INTRADAY"},
        ]
        r = m._fifo_process_dhan_group(
            events, group_meta=meta, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        assert r.gaps == []  # NOT flagged as insufficient-inventory
        assert r.realized_pnl == pytest.approx(500.0)  # 100*(50-45)
        assert r.open_qty == 0.0

    def test_non_intraday_cnc_sell_with_no_lot_is_still_a_gap(self):
        meta = dict(_EQUITY_META)
        events = [
            {"side": "SELL", "qty": 100, "price": 50.0, "trade_date": date(2026, 6, 1),
             "ts": datetime(2026, 6, 1, 9, 30), "product_type": "CNC"},
        ]
        r = m._fifo_process_dhan_group(
            events, group_meta=meta, as_of=date(2026, 11, 30),
            seed=None, spot_lookup_value=None,
        )
        assert len(r.gaps) == 1
        assert "insufficient opening inventory" in r.gaps[0]["reason"]


class TestAccountFilterUsesFreshlyRegisteredMask:
    @pytest.mark.asyncio
    async def test_fresh_process_narrow_registry_still_resolves_real_mask(
        self, derived_session_factory, monkeypatch,
    ):
        # Simulate a FRESH process where the registry currently holds
        # only DH6847 alone — collision-free, so it masks to "DH####",
        # NOT the real "D2####" these rows use once DH3747 is also
        # registered (confirmed: `mask_account()`'s ordinal
        # disambiguation only kicks in once a real prefix collision
        # exists in the registered roster).
        _register_accounts(["DH6847"])
        assert _mask_account("DH6847") == "DH####"

        async def fake_mask_map():
            # Mirrors what the REAL `_dhan_account_mask_map()` does:
            # registers the FULL active roster, then builds the map.
            _register_accounts(["DH6847", "DH3747"])
            return {_mask_account("DH6847"): "DH6847", _mask_account("DH3747"): "DH3747"}

        monkeypatch.setattr(m, "_dhan_account_mask_map", fake_mask_map)

        async with derived_session_factory() as session:
            await session.execute(_sqltext("""
                INSERT INTO broker_pnl_history
                    (broker, account, segment, report_type, dedup_key, symbol, exchange,
                     instrument_type, symbol_root, expiry, trade_date, trade_id, order_id,
                     buy_qty, sell_qty, buy_value, sell_value, raw_row, updated_at)
                VALUES
                    (:broker, :account, :segment, :report_type, :dedup_key, :symbol, :exchange,
                     :instrument_type, :symbol_root, :expiry, :trade_date, :trade_id, :order_id,
                     :buy_qty, :sell_qty, :buy_value, :sell_value, :raw_row, :updated_at)
            """), dict(
                broker="dhan", account=_DH6847_MASKED, segment="derivatives",
                report_type="tradebook", dedup_key="NFO:1:t1", symbol="", exchange="NFO",
                instrument_type="equity", symbol_root="", expiry=None,
                trade_date=date(2026, 6, 8), trade_id="t1", order_id="1",
                buy_qty=None, sell_qty=150, buy_value=None, sell_value=150 * 32.3,
                raw_row=json.dumps({"_dhan_raw": _REAL_INDIGO_4100_SELL}),
                updated_at=datetime(2026, 6, 8, 10, 0, tzinfo=timezone.utc),
            ))
            await session.commit()

        result = await m.derive_dhan_realized_pnl_from_tradebook(
            account="DH6847",
            opening_lot_lookup=AsyncMock(return_value=None),
            spot_lookup=AsyncMock(return_value=None),
        )
        # Found under the CORRECT, freshly re-registered mask — proving
        # the full roster is re-registered BEFORE `mask_account(account)`
        # is used to build the query filter, not after.
        assert _DH6847_MASKED in result["by_account"]
        assert len(result["groups"]) == 1


class TestDefaultSpotLookup:
    @pytest.mark.asyncio
    async def test_resolves_close_price_on_expiry_date(self, monkeypatch):
        async def fake_get_or_fetch_daily(symbol, exchange, from_d, to_d, db_only=False):
            assert db_only is True  # never a live broker call
            return [{"date": "2026-06-30", "open": 1.0, "high": 1.0, "low": 1.0,
                      "close": 4050.0, "volume": 0}]

        monkeypatch.setattr(
            "backend.api.persistence.ohlcv_store.get_or_fetch_daily",
            fake_get_or_fetch_daily,
        )
        meta = {"underlying_root": "INDIGO", "expiry": date(2026, 6, 30), "exchange": "NFO"}
        spot = await m._dhan_default_spot_lookup(meta)
        assert spot == pytest.approx(4050.0)

    @pytest.mark.asyncio
    async def test_missing_bar_returns_none(self, monkeypatch):
        async def fake_get_or_fetch_daily(symbol, exchange, from_d, to_d, db_only=False):
            return []

        monkeypatch.setattr(
            "backend.api.persistence.ohlcv_store.get_or_fetch_daily",
            fake_get_or_fetch_daily,
        )
        meta = {"underlying_root": "INDIGO", "expiry": date(2026, 6, 30), "exchange": "NFO"}
        assert await m._dhan_default_spot_lookup(meta) is None

    @pytest.mark.asyncio
    async def test_unresolved_root_returns_none_without_calling_store(self, monkeypatch):
        called = AsyncMock()
        monkeypatch.setattr("backend.api.persistence.ohlcv_store.get_or_fetch_daily", called)
        meta = {"underlying_root": None, "expiry": date(2026, 6, 30), "exchange": "NFO"}
        assert await m._dhan_default_spot_lookup(meta) is None
        called.assert_not_called()


class TestDeriveDhanRealizedPnlFromTradebookOrchestration:
    """Exercises the top-level async orchestration against the real
    row shapes, with injected (non-DB) lookup stubs — confirms the
    function never writes anything and returns the expected totals."""

    @pytest_asyncio.fixture
    async def _seeded(self, derived_session_factory):
        async def insert_trade(session, **overrides):
            defaults = dict(
                broker="dhan", account=_DH6847_MASKED, segment="derivatives",
                report_type="tradebook", symbol="", exchange="NFO",
                instrument_type="equity", symbol_root="", expiry=None,
                trade_date=date(2026, 6, 8), trade_id="", order_id="1",
                buy_qty=None, sell_qty=None, buy_value=None, sell_value=None,
                raw_row=json.dumps({}), updated_at=datetime(2026, 6, 8, 10, 0, tzinfo=timezone.utc),
            )
            defaults.update(overrides)
            await session.execute(_sqltext("""
                INSERT INTO broker_pnl_history
                    (broker, account, segment, report_type, dedup_key, symbol, exchange,
                     instrument_type, symbol_root, expiry, trade_date, trade_id, order_id,
                     buy_qty, sell_qty, buy_value, sell_value, raw_row, updated_at)
                VALUES
                    (:broker, :account, :segment, :report_type, :dedup_key, :symbol, :exchange,
                     :instrument_type, :symbol_root, :expiry, :trade_date, :trade_id, :order_id,
                     :buy_qty, :sell_qty, :buy_value, :sell_value, :raw_row, :updated_at)
            """), {**defaults, "dedup_key": defaults.get("dedup_key", f"K{overrides.get('trade_id','1')}")})

        async with derived_session_factory() as session:
            await insert_trade(
                session, trade_id="t1", dedup_key="NFO:1:t1", sell_qty=150, sell_value=150 * 32.3,
                raw_row=json.dumps({"_dhan_raw": _REAL_INDIGO_4100_SELL}),
            )
            await insert_trade(
                session, trade_id="t2", dedup_key="NFO:1:t2", buy_qty=150, buy_value=150 * 36.4,
                raw_row=json.dumps({"_dhan_raw": _REAL_INDIGO_4100_BUY}),
            )
            await session.commit()
        return derived_session_factory

    @pytest.mark.asyncio
    async def test_orchestration_returns_expected_total_and_no_writes(self, _seeded, monkeypatch):
        async def fake_mask_map():
            return {_DH6847_MASKED: "DH6847", _DH3747_MASKED: "DH3747"}
        monkeypatch.setattr(m, "_dhan_account_mask_map", fake_mask_map)

        result = await m.derive_dhan_realized_pnl_from_tradebook(
            account="DH6847", as_of=date(2026, 11, 30),
            opening_lot_lookup=AsyncMock(return_value=None),
            spot_lookup=AsyncMock(return_value=None),
        )
        assert result["by_account"][_DH6847_MASKED] == pytest.approx(-615.0)
        assert result["gaps"] == []

        from sqlalchemy import text as _t
        async with _seeded() as session:
            rows = (await session.execute(
                _t("SELECT COUNT(*) FROM broker_pnl_history WHERE report_type='pnl_derived'")
            )).scalar()
        assert rows == 0
