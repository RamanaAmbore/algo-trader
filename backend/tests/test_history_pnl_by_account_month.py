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

2026-11-29 — the handler gained a required `request` param and now
conditionally unmasks its output (`_call()` below patches
`is_admin_request` so every pre-existing test keeps asserting on
masked output by default; `TestPnlByAccountMonthAdminUnmask` is the
dedicated coverage for the new behaviour).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes.history import (
    HistoryController,
    PnlByAccountMonthResponse,
    _PnlByAccountMonthCell,
    _PnlBySegmentCell,
)

_PATCH_TARGET = "backend.api.algo.pnl_history.get_pnl_by_account_month"
_IS_ADMIN_TARGET = "backend.api.routes.history.is_admin_request"
_NON_ADMIN_REQUEST = MagicMock()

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
        # Per-leaf Net sibling of `segment_cells` (2026-11-29) — note it
        # deliberately has FEWER entries (3, not 4) and DIFFERENT values
        # from the Gross `segment_cells` above: the (Z1####, 2026-11,
        # equity) leg has no synced Charges yet, so it's simply absent
        # here, never a fabricated 0 or a copy of the Gross figure.
        "segment_net_cells": [
            {"account": "Z1####", "month": "2026-10", "segment": "commodities", "realized_pnl": 29500.0},
            {"account": "Z1####", "month": "2026-10", "segment": "derivatives", "realized_pnl": 19500.0},
            {"account": "Z2####", "month": "2026-11", "segment": "commodities", "realized_pnl": 8500.0},
        ],
        "available_accounts": ["Z1####", "Z2####"],
        "available_months": ["2026-10", "2026-11"],
        "month_totals": {"2026-10": 50000.0, "2026-11": -11000.0},
        "account_totals": {"Z1####": 30000.0, "Z2####": 9000.0},
        "grand_total": 39000.0,
    }


