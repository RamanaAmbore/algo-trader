"""Tests for `GET /api/admin/history/pnl-by-account-month`
(`backend/api/routes/history.py:HistoryController.pnl_by_account_month`) —
the account x month pivot behind the Performance page's "Historical
Performance" container.

Mirrors `test_history_realized_pnl.py`'s own pattern: the controller
method is invoked directly via its `.fn` (the plain, unbound async
function Litestar's `@get` decorator wraps) with `self=None`, and the
underlying aggregation function
(`backend.api.algo.pnl_history.get_pnl_by_account_month()`) is mocked
with a canned, already-deduped dict — the real dedup/window-function
behaviour against a live DB is covered separately in
`test_kite_console_pnl_sync.py::TestGetPnlByAccountMonth`.

The patch target is `backend.api.algo.pnl_history.get_pnl_by_account_month`
(NOT `scripts.kite_console_pnl_sync.get_pnl_by_account_month`) — the
route imports it directly from `backend.api.algo.pnl_history` inside
the handler body, and this new function was deliberately never added
to `scripts/kite_console_pnl_sync.py`'s own re-export list (that
script is owned by a separate, concurrently-running backfill task and
is out of scope for this change).

2026-11-28 — `segment_cells` added (operator-chosen "Option A": the
segment breakdown renders as COLUMNS in the grid, not a picker that
narrows/replaces `cells`). An earlier draft of this file added a
`segment=` query param for a Segment-picker shape ("Option B"); that
was reversed by the operator before it shipped and is NOT part of this
file — see `backend/api/algo/pnl_history.py`'s own module docstring
for the full history.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.api.routes.history import (
    HistoryController,
    PnlByAccountMonthResponse,
    _PnlByAccountMonthCell,
    _PnlBySegmentCell,
)

_PATCH_TARGET = "backend.api.algo.pnl_history.get_pnl_by_account_month"

# Every mocked return value must carry "segment_cells" — the route
# handler reads `result["segment_cells"]` unconditionally.
_EMPTY_RESULT = {
    "cells": {}, "segment_cells": [], "available_accounts": [], "available_months": [],
    "month_totals": {}, "account_totals": {}, "grand_total": 0.0,
}


def _canned_result() -> dict:
    return {
        "cells": {
            ("Z1####", "2026-10"): 50000.0,
            ("Z1####", "2026-11"): -20000.0,
            ("Z2####", "2026-11"): 9000.0,
        },
        "segment_cells": [
            {"account": "Z1####", "month": "2026-10", "segment": "commodities", "realized_pnl": 30000.0},
            {"account": "Z1####", "month": "2026-10", "segment": "derivatives", "realized_pnl": 20000.0},
            {"account": "Z1####", "month": "2026-11", "segment": "equity", "realized_pnl": -20000.0},
            {"account": "Z2####", "month": "2026-11", "segment": "commodities", "realized_pnl": 9000.0},
        ],
        "available_accounts": ["Z1####", "Z2####"],
        "available_months": ["2026-10", "2026-11"],
        "month_totals": {"2026-10": 50000.0, "2026-11": -11000.0},
        "account_totals": {"Z1####": 30000.0, "Z2####": 9000.0},
        "grand_total": 39000.0,
    }


class TestPnlByAccountMonthGuard:
    """2026-11-29 — the `view_audit` guard was removed (operator:
    "whatever logic is applied for other grids in public performance
    page for view, should be applied to the new container... it is the
    same logic"). This route is now PUBLIC, matching `/api/positions`
    and `/api/holdings` (no cap guard either). Safe because
    `BrokerPnlHistory.account` is always already-masked at write time —
    there is no raw account code in this table for any caller to see,
    so removing the guard changes WHO can call the route, never WHAT
    it returns. Every OTHER `/api/admin/history/*` sibling still
    carries real unmasked account/order detail and stays `view_audit`-
    gated — this route is deliberately the one exception, not the start
    of a broader rollback."""

    def test_pnl_by_account_month_has_no_guard(self):
        handler = HistoryController.pnl_by_account_month
        assert not handler.guards

    def test_sibling_endpoints_still_guarded_by_view_audit_cap(self):
        for sibling in (
            HistoryController.list_orders, HistoryController.list_trades,
            HistoryController.list_funds, HistoryController.list_realized_pnl,
            HistoryController.pnl_summary,
        ):
            assert sibling.guards[0].__name__ == "cap_guard__view_audit"


class TestPnlByAccountMonthEndpoint:
    @pytest.mark.asyncio
    async def test_returns_the_full_pivot_shape(self):
        with patch(_PATCH_TARGET, AsyncMock(return_value=_canned_result())):
            result = await HistoryController.pnl_by_account_month.fn(None)

        assert isinstance(result, PnlByAccountMonthResponse)
        expected = sorted([
            _PnlByAccountMonthCell(account="Z1####", month="2026-10", realized_pnl=50000.0),
            _PnlByAccountMonthCell(account="Z1####", month="2026-11", realized_pnl=-20000.0),
            _PnlByAccountMonthCell(account="Z2####", month="2026-11", realized_pnl=9000.0),
        ], key=lambda c: (c.account, c.month))
        actual = sorted(result.cells, key=lambda c: (c.account, c.month))
        assert actual == expected
        assert result.accounts == ["Z1####", "Z2####"]
        assert result.months == ["2026-10", "2026-11"]
        assert result.available_accounts == ["Z1####", "Z2####"]
        assert result.available_months == ["2026-10", "2026-11"]
        assert result.month_totals == {"2026-10": 50000.0, "2026-11": -11000.0}
        assert result.account_totals == {"Z1####": 30000.0, "Z2####": 9000.0}
        assert result.grand_total == 39000.0

    @pytest.mark.asyncio
    async def test_empty_result_case(self):
        with patch(_PATCH_TARGET, AsyncMock(return_value=_EMPTY_RESULT)):
            result = await HistoryController.pnl_by_account_month.fn(None)
        assert result.cells == []
        assert result.segment_cells == []
        assert result.accounts == []
        assert result.months == []
        assert result.grand_total == 0.0

    @pytest.mark.asyncio
    async def test_accounts_and_months_params_forwarded_as_lists(self):
        """Comma-separated query params are parsed via the same
        `_accounts_filter()` every other endpoint in this file uses,
        and forwarded as lists — empty/omitted becomes `None` ("no
        filter"), matching the frontend multiselect's default-all
        convention."""
        mock_fn = AsyncMock(return_value=_EMPTY_RESULT)
        with patch(_PATCH_TARGET, mock_fn):
            await HistoryController.pnl_by_account_month.fn(
                None, accounts="ZG0790,ZJ6294", months="2026-10,2026-11",
            )
        mock_fn.assert_awaited_once_with(
            accounts=["ZG0790", "ZJ6294"], months=["2026-10", "2026-11"], broker=None,
        )

    @pytest.mark.asyncio
    async def test_omitted_accounts_and_months_means_no_filter(self):
        mock_fn = AsyncMock(return_value=_EMPTY_RESULT)
        with patch(_PATCH_TARGET, mock_fn):
            await HistoryController.pnl_by_account_month.fn(None)
        mock_fn.assert_awaited_once_with(accounts=None, months=None, broker=None)

    @pytest.mark.asyncio
    async def test_broker_param_forwarded(self):
        mock_fn = AsyncMock(return_value=_EMPTY_RESULT)
        with patch(_PATCH_TARGET, mock_fn):
            await HistoryController.pnl_by_account_month.fn(None, broker="dhan")
        mock_fn.assert_awaited_once_with(accounts=None, months=None, broker="dhan")

    @pytest.mark.asyncio
    async def test_response_never_calls_mask_account_a_second_time(self):
        """`BrokerPnlHistory.account` (and therefore every key the
        underlying function returns) is already masked —
        `mask_account()` is NOT idempotent, so the route must pass the
        stored values straight through, never re-mask them. A
        double-masked 'Z1####' would come back as 'Z#####'."""
        with patch(_PATCH_TARGET, AsyncMock(return_value=_canned_result())):
            result = await HistoryController.pnl_by_account_month.fn(None)
        accounts_in_cells = {c.account for c in result.cells}
        assert "Z#####" not in accounts_in_cells
        assert {"Z1####", "Z2####"} == accounts_in_cells

    # ── segment_cells (2026-11-28) ────────────────────────────────────

    @pytest.mark.asyncio
    async def test_segment_cells_round_trip_into_the_response(self):
        with patch(_PATCH_TARGET, AsyncMock(return_value=_canned_result())):
            result = await HistoryController.pnl_by_account_month.fn(None)

        assert isinstance(result.segment_cells, list)
        assert all(isinstance(c, _PnlBySegmentCell) for c in result.segment_cells)
        by_key = {(c.account, c.month, c.segment): c.realized_pnl for c in result.segment_cells}
        assert by_key[("Z1####", "2026-10", "commodities")] == 30000.0
        assert by_key[("Z1####", "2026-10", "derivatives")] == 20000.0

    @pytest.mark.asyncio
    async def test_segment_cells_sum_to_the_combined_cell_for_same_account_month(self):
        """For a given (account, month), its segment_cells must sum to
        the EXACT same value as the combined `cells` entry — both are
        derived from the same underlying rows and must never disagree."""
        with patch(_PATCH_TARGET, AsyncMock(return_value=_canned_result())):
            result = await HistoryController.pnl_by_account_month.fn(None)

        combined = {(c.account, c.month): c.realized_pnl for c in result.cells}
        segment_sums: dict = {}
        for c in result.segment_cells:
            key = (c.account, c.month)
            segment_sums[key] = segment_sums.get(key, 0.0) + c.realized_pnl

        for key, combined_pnl in combined.items():
            assert segment_sums[key] == pytest.approx(combined_pnl), key

    @pytest.mark.asyncio
    async def test_empty_segment_cells_is_a_real_empty_list(self):
        with patch(_PATCH_TARGET, AsyncMock(return_value=_EMPTY_RESULT)):
            result = await HistoryController.pnl_by_account_month.fn(None)
        assert result.segment_cells == []

    # ── Gross/Charges/Net (2026-11-28) ─────────────────────────────────

    @pytest.mark.asyncio
    async def test_charges_and_net_round_trip_into_the_response(self):
        canned = _canned_result()
        canned.update({
            "charges_month_totals": {"2026-10": 500.0},
            "net_month_totals": {"2026-10": 49500.0},
            "charges_account_totals": {"Z1####": 500.0},
            "net_account_totals": {"Z1####": 29500.0},
            "grand_charges_total": 500.0,
            "grand_net_total": 38500.0,
        })
        with patch(_PATCH_TARGET, AsyncMock(return_value=canned)):
            result = await HistoryController.pnl_by_account_month.fn(None)

        assert result.charges_month_totals == {"2026-10": 500.0}
        assert result.net_month_totals == {"2026-10": 49500.0}
        assert result.charges_account_totals == {"Z1####": 500.0}
        assert result.net_account_totals == {"Z1####": 29500.0}
        assert result.grand_charges_total == 500.0
        assert result.grand_net_total == 38500.0

    @pytest.mark.asyncio
    async def test_missing_charges_in_underlying_result_is_none_not_a_crash(self):
        """A month with no synced charges — the all-or-nothing rule in
        `get_pnl_by_account_month()` means the grand totals are `None`,
        never a fabricated 0.0 or a crash."""
        canned = _canned_result()
        canned.update({
            "charges_month_totals": {}, "net_month_totals": {},
            "charges_account_totals": {}, "net_account_totals": {},
            "grand_charges_total": None, "grand_net_total": None,
        })
        with patch(_PATCH_TARGET, AsyncMock(return_value=canned)):
            result = await HistoryController.pnl_by_account_month.fn(None)

        assert result.charges_month_totals == {}
        assert result.net_month_totals == {}
        assert result.grand_charges_total is None
        assert result.grand_net_total is None

    @pytest.mark.asyncio
    async def test_a_result_dict_missing_the_new_keys_entirely_degrades_safely(self):
        """A caller (or a stale mock) still on the pre-Charges/Net
        8-key shape must not crash the route — `.get(..., default)` at
        every new field."""
        with patch(_PATCH_TARGET, AsyncMock(return_value=_canned_result())):
            result = await HistoryController.pnl_by_account_month.fn(None)
        assert result.charges_month_totals == {}
        assert result.net_month_totals == {}
        assert result.charges_account_totals == {}
        assert result.net_account_totals == {}
        assert result.grand_charges_total is None
        assert result.grand_net_total is None
