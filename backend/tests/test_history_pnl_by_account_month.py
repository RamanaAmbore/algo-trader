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
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.api.routes.history import (
    HistoryController,
    PnlByAccountMonthResponse,
    _PnlByAccountMonthCell,
)

_PATCH_TARGET = "backend.api.algo.pnl_history.get_pnl_by_account_month"


def _canned_result() -> dict:
    return {
        "cells": {
            ("Z1####", "2026-10"): 50000.0,
            ("Z1####", "2026-11"): -20000.0,
            ("Z2####", "2026-11"): 9000.0,
        },
        "available_accounts": ["Z1####", "Z2####"],
        "available_months": ["2026-10", "2026-11"],
        "month_totals": {"2026-10": 50000.0, "2026-11": -11000.0},
        "account_totals": {"Z1####": 30000.0, "Z2####": 9000.0},
        "grand_total": 39000.0,
    }


class TestPnlByAccountMonthGuard:
    def test_guarded_by_view_audit_cap_same_as_sibling_endpoints(self):
        handler = HistoryController.pnl_by_account_month
        assert len(handler.guards) == 1
        assert handler.guards[0].__name__ == "cap_guard__view_audit"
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
        empty = {
            "cells": {}, "available_accounts": [], "available_months": [],
            "month_totals": {}, "account_totals": {}, "grand_total": 0.0,
        }
        with patch(_PATCH_TARGET, AsyncMock(return_value=empty)):
            result = await HistoryController.pnl_by_account_month.fn(None)
        assert result.cells == []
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
        mock_fn = AsyncMock(return_value={
            "cells": {}, "available_accounts": [], "available_months": [],
            "month_totals": {}, "account_totals": {}, "grand_total": 0.0,
        })
        with patch(_PATCH_TARGET, mock_fn):
            await HistoryController.pnl_by_account_month.fn(
                None, accounts="ZG0790,ZJ6294", months="2026-10,2026-11",
            )
        mock_fn.assert_awaited_once_with(
            accounts=["ZG0790", "ZJ6294"], months=["2026-10", "2026-11"], broker=None,
        )

    @pytest.mark.asyncio
    async def test_omitted_accounts_and_months_means_no_filter(self):
        mock_fn = AsyncMock(return_value={
            "cells": {}, "available_accounts": [], "available_months": [],
            "month_totals": {}, "account_totals": {}, "grand_total": 0.0,
        })
        with patch(_PATCH_TARGET, mock_fn):
            await HistoryController.pnl_by_account_month.fn(None)
        mock_fn.assert_awaited_once_with(accounts=None, months=None, broker=None)

    @pytest.mark.asyncio
    async def test_broker_param_forwarded(self):
        mock_fn = AsyncMock(return_value={
            "cells": {}, "available_accounts": [], "available_months": [],
            "month_totals": {}, "account_totals": {}, "grand_total": 0.0,
        })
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