async def _call(result=None, mock_fn=None, is_admin=False, **kwargs):
    """Invoke the handler once, with `get_pnl_by_account_month` mocked
    (either to always return `result`, or via a caller-supplied
    `mock_fn` for call-argument assertions afterward) and
    `is_admin_request` patched to `is_admin`. Every pre-existing test
    in this file wants `is_admin=False` (masked output, the default);
    `TestPnlByAccountMonthAdminUnmask` is the only class that passes
    `is_admin=True`. One shared helper instead of a hand-rolled
    double-`patch` block per test."""
    fn = mock_fn if mock_fn is not None else AsyncMock(return_value=result)
    with patch(_PATCH_TARGET, fn), patch(_IS_ADMIN_TARGET, return_value=is_admin):
        return await HistoryController.pnl_by_account_month.fn(
            None, _NON_ADMIN_REQUEST, **kwargs,
        )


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
        result = await _call(result=_canned_result())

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
        result = await _call(result=_EMPTY_RESULT)
        assert result.cells == []
        assert result.segment_cells == []
        assert result.segment_net_cells == []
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
        await _call(mock_fn=mock_fn, accounts="ZG0790,ZJ6294", months="2026-10,2026-11")
        mock_fn.assert_awaited_once_with(
            accounts=["ZG0790", "ZJ6294"], months=["2026-10", "2026-11"], broker=None,
        )

    @pytest.mark.asyncio
    async def test_omitted_accounts_and_months_means_no_filter(self):
        mock_fn = AsyncMock(return_value=_EMPTY_RESULT)
        await _call(mock_fn=mock_fn)
        mock_fn.assert_awaited_once_with(accounts=None, months=None, broker=None)

    @pytest.mark.asyncio
    async def test_broker_param_forwarded(self):
        mock_fn = AsyncMock(return_value=_EMPTY_RESULT)
        await _call(mock_fn=mock_fn, broker="dhan")
        mock_fn.assert_awaited_once_with(accounts=None, months=None, broker="dhan")

    @pytest.mark.asyncio
    async def test_response_never_calls_mask_account_a_second_time(self):
        """`BrokerPnlHistory.account` (and therefore every key the
        underlying function returns) is already masked —
        `mask_account()` is NOT idempotent, so a non-admin caller must
        get the stored values straight through, never re-masked. A
        double-masked 'Z1####' would come back as 'Z#####'."""
        result = await _call(result=_canned_result())
        accounts_in_cells = {c.account for c in result.cells}
        assert "Z#####" not in accounts_in_cells
        assert {"Z1####", "Z2####"} == accounts_in_cells

    # ── segment_cells (2026-11-28) ────────────────────────────────────

    @pytest.mark.asyncio
    async def test_segment_cells_round_trip_into_the_response(self):
        result = await _call(result=_canned_result())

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
        result = await _call(result=_canned_result())

        combined = {(c.account, c.month): c.realized_pnl for c in result.cells}
        segment_sums: dict = {}
        for c in result.segment_cells:
            key = (c.account, c.month)
            segment_sums[key] = segment_sums.get(key, 0.0) + c.realized_pnl

        for key, combined_pnl in combined.items():
            assert segment_sums[key] == pytest.approx(combined_pnl), key

    @pytest.mark.asyncio
    async def test_empty_segment_cells_is_a_real_empty_list(self):
        result = await _call(result=_EMPTY_RESULT)
        assert result.segment_cells == []

    # ── segment_net_cells (2026-11-29) ─────────────────────────────────

    @pytest.mark.asyncio
    async def test_segment_net_cells_round_trip_into_the_response(self):
        """Exact-equality on the FULL set (not spot lookups) so a
        copy-paste bug that filled `segment_net_cells` from
        `segment_cells` (same 4 entries, Gross values) would fail this
        test — the real fixture has 3 entries with distinct Net
        values."""
        result = await _call(result=_canned_result())

        assert isinstance(result.segment_net_cells, list)
        assert all(isinstance(c, _PnlBySegmentCell) for c in result.segment_net_cells)
        actual = {
            (c.account, c.month, c.segment): c.realized_pnl
            for c in result.segment_net_cells
        }
        assert actual == {
            ("Z1####", "2026-10", "commodities"): 29500.0,
            ("Z1####", "2026-10", "derivatives"): 19500.0,
            ("Z2####", "2026-11", "commodities"): 8500.0,
        }

    @pytest.mark.asyncio
    async def test_segment_net_cells_can_have_fewer_legs_than_segment_cells(self):
        """Per-leaf Net has no cross-segment all-or-nothing rule the
        way the combined `net_cells`/`grand_net_total` do — a leg
        missing synced Charges is simply absent, never a fabricated 0
        or a copy of its Gross sibling."""
        result = await _call(result=_canned_result())

        assert len(result.segment_cells) == 4
        assert len(result.segment_net_cells) == 3
        net_keys = {(c.account, c.month, c.segment) for c in result.segment_net_cells}
        assert ("Z1####", "2026-11", "equity") not in net_keys

    @pytest.mark.asyncio
    async def test_empty_segment_net_cells_is_a_real_empty_list(self):
        result = await _call(result=_EMPTY_RESULT)
        assert result.segment_net_cells == []

    @pytest.mark.asyncio
    async def test_missing_segment_net_cells_key_degrades_to_empty_list(self):
        """A caller (or a stale mock) still on the pre-2026-11-29 shape
        — no `segment_net_cells` key at all — must not crash the
        route; `.get("segment_net_cells", [])` degrades to an empty
        list rather than a KeyError."""
        canned = _canned_result()
        del canned["segment_net_cells"]
        result = await _call(result=canned)
        assert result.segment_net_cells == []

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
        result = await _call(result=canned)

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
        result = await _call(result=canned)

        assert result.charges_month_totals == {}
        assert result.net_month_totals == {}
        assert result.grand_charges_total is None
        assert result.grand_net_total is None

    @pytest.mark.asyncio
    async def test_a_result_dict_missing_the_new_keys_entirely_degrades_safely(self):
        """A caller (or a stale mock) still on the pre-Charges/Net
        8-key shape must not crash the route — `.get(..., default)` at
        every new field."""
        result = await _call(result=_canned_result())
        assert result.charges_month_totals == {}
        assert result.net_month_totals == {}
        assert result.charges_account_totals == {}
        assert result.net_account_totals == {}
        assert result.grand_charges_total is None
        assert result.grand_net_total is None


