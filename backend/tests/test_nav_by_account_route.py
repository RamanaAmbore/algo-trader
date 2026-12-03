"""Tests for `GET /api/nav/by-account` (backend/api/routes/nav.py).

SSOT: this route serves `compute_firm_nav()["by_account"]` directly — the
per-account breakdown PerformancePage's NAV grid now consumes instead of
the removed client-side `navRowForAccount`/`navByAccount` formula.

Follows the SAME public/masked pattern funds.py/positions.py/holdings.py
already use: unguarded route, account codes masked for non-admin callers,
trader role horizontally scoped to assigned_accounts.

Invoked via `.fn(self=None, request=...)` — the raw handler underneath
Litestar's `@get` decorator — matching the established pattern in
`backend/tests/test_ticker_failover_health.py` (calling the bound/decorated
handler directly raises "Controller.__init__() missing 'owner'" since
Litestar controllers require ASGI-app registration to instantiate).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes.nav import NavController


def _fake_request(token_payload=None, auth_header=None):
    req = MagicMock()
    req.state = MagicMock()
    req.state.token_payload = token_payload or {}
    req.headers = {"Authorization": auth_header} if auth_header else {}
    return req


_SNAP = {
    "nav": 26750.0,
    "errors": [],
    "by_account": {
        "ZG0790": {"cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0, "nav": 26250.0},
        "DH6847": {"cash": 500.0, "pos_m2m": 0.0, "holdings_mtm": 0.0, "nav": 500.0},
    },
}

# 2026-11-30 — `compute_firm_nav()["by_account"]` always carries
# `nav_formula`/`cumulative_realized_pnl` per account (per
# `_nav_account_row()` in backend/api/algo/nav.py); this fixture mirrors
# one "v5" (covered, Kite-shaped) account and one "v4_fallback"
# (uncovered, Dhan/Groww-shaped) account so the route's pass-through and
# its TOTAL-row "mixed" logic are both exercised.
_SNAP_WITH_FORMULA = {
    "nav": 26750.0,
    "errors": [],
    "by_account": {
        "ZG0790": {
            "cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0,
            "cumulative_realized_pnl": 500.0, "nav": 16250.0,
            "nav_formula": "v5",
        },
        "DH6847": {
            "cash": 500.0, "pos_m2m": 0.0, "holdings_mtm": 0.0,
            "cumulative_realized_pnl": 0.0, "nav": 500.0,
            "nav_formula": "v4_fallback",
        },
    },
}


@pytest.mark.asyncio
async def test_anonymous_request_gets_masked_account_codes():
    req = _fake_request(token_payload={"role": "demo"})
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    codes = {r.account for r in resp.rows}
    assert "ZG0790" not in codes and "DH6847" not in codes, (
        "anonymous/demo caller must never see raw account codes"
    )
    assert resp.total is not None
    assert resp.total.nav == pytest.approx(26750.0, abs=0.01)
    assert resp.total.cash == pytest.approx(11000.0, abs=0.01)


@pytest.mark.asyncio
async def test_admin_request_gets_raw_account_codes():
    req = _fake_request(
        token_payload={"role": "admin"}, auth_header="Bearer faketoken",
    )
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
    ), patch(
        "backend.api.routes.auth.verify_token", return_value={"role": "admin"},
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    codes = {r.account for r in resp.rows}
    assert codes == {"ZG0790", "DH6847"}


@pytest.mark.asyncio
async def test_by_account_nav_sums_to_total_row():
    req = _fake_request(token_payload={"role": "demo"})
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    summed = sum(r.nav for r in resp.rows)
    assert summed == pytest.approx(resp.total.nav, abs=0.02)


@pytest.mark.asyncio
async def test_trader_role_scoped_to_assigned_accounts():
    req = _fake_request(token_payload={"role": "trader"})
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
    ), patch(
        "backend.api.rbac.user_scope_for_connection",
        new=AsyncMock(return_value=(["ZG0790"], [])),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    # ZG0790 masked but present; DH6847 excluded entirely (out of scope).
    assert len(resp.rows) == 1
    assert resp.total.nav == pytest.approx(26250.0, abs=0.01)


@pytest.mark.asyncio
async def test_empty_by_account_returns_no_total():
    req = _fake_request(token_payload={"role": "demo"})
    empty_snap = {"nav": 0.0, "errors": [], "by_account": {}}
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=empty_snap),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    assert resp.rows == []
    assert resp.total is None


@pytest.mark.asyncio
async def test_errors_propagate_from_compute_firm_nav():
    req = _fake_request(token_payload={"role": "demo"})
    err_snap = dict(_SNAP)
    err_snap["errors"] = ["holdings: broker timeout"]
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=err_snap),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    assert resp.errors == ["holdings: broker timeout"]


@pytest.mark.asyncio
async def test_errors_mask_account_codes_for_non_admin():
    """2026-09-27 council audit follow-up: the degraded-fetch freeze fix
    (algo/nav.py) now routinely populates `errors` with raw account
    codes — this unauthenticated route must mask them exactly like every
    other account code it serves to non-admin callers."""
    req = _fake_request(token_payload={"role": "demo"})
    err_snap = dict(_SNAP)
    err_snap["errors"] = ["margins: DH6847 fetch failed, no last-known-good available"]
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=err_snap),
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    assert len(resp.errors) == 1
    assert "DH6847" not in resp.errors[0]
    assert "fetch failed" in resp.errors[0]


@pytest.mark.asyncio
async def test_errors_stay_raw_for_admin():
    req = _fake_request(
        token_payload={"role": "admin"}, auth_header="Bearer faketoken",
    )
    err_snap = dict(_SNAP)
    err_snap["errors"] = ["margins: DH6847 fetch failed, no last-known-good available"]
    with patch(
        "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=err_snap),
    ), patch(
        "backend.api.routes.auth.verify_token", return_value={"role": "admin"},
    ):
        resp = await NavController.nav_by_account.fn(self=None, request=req)

    assert resp.errors == ["margins: DH6847 fetch failed, no last-known-good available"]


class TestNavFormulaPassThrough:
    """2026-11-30 — `nav_formula`/`cumulative_realized_pnl` were computed
    by `_nav_account_row()` but silently dropped by this route's
    per-row builder and its TOTAL builder (the response struct had no
    field for either). Regression coverage for that fix."""

    @pytest.mark.asyncio
    async def test_per_row_nav_formula_and_realized_pnl_pass_through(self):
        req = _fake_request(
            token_payload={"role": "admin"}, auth_header="Bearer faketoken",
        )
        with patch(
            "backend.api.algo.nav.compute_firm_nav",
            new=AsyncMock(return_value=_SNAP_WITH_FORMULA),
        ), patch(
            "backend.api.routes.auth.verify_token", return_value={"role": "admin"},
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        by_acct = {r.account: r for r in resp.rows}
        assert by_acct["ZG0790"].nav_formula == "v5"
        assert by_acct["ZG0790"].cumulative_realized_pnl == pytest.approx(500.0)
        assert by_acct["DH6847"].nav_formula == "v4_fallback"
        assert by_acct["DH6847"].cumulative_realized_pnl == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_total_row_formula_is_mixed_when_rows_disagree(self):
        req = _fake_request(
            token_payload={"role": "admin"}, auth_header="Bearer faketoken",
        )
        with patch(
            "backend.api.algo.nav.compute_firm_nav",
            new=AsyncMock(return_value=_SNAP_WITH_FORMULA),
        ), patch(
            "backend.api.routes.auth.verify_token", return_value={"role": "admin"},
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        assert resp.total.nav_formula == "mixed"
        assert resp.total.cumulative_realized_pnl == pytest.approx(500.0)

    @pytest.mark.asyncio
    async def test_total_row_formula_is_the_single_value_when_rows_agree(self):
        req = _fake_request(token_payload={"role": "demo"})
        snap = {
            "nav": 16250.0,
            "errors": [],
            "by_account": {
                "ZG0790": {
                    "cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0,
                    "cumulative_realized_pnl": 500.0, "nav": 16250.0,
                    "nav_formula": "v5",
                },
            },
        }
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=snap),
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        assert resp.total.nav_formula == "v5"

    @pytest.mark.asyncio
    async def test_missing_nav_formula_defaults_to_empty_string_not_crash(self):
        """Backward-compatible default — a `by_account` entry built by
        an older/mocked `compute_firm_nav()` with no `nav_formula` key
        at all must not raise a KeyError."""
        req = _fake_request(token_payload={"role": "demo"})
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        assert all(r.nav_formula == "" for r in resp.rows)


class TestNavCashPositionsReconciliation:
    """2026-12-04 — `nav_cash`/`nav_positions` are the two additive terms
    a row's own `nav` was ACTUALLY built from; `nav == nav_cash +
    nav_positions + holdings_mtm` must hold at the route layer too, for
    both a Kite ("v5") and a non-Kite ("v4_fallback") row."""

    @pytest.mark.asyncio
    async def test_nav_cash_and_positions_pass_through_and_reconcile(self):
        req = _fake_request(token_payload={"role": "admin"}, auth_header="Bearer faketoken")
        snap = {
            "nav": 26250.0 + 500.0,
            "errors": [],
            "by_account": {
                "ZG0790": {
                    "cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0,
                    "cumulative_realized_pnl": 500.0, "nav": 26250.0,
                    "nav_formula": "v5", "nav_cash": 10850.0, "nav_positions": 400.0,
                },
                "DH6847": {
                    "cash": 500.0, "pos_m2m": 0.0, "holdings_mtm": 0.0,
                    "cumulative_realized_pnl": 0.0, "nav": 500.0,
                    "nav_formula": "v4_fallback", "nav_cash": 500.0, "nav_positions": 0.0,
                },
            },
        }
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=snap),
        ), patch(
            "backend.api.routes.auth.verify_token", return_value={"role": "admin"},
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        by_acct = {r.account: r for r in resp.rows}
        zg, dh = by_acct["ZG0790"], by_acct["DH6847"]
        assert zg.nav_cash == pytest.approx(10850.0)
        assert zg.nav_positions == pytest.approx(400.0)
        assert zg.nav == pytest.approx(zg.nav_cash + zg.nav_positions + zg.holdings_mtm)
        assert dh.nav == pytest.approx(dh.nav_cash + dh.nav_positions + dh.holdings_mtm)
        # TOTAL row sums both terms too, so the identity holds there as well.
        assert resp.total.nav == pytest.approx(
            resp.total.nav_cash + resp.total.nav_positions + resp.total.holdings_mtm
        )

    @pytest.mark.asyncio
    async def test_missing_nav_cash_positions_default_to_zero_not_crash(self):
        """Backward-compatible default for an older/mocked snapshot with
        no `nav_cash`/`nav_positions` keys at all."""
        req = _fake_request(token_payload={"role": "demo"})
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP),
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        assert all(r.nav_cash == 0.0 and r.nav_positions == 0.0 for r in resp.rows)
        assert resp.total.nav_formula == ""
