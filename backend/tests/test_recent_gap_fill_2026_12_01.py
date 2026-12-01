"""Gap-fill tests for changed logic in the last-5-day window (2026-11-26 on).

Each class targets one branch that coverage showed as never executed while
the enclosing feature was otherwise tested. Everything here is pure logic or
uses a monkeypatched session, so no broker and no live database is touched.

Covered:
  - pnl_history: Dhan expiry settlement for FUTURES (the non-option branch)
    and the ITM/OTM option classification.
  - agent_engine: expiry risk-alert enrichment header label for a slug other
    than the two known risk agents.
  - grammar: theoretical-loss guards that must never raise and must return
    the documented "unavailable" values.
  - derivatives: MCX option-to-future resolver with a date (not string)
    expiry, and a root with no listed futures (fail-closed None).
  - daily_snapshot: `_upsert_rows` stamps every row with the explicit
    `captured_at` (expiry-devolve backfill invariant) or with now().
  - snapshot_gate: `is_segment_pending_open` returns False when the segment
    has no resolvable open time.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.api.algo import pnl_history as ph
from backend.api.algo.derivatives import resolve_mcx_option_underlying_future
from backend.api.algo.grammar import (
    _theo_safe_qty,
    _underlying_theo_legs_since_baseline_and_entry,
)


# ---------------------------------------------------------------------------
# pnl_history — Dhan implicit expiry settlement
# ---------------------------------------------------------------------------

def _meta(**kw) -> dict:
    base = {
        "expiry": date(2026, 11, 26), "is_mcx": False,
        "instrument_type": "future", "strike": None, "opt_type": None,
    }
    base.update(kw)
    return base


class TestDhanExpirySettlement:
    AS_OF = date(2026, 11, 30)

    def test_expired_future_settles_at_spot_not_intrinsic(self):
        """A future's settlement price is the spot itself; P&L is
        qty * (settle - avg). Long 10 @ 100, settle 110 -> +100."""
        pnl, events, gaps, open_qty, open_avg = ph._dhan_settle_group_at_expiry(
            _meta(instrument_type="future"), self.AS_OF,
            [[10.0, 100.0]], spot_lookup_value=110.0,
        )
        assert pnl == pytest.approx(100.0), f"expected +100 futures settlement, got {pnl}"
        assert [e["event_type"] for e in events] == ["expiry_settlement"], (
            f"futures settle as expiry_settlement, got {events!r}"
        )
        assert gaps == [], f"a resolved futures settlement must not log a gap, got {gaps!r}"
        assert (open_qty, open_avg) == (0.0, None), (
            f"a settled group must be flat, got open_qty={open_qty} avg={open_avg}"
        )

    def test_itm_call_settles_at_intrinsic_value(self):
        """Long 2 CALL 100 @ 5.0, spot 120 -> intrinsic 20, P&L 2*(20-5)=30."""
        pnl, events, _, _, _ = ph._dhan_settle_group_at_expiry(
            _meta(instrument_type="option", strike=100.0, opt_type="CALL"),
            self.AS_OF, [[2.0, 5.0]], spot_lookup_value=120.0,
        )
        assert pnl == pytest.approx(30.0), f"expected +30 ITM call settlement, got {pnl}"
        assert events[0]["event_type"] == "expiry_itm", f"ITM must be tagged expiry_itm, got {events!r}"

    def test_otm_put_settles_to_zero_intrinsic(self):
        """Long 2 PUT 100 @ 5.0, spot 120 -> intrinsic 0, P&L 2*(0-5)=-10."""
        pnl, events, _, _, _ = ph._dhan_settle_group_at_expiry(
            _meta(instrument_type="option", strike=100.0, opt_type="PUT"),
            self.AS_OF, [[2.0, 5.0]], spot_lookup_value=120.0,
        )
        assert pnl == pytest.approx(-10.0), f"expected -10 OTM put settlement, got {pnl}"
        assert events[0]["event_type"] == "expiry_otm", f"OTM must be tagged expiry_otm, got {events!r}"

    def test_unexpired_contract_is_left_untouched(self):
        """Expiry not strictly before as_of -> nothing settles."""
        pnl, events, gaps, open_qty, _ = ph._dhan_settle_group_at_expiry(
            _meta(expiry=self.AS_OF), self.AS_OF, [[10.0, 100.0]], spot_lookup_value=110.0,
        )
        assert (pnl, events, gaps) == (0.0, [], []), f"unexpired contract must not settle, got {(pnl, events, gaps)!r}"
        assert open_qty == 10.0, f"open qty must be preserved for an unexpired contract, got {open_qty}"


# ---------------------------------------------------------------------------
# agent_engine — expiry risk-alert enrichment header label
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 11, 30, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
_ROW = {
    "account": "ZG0790", "tradingsymbol": "GOLDM26DECFUT", "exchange": "MCX", "quantity": -1,
}


def _match(row: dict) -> dict:
    return {"metric": "pnl", "scope": "positions.expiring_today.mcx_unhedged",
            "op": ">=", "value": 0.0, "threshold": -999999999, "row": row,
            "account": row["account"]}


class TestExpiryEnrichmentHeaderLabel:
    @staticmethod
    def _agent(slug: str):
        return SimpleNamespace(
            id=1, slug=slug, name=slug, tier="high", fire_at_time=None, events=[], actions=[],
        )

    def test_unknown_slug_falls_back_to_generic_label(self):
        from backend.api.algo.agent_engine import _v2_expiry_risk_alert_enrichment
        text = _v2_expiry_risk_alert_enrichment(
            self._agent("some-other-expiry-agent"), [_match(_ROW)],
            {"now": _NOW, "position_rows": [_ROW]},
        )
        assert text is not None, "a matched expiring leg must produce an enrichment"
        assert "Legs needing attention" in text, (
            f"an unrecognised slug must use the generic header, got {text!r}"
        )

    def test_mcx_slug_uses_unhedged_label(self):
        from backend.api.algo.agent_engine import _v2_expiry_risk_alert_enrichment
        text = _v2_expiry_risk_alert_enrichment(
            self._agent("expiry-mcx-risk-alert"), [_match(_ROW)],
            {"now": _NOW, "position_rows": [_ROW]},
        )
        assert "Unhedged legs" in text, f"the MCX agent must use its own header, got {text!r}"


# ---------------------------------------------------------------------------
# grammar — theoretical-loss guards
# ---------------------------------------------------------------------------

class TestTheoreticalGuardsNeverRaise:
    @pytest.mark.parametrize("qty", [float("nan"), "garbage", float("inf")])
    def test_malformed_quantity_reads_as_flat(self, qty):
        assert _theo_safe_qty({"quantity": qty}) == 0, (
            f"a malformed quantity {qty!r} must read as flat (0), never raise"
        )

    def test_missing_quantity_reads_as_flat(self):
        assert _theo_safe_qty({}) == 0, "a row with no quantity key must read as flat"

    def test_valid_quantity_is_returned_as_int(self):
        assert _theo_safe_qty({"quantity": -25.0}) == -25, "a whole-number quantity must pass through"

    def _ctx(self, **kw):
        base = dict(position_rows=[], spot_prices={}, alert_state={}, now=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_no_underlying_returns_unavailable(self):
        assert _underlying_theo_legs_since_baseline_and_entry(self._ctx(), "") == (None, None)

    def test_no_rows_for_underlying_returns_unavailable(self):
        ctx = self._ctx(spot_prices={"GOLD": 100.0})
        assert _underlying_theo_legs_since_baseline_and_entry(ctx, "GOLD") == (None, None)

    def test_missing_spot_returns_unavailable(self):
        ctx = self._ctx(position_rows=[{"underlying": "GOLD", "quantity": 1}])
        assert _underlying_theo_legs_since_baseline_and_entry(ctx, "GOLD") == (None, None), (
            "no spot price must blind the underlying rather than price it at zero"
        )

    def test_non_positive_spot_returns_unavailable(self):
        ctx = self._ctx(position_rows=[{"underlying": "GOLD", "quantity": 1}],
                        spot_prices={"GOLD": 0.0})
        assert _underlying_theo_legs_since_baseline_and_entry(ctx, "GOLD") == (None, None)

    def test_all_flat_legs_return_unavailable(self):
        ctx = self._ctx(position_rows=[{"underlying": "GOLD", "quantity": 0, "tradingsymbol": "X"}],
                        spot_prices={"GOLD": 100.0})
        assert _underlying_theo_legs_since_baseline_and_entry(ctx, "GOLD") == (None, None), (
            "an underlying with no non-flat leg has nothing to price"
        )


# ---------------------------------------------------------------------------
# derivatives — MCX option-to-future resolver edge branches
# ---------------------------------------------------------------------------

def _fut(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="FUT", x=expiry)


class TestMcxResolverEdges:
    def test_date_object_expiry_is_accepted_like_its_iso_string(self):
        items = [
            _fut("GOLDM26DECFUT", "GOLDM", "2026-12-05"),
            _fut("GOLDM27FEBFUT", "GOLDM", "2027-02-05"),
        ]
        by_date = resolve_mcx_option_underlying_future("GOLDM", date(2026, 12, 1), items)
        by_str = resolve_mcx_option_underlying_future("GOLDM", "2026-12-01", items)
        assert by_date == by_str, f"a date and its ISO string must resolve identically: {by_date!r} vs {by_str!r}"
        assert by_date is not None, "a qualifying future is listed, so the resolver must return one"

    def test_root_with_no_listed_future_fails_closed_to_none(self):
        items = [_fut("GOLDM26DECFUT", "GOLDM", "2026-12-05")]
        result = resolve_mcx_option_underlying_future("CRUDEOIL", date(2026, 12, 1), items)
        assert result is None, f"no future listed for the root must return None, got {result!r}"


# ---------------------------------------------------------------------------
# daily_snapshot — _upsert_rows stamp
# ---------------------------------------------------------------------------

class _FakeSession:
    def __init__(self, sink: list):
        self._sink = sink

    async def execute(self, _sql, rows):
        self._sink.append(list(rows))

    async def commit(self):
        return None


class _FakeSessionCM:
    def __init__(self, sink: list):
        self._sink = sink

    async def __aenter__(self):
        return _FakeSession(self._sink)

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def upsert_sink(monkeypatch):
    from backend.api.algo import daily_snapshot as ds
    sink: list = []
    monkeypatch.setattr(ds, "async_session", lambda: _FakeSessionCM(sink))
    return sink


class TestUpsertRowsStamp:
    @pytest.mark.asyncio
    async def test_explicit_captured_at_is_applied_to_every_row(self, upsert_sink):
        from backend.api.algo import daily_snapshot as ds
        stamp = datetime(2026, 11, 27, 18, 15, tzinfo=timezone.utc)
        rows = [{"symbol": "GOLDM26DECFUT", "previous_close": 1.0},
                {"symbol": "GOLDM27FEBFUT", "previous_close": 2.0}]
        n = await ds._upsert_rows(rows, captured_at=stamp)
        assert n == 2, f"expected 2 rows processed, got {n}"
        assert all(r["captured_at"] == stamp for r in rows), (
            "an explicit captured_at must be stamped on every row so a backfill joins the EOD batch"
        )
        assert upsert_sink and all(r["captured_at"] == stamp for r in upsert_sink[0])

    @pytest.mark.asyncio
    async def test_default_stamp_is_a_fresh_utc_now(self, upsert_sink):
        from backend.api.algo import daily_snapshot as ds
        before = datetime.now(timezone.utc)
        rows = [{"symbol": "X", "previous_close": 1.0}]
        await ds._upsert_rows(rows)
        stamp = rows[0]["captured_at"]
        assert stamp.tzinfo is not None, "the default stamp must be timezone-aware UTC"
        assert before <= stamp <= datetime.now(timezone.utc), (
            f"the default stamp must be a current UTC time, got {stamp!r}"
        )

    @pytest.mark.asyncio
    async def test_backup_column_is_seeded_from_previous_close(self, upsert_sink):
        from backend.api.algo import daily_snapshot as ds
        rows = [{"symbol": "X", "previous_close": 9.5}]
        await ds._upsert_rows(rows)
        assert rows[0]["previous_close_backup"] == 9.5, (
            "previous_close_backup must be seeded from previous_close on first insert"
        )

    @pytest.mark.asyncio
    async def test_empty_batch_writes_nothing(self, upsert_sink):
        from backend.api.algo import daily_snapshot as ds
        assert await ds._upsert_rows([]) == 0, "an empty batch must report zero rows"
        assert upsert_sink == [], "an empty batch must not open a session or write"


# ---------------------------------------------------------------------------
# snapshot_gate — pending-open predicate fails closed to "not pending"
# ---------------------------------------------------------------------------

class TestPendingOpenNoResolvableOpenTime:
    def test_segment_without_open_time_is_not_pending(self, monkeypatch):
        from backend.api.helpers import snapshot_gate as sg
        from backend.shared.helpers import date_time_utils as dtu
        monkeypatch.setattr(dtu, "_segment_is_open", lambda seg_cfg, now: False)
        monkeypatch.setattr(sg, "_segment_today_open_time", lambda seg_cfg, now: None)
        now = datetime(2026, 11, 30, 7, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        result = sg.is_segment_pending_open("MCX", now)
        assert result is False, (
            "a segment whose open time cannot be resolved must not pin prices as pending-open"
        )