class TestPnlByAccountMonthAdminUnmask:
    """2026-11-29 follow-up — operator: "masking for other grids and
    historical grid is not consistent". `BrokerPnlHistory.account` is
    always already-masked at write time, so an admin/designated caller
    used to see REAL codes on Positions/Holdings but masked codes on
    this one grid. `is_admin_request(request) is True` now runs every
    account-carrying field through `unmask_account()` before the
    response is built — see `_unmask_pnl_by_account_month_result()` and
    the two generic helpers it composes
    (`remap_account_keyed_dict`/`remap_account_field_rows` in
    `backend/shared/helpers/utils.py`)."""

    @pytest.mark.asyncio
    async def test_admin_request_sees_real_account_codes_everywhere_in_the_response(self):
        with patch(
            "backend.shared.helpers.utils._REGISTRY",
            {"ZG0790": "Z1####", "ZJ6294": "Z2####"},
        ):
            result = await _call(result=_canned_result(), is_admin=True)

        assert {c.account for c in result.cells} == {"ZG0790", "ZJ6294"}
        assert {c.account for c in result.segment_cells} == {"ZG0790", "ZJ6294"}
        assert {c.account for c in result.segment_net_cells} == {"ZG0790", "ZJ6294"}
        assert result.accounts == ["ZG0790", "ZJ6294"]
        assert result.available_accounts == ["ZG0790", "ZJ6294"]
        assert result.account_totals == {"ZG0790": 30000.0, "ZJ6294": 9000.0}

    @pytest.mark.asyncio
    async def test_non_admin_request_still_sees_masked_codes_for_the_same_data(self):
        """Same canned result, same registry — only `is_admin` flips.
        Pins that the two requests genuinely diverge only on identity,
        never on the underlying P&L figures."""
        with patch(
            "backend.shared.helpers.utils._REGISTRY",
            {"ZG0790": "Z1####", "ZJ6294": "Z2####"},
        ):
            masked_result = await _call(result=_canned_result(), is_admin=False)

        assert {c.account for c in masked_result.cells} == {"Z1####", "Z2####"}
        by_key = {(c.account, c.month): c.realized_pnl for c in masked_result.cells}
        assert by_key[("Z2####", "2026-11")] == 9000.0
        assert masked_result.account_totals == {"Z1####": 30000.0, "Z2####": 9000.0}

    @pytest.mark.asyncio
    async def test_non_admin_request_still_sees_masked_segment_net_cells(self):
        """Same canned result, same live registry — only `is_admin`
        flips. A real registry mapping is in place (unlike a bare
        `_EMPTY_RESULT`/no-patch run), so this actually exercises the
        `is_admin=False` branch of `_unmask_pnl_by_account_month_result()`
        rather than passing trivially because nothing would change
        either way. `mask_account()` is NOT idempotent — a wrongly
        double-masked 'Z1####' would come back as 'Z#####', which this
        also pins against."""
        with patch(
            "backend.shared.helpers.utils._REGISTRY",
            {"ZG0790": "Z1####", "ZJ6294": "Z2####"},
        ):
            result = await _call(result=_canned_result(), is_admin=False)

        net_accounts = {c.account for c in result.segment_net_cells}
        assert net_accounts == {"Z1####", "Z2####"}
        assert "Z#####" not in net_accounts
        by_key = {
            (c.account, c.month, c.segment): c.realized_pnl
            for c in result.segment_net_cells
        }
        assert by_key[("Z1####", "2026-10", "commodities")] == 29500.0

    @pytest.mark.asyncio
    async def test_a_masked_account_absent_from_the_live_registry_is_left_unresolved(self):
        """A stale/retired account (or 'TOTAL') that the live registry
        no longer knows about degrades to "still masked" — never a
        wrong real account, and never a crash."""
        canned = _canned_result()
        with patch("backend.shared.helpers.utils._REGISTRY", {}):
            result = await _call(result=canned, is_admin=True)
        assert {c.account for c in result.cells} == {"Z1####", "Z2####"}

    @pytest.mark.asyncio
    async def test_charges_and_net_account_totals_also_unmasked(self):
        canned = _canned_result()
        canned.update({
            "charges_account_totals": {"Z1####": 500.0},
            "net_account_totals": {"Z1####": 29500.0},
        })
        with patch("backend.shared.helpers.utils._REGISTRY", {"ZG0790": "Z1####"}):
            result = await _call(result=canned, is_admin=True)
        assert result.charges_account_totals == {"ZG0790": 500.0}
        assert result.net_account_totals == {"ZG0790": 29500.0}


class TestPnlByAccountMonthResponseDocstringAccuracy:
    """2026-11-29 audit fix — `available_accounts`/`available_months`'
    docstring used to claim they're "what the Account/Month multiselects
    populate their own option lists from", stale since 120468ec8 and
    ca0a107dc removed both multiselects from the frontend Historical
    Performance container. Guards against the claim resurfacing."""

    def test_docstring_no_longer_claims_a_multiselect_populates_from_these_fields(self):
        doc = PnlByAccountMonthResponse.__doc__ or ""
        assert "multiselects populate their own option" not in doc

    def test_docstring_states_the_current_api_completeness_rationale(self):
        doc = PnlByAccountMonthResponse.__doc__ or ""
        assert "API completeness" in doc
