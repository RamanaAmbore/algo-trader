"""Tests for the per-account NAV breakdown (`compute_firm_nav()["by_account"]`)
introduced by the 2026-09 NAV SSOT consolidation.

Root cause fixed by this feature: `frontend/src/lib/data/nav.js`'s
`navRowForAccount`/`navByAccount` maintained a PARALLEL client-side NAV
formula (missing the `realised` term, no unrealised qty!=0 gate, no
holdings ticker-rescue fallback) that had already drifted from
`backend/api/algo/nav.py`'s `_positions_from_df`. This suite asserts the
backend now exposes a per-account breakdown built from the EXACT SAME
vectorized per-account-filtered calls the firm total uses
(`_accumulate_by_account`), so the invariant `sum(by_account) == firm total`
holds structurally, not by convention.
"""

from __future__ import annotations

import math
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo.nav import (
    _accumulate_by_account,
    _funds_from_df,
    _positions_from_df,
    _holdings_from_df,
    _fetch_funds_phase,
    _fetch_positions_phase,
    _fetch_holdings_from_snapshot,
    _fetch_holdings_phase,
    _fetch_realized_pnl_phase as _real_fetch_realized_pnl_phase,
    compute_firm_nav,
)


def _test_broker_id_for(account: str) -> str:
    """Deterministic `_broker_id_for()` stand-in for tests mixing
    Kite-coded and Dhan/Groww-coded accounts (2026-12-03 Kite real-cash
    NAV fix — see nav.py module docstring). `_resolve_broker_kind_for_account()`
    now drives the per-account formula choice directly from broker
    identity, not `broker_pnl_history` coverage, so any test exercising
    BOTH a Kite and a non-Kite account in the same `compute_firm_nav()`
    call must mock this — without it, `_broker_id_for()`'s own
    documented step-3 default ("every account today is Kite") would
    misclassify a DH/GR-coded test account as Kite too. Mirrors this
    deployment's real account-code convention."""
    a = (account or "").upper()
    if a.startswith("DH"):
        return "dhan"
    if a.startswith("GR"):
        return "groww"
    return "zerodha_kite"


@pytest.fixture
def stub_ticker():
    ticker = MagicMock()
    ticker.get_ltp_by_sym = MagicMock(return_value=None)
    return ticker


@pytest.fixture(autouse=True)
def _no_inactive_db_accounts():
    """2026-11-20 (F9 hermeticity fix, advisor-driven correction) — this
    file's `compute_firm_nav()` calls don't mock `_resolve_inactive_db_
    accounts()`, so without this fixture they'd depend on whatever real
    (or unreachable) database `shared_async_session` happens to resolve
    to in the environment the suite runs in — today that DB read fails
    and degrades to `[]`, but relying on "the DB happens to be
    unreachable" is not a deterministic test. Forces the documented,
    intentional default: no accounts are disabled, so these tests only
    exercise what they actually mock."""
    with patch(
        "backend.api.algo.nav._resolve_inactive_db_accounts",
        new=AsyncMock(return_value=[]),
    ):
        yield


@pytest.fixture(autouse=True)
def _no_realized_pnl_phase_by_default():
    """v5 hermeticity fix, mirroring `_no_inactive_db_accounts` above —
    `_fetch_realized_pnl_phase()` queries `broker_pnl_history` via a real
    DB session; in an environment with no reachable database that query
    fails and every account degrades to the "no coverage" fallback
    (today's day-scoped realised + an UNDERSTATED entry per account —
    see that function's own docstring). That is the CORRECT real-world
    behaviour, but most of this file's tests are about the UNRELATED
    cash/positions/holdings degraded-fetch mechanics this suite predates
    v5 by — they must not spuriously pick up new UNDERSTATED entries or
    a changed `nav` just because the sandboxed DB happens to be
    unreachable. Neutralized to a deterministic, side-effect-free no-op
    by default; `TestComputeFirmNavByAccountInvariant.
    test_by_account_nav_sums_to_firm_nav` below explicitly re-patches
    this (locally, inside its own `with`) to exercise the real v5
    realized-pnl fallback path on purpose."""
    with patch(
        "backend.api.algo.nav._fetch_realized_pnl_phase",
        new=AsyncMock(return_value=0.0),
    ):
        yield


# ---------------------------------------------------------------------------
# _accumulate_by_account — pure helper
# ---------------------------------------------------------------------------

class TestAccumulateByAccount:
    def test_splits_funds_per_account_matching_total(self):
        funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 10000.0, "util option_premium": 500.0},
            {"account": "DH6847", "avail opening_balance": 20000.0, "util option_premium": 0.0},
        ])
        out: dict[str, float] = {}
        _accumulate_by_account(funds_df, out, _funds_from_df)
        assert math.isclose(out["ZG0790"], 10500.0, abs_tol=0.01)
        assert math.isclose(out["DH6847"], 20000.0, abs_tol=0.01)
        total, _ = _funds_from_df(funds_df)
        assert math.isclose(sum(out.values()), total, abs_tol=0.01)

    def test_splits_positions_per_account_including_realised(self):
        """A same-day full exit (qty=0, realised>0) must attribute its
        realised leg to ITS OWN account — the exact drift the old
        frontend formula had (it omitted `realised` entirely)."""
        positions_df = pd.DataFrame([
            {"account": "ZG0790", "symbol": "NIFTY50", "quantity": 0.0,
             "unrealised": 0.0, "realised": 750.0},
            {"account": "DH6847", "symbol": "BANKNIFTY", "quantity": 5.0,
             "unrealised": 500.0, "realised": 0.0},
        ])
        out: dict[str, float] = {}
        _accumulate_by_account(positions_df, out, _positions_from_df)
        assert math.isclose(out["ZG0790"], 750.0, abs_tol=0.01)
        assert math.isclose(out["DH6847"], 500.0, abs_tol=0.01)

    def test_splits_holdings_per_account(self, stub_ticker):
        holdings_df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "INFY", "opening_quantity": 100.0, "cur_val": 15000.0},
            {"account": "DH6847", "tradingsymbol": "RELIANCE", "opening_quantity": 50.0, "cur_val": 7500.0},
        ])
        out: dict[str, float] = {}
        _accumulate_by_account(holdings_df, out, _holdings_from_df, stub_ticker)
        assert math.isclose(out["ZG0790"], 15000.0, abs_tol=0.01)
        assert math.isclose(out["DH6847"], 7500.0, abs_tol=0.01)

    def test_empty_or_missing_account_column_is_noop(self):
        out: dict[str, float] = {}
        _accumulate_by_account(pd.DataFrame(), out, _funds_from_df)
        assert out == {}
        _accumulate_by_account(pd.DataFrame([{"x": 1}]), out, _funds_from_df)
        assert out == {}

    def test_total_row_excluded(self, stub_ticker):
        holdings_df = pd.DataFrame([
            {"account": "TOTAL", "tradingsymbol": "X", "opening_quantity": 1.0, "cur_val": 999.0},
            {"account": "ZG0790", "tradingsymbol": "INFY", "opening_quantity": 100.0, "cur_val": 15000.0},
        ])
        out: dict[str, float] = {}
        _accumulate_by_account(holdings_df, out, _holdings_from_df, stub_ticker)
        assert "TOTAL" not in out
        assert math.isclose(out["ZG0790"], 15000.0, abs_tol=0.01)


# ---------------------------------------------------------------------------
# Phase functions — backward-compatible signature (by_account optional)
# ---------------------------------------------------------------------------

class TestPhaseFunctionsBackwardCompatible:
    @pytest.mark.asyncio
    async def test_holdings_phase_without_by_account_calls_snapshot_with_two_args(self):
        """Existing call-site contract preserved: when by_account is omitted,
        _fetch_holdings_from_snapshot is invoked with exactly (accounts, errs)
        — no extra positional/keyword arg — matching pre-existing callers."""
        accounts, errs = [], []
        with patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now",
            return_value=True,
        ), patch(
            "backend.api.algo.nav._fetch_holdings_from_snapshot",
            new=AsyncMock(return_value=188_000_000.0),
        ) as mock_snap:
            total = await _fetch_holdings_phase(accounts, errs, ticker=MagicMock())

        mock_snap.assert_called_once_with(accounts, errs)
        assert total == pytest.approx(188_000_000.0)

    @pytest.mark.asyncio
    async def test_holdings_phase_with_by_account_passes_it_through(self):
        accounts, errs = [], []
        by_acct: dict[str, float] = {}
        with patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now",
            return_value=True,
        ), patch(
            "backend.api.algo.nav._fetch_holdings_from_snapshot",
            new=AsyncMock(return_value=100.0),
        ) as mock_snap:
            await _fetch_holdings_phase(accounts, errs, ticker=MagicMock(), by_account=by_acct)

        mock_snap.assert_called_once_with(accounts, errs, by_acct)

    @pytest.mark.asyncio
    async def test_holdings_from_snapshot_populates_by_account(self):
        accounts, errs = [], []
        by_acct: dict[str, float] = {}
        row1 = MagicMock(); row1.cur_val = 150000.0; row1.account = "ZG1234"
        row2 = MagicMock(); row2.cur_val = 50000.0;  row2.account = "DH5678"
        mock_snap = MagicMock(rows=[row1, row2])
        with patch(
            "backend.api.routes.holdings._holdings_snapshot",
            new=AsyncMock(return_value=mock_snap),
        ):
            total = await _fetch_holdings_from_snapshot(accounts, errs, by_acct)

        assert total == pytest.approx(200000.0)
        assert by_acct == {"ZG1234": pytest.approx(150000.0), "DH5678": pytest.approx(50000.0)}

    @pytest.mark.asyncio
    async def test_funds_phase_cached_path_populates_by_account(self):
        accounts, errs = [], []
        by_acct: dict[str, float] = {}
        row1 = MagicMock(); row1.account = "ZG1234"; row1.cash = 10000.0; row1.option_premium = 100.0
        row_total = MagicMock(); row_total.account = "TOTAL"; row_total.cash = 10000.0; row_total.option_premium = 100.0
        cached = MagicMock(rows=[row1, row_total])
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open",
            return_value=False,
        ), patch(
            "backend.api.cache.peek", return_value=cached,
        ):
            total = await _fetch_funds_phase(accounts, errs, by_acct)

        assert total == pytest.approx(10100.0)
        assert by_acct == {"ZG1234": pytest.approx(10100.0)}

    @pytest.mark.asyncio
    async def test_positions_phase_populates_by_account(self):
        accounts, errs = [], []
        by_acct: dict[str, float] = {}
        df = pd.DataFrame([
            {"account": "ZG1234", "symbol": "NIFTY50", "quantity": 10.0, "unrealised": 1000.0},
        ])
        with patch(
            "backend.api.algo.nav.asyncio.to_thread",
            new=AsyncMock(return_value=[df]),
        ):
            total = await _fetch_positions_phase(accounts, errs, by_acct)

        assert total == pytest.approx(1000.0)
        assert by_acct == {"ZG1234": pytest.approx(1000.0)}


# ---------------------------------------------------------------------------
# compute_firm_nav — by_account invariant
# ---------------------------------------------------------------------------

class TestComputeFirmNavByAccountInvariant:
    @pytest.mark.asyncio
    async def test_by_account_nav_sums_to_firm_nav(self):
        """2026-12-03 Kite real-cash NAV fix (see nav.py module
        docstring): per-account formula choice is now keyed on broker
        IDENTITY (`_resolve_broker_kind_for_account`), not
        `broker_pnl_history` coverage — this test ALSO exercises the
        real `_fetch_realized_pnl_phase()` (overriding the file's own
        `_no_realized_pnl_phase_by_default` autouse no-op for the
        duration of this `with` block) against neither account having
        any coverage, to prove that fact alone no longer determines
        which formula an account uses.

        ZG0790 (Kite, via the `_broker_id_for` mock below) ALWAYS uses
        the Kite real-cash formula, regardless of coverage. DH6847
        (Dhan) still uses the unchanged v4 fallback. Neither account is
        flagged `_UNDERSTATED_TAG` for lacking `broker_pnl_history`
        coverage — that remains a deliberate, correct, informational-
        only fact (see `test_no_broker_pnl_history_coverage_is_not_understated`
        below).
        """
        funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 10000.0, "util option_premium": 500.0},
            {"account": "DH6847", "avail opening_balance": 20000.0, "util option_premium": 0.0},
        ])
        positions_df = pd.DataFrame([
            {"account": "ZG0790", "symbol": "NIFTY50", "quantity": 0.0, "unrealised": 0.0, "realised": 750.0},
            {"account": "DH6847", "symbol": "BANKNIFTY", "quantity": 5.0, "unrealised": 500.0, "realised": 0.0},
        ])
        holdings_df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "INFY", "opening_quantity": 100.0, "cur_val": 15000.0},
        ])

        with patch(
            "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790", "DH6847"]),
        ), patch(
            "backend.brokers.registry._broker_id_for", side_effect=_test_broker_id_for,
        ), patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
        ), patch(
            "backend.brokers.broker_apis.fetch_margins", return_value=[funds_df],
        ), patch(
            "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
        ), patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
        ), patch(
            "backend.brokers.broker_apis.fetch_holdings", return_value=[holdings_df],
        ), patch(
            "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            # Exercise the REAL realized-pnl phase for this one test,
            # overriding the file's default no-op — see this test's own
            # docstring.
            "backend.api.algo.nav._fetch_realized_pnl_phase",
            new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
        ), patch(
            # No account has broker_pnl_history coverage in this
            # sandboxed environment (no reachable local DB) — make that
            # explicit and deterministic rather than relying on a real
            # connection failure, which is still exercised separately by
            # `test_no_broker_pnl_history_coverage_falls_back_and_marks_understated`.
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=({}, {})),
        ):
            snap = await compute_firm_nav()

        assert set(snap["by_account"].keys()) == {"ZG0790", "DH6847"}
        summed = sum(v["nav"] for v in snap["by_account"].values())
        assert summed == pytest.approx(snap["nav"], abs=0.02)

        zg = snap["by_account"]["ZG0790"]
        assert zg["nav_formula"] == "v5", (
            "ZG0790 is Kite — it ALWAYS uses the Kite real-cash formula, "
            "regardless of broker_pnl_history coverage (2026-12-03 fix)"
        )
        assert zg["cash"] == pytest.approx(10500.0, abs=0.01), (
            "informational aggregate (cash + option_premium) — unchanged"
        )
        assert zg["pos_m2m"] == pytest.approx(0.0, abs=0.01), (
            "pos_m2m is always unrealised_live only (informational), "
            "regardless of which formula drives this account's nav"
        )
        assert zg["holdings_mtm"] == pytest.approx(15000.0, abs=0.01)
        assert zg["cumulative_realized_pnl"] == pytest.approx(750.0, abs=0.01), (
            "informational only — NEVER drives nav for any account "
            "post-2026-12-03, Kite included"
        )
        assert zg["cash_flows_net"] == pytest.approx(0.0, abs=0.01)
        assert zg["nav"] == pytest.approx(25250.0, abs=0.01), (
            "Kite real-cash formula: holdings_mtm(15000) + "
            "kite_positions_mtm(750 — symbol 'NIFTY50' isn't F&O-shaped, "
            "so it falls to the non-option `pnl` fallback: "
            "unrealised(0)+realised(750)) + kite_cash(opening_balance(10000) "
            "− option_premium(500) = 9500) = 25250. Differs from the OLD "
            "v4-style total (26250) by exactly the 1000 = 2×premium swing "
            "the sign flip corrects."
        )

        dh = snap["by_account"]["DH6847"]
        assert dh["nav_formula"] == "v4_fallback"
        assert dh["cash"] == pytest.approx(20000.0, abs=0.01)
        assert dh["pos_m2m"] == pytest.approx(500.0, abs=0.01)
        assert dh["holdings_mtm"] == pytest.approx(0.0, abs=0.01)
        assert dh["cumulative_realized_pnl"] == pytest.approx(0.0, abs=0.01)
        assert dh["nav"] == pytest.approx(20500.0, abs=0.01), (
            "cash(20000) + positions_mtm_v4(500) + holdings_mtm(0) — "
            "UNCHANGED, byte-identical to pre-2026-12-03 behaviour"
        )

        assert snap["nav"] == pytest.approx(45750.0, abs=0.01)
        # Neither account has broker_pnl_history coverage — that fact
        # alone must never mark the snapshot understated (informational
        # only, for both the Kite real-cash formula and the Dhan/Groww
        # v4 fallback).
        assert snap["understated"] == [], (
            "lacking broker_pnl_history coverage must not, by itself, "
            "mark the snapshot understated — see nav.py's module docstring"
        )

    @pytest.mark.asyncio
    async def test_no_broker_pnl_history_coverage_is_not_understated(self):
        """2026-11-30 fix: an account with NO `broker_pnl_history`
        coverage at all uses the v4 fallback for its `nav` and is NEVER
        flagged `_UNDERSTATED_TAG` for that reason — it is a deliberate,
        equally-valid per-account formula choice, not a degraded state.
        Gives ZG0790 a real margins row (cash=5000) so the v4 fallback's
        cash-inclusion is actually exercised and provable, not merely
        coincidental (an earlier version of this test used an empty
        margins frame, which left cash at 0 and could not distinguish
        "cash is included" from "cash happens to be zero")."""
        funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 5000.0, "util option_premium": 0.0},
        ])
        positions_df = pd.DataFrame([
            {"account": "ZG0790", "symbol": "X", "quantity": 0.0, "unrealised": 0.0, "realised": 1234.0},
        ])
        with patch(
            "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
        ), patch(
            "backend.brokers.broker_apis.fetch_margins", return_value=[funds_df],
        ), patch(
            "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
        ), patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
        ), patch(
            "backend.brokers.broker_apis.fetch_holdings", return_value=[pd.DataFrame()],
        ), patch(
            "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            "backend.api.algo.nav._fetch_realized_pnl_phase",
            new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
        ), patch(
            # Deterministic "confirmed no coverage" (query SUCCEEDED,
            # returned zero groups) — distinct from a query FAILURE,
            # covered by `test_coverage_query_failure_is_understated`
            # below.
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=({}, {})),
        ):
            snap = await compute_firm_nav()

        zg = snap["by_account"]["ZG0790"]
        assert zg["nav_formula"] == "v5", (
            "ZG0790 is Kite — always the Kite real-cash formula, "
            "regardless of broker_pnl_history coverage (2026-12-03 fix)"
        )
        assert zg["cumulative_realized_pnl"] == pytest.approx(1234.0, abs=0.01), (
            "informational only — never drives nav"
        )
        assert zg["nav"] == pytest.approx(5000.0 + 1234.0, abs=0.01), (
            "Kite real-cash formula: holdings_mtm(0) + kite_positions_mtm"
            "(symbol 'X' isn't F&O-shaped, so the non-option `pnl` "
            "fallback applies: unrealised(0)+realised(1234)=1234) + "
            "kite_cash(opening_balance(5000) − option_premium(0)=5000) "
            "= 6234 — numerically IDENTICAL to the old v4-style total "
            "here because option_premium is 0 in this fixture (the sign "
            "flip only matters when premium is nonzero — see "
            "TestPerAccountFormulaBranching below for that case)"
        )
        assert snap["nav"] == pytest.approx(6234.0, abs=0.01)
        assert snap["understated"] == [], (
            "no broker_pnl_history coverage at all must NOT be flagged "
            "understated — a real, deliberate per-account formula choice"
        )

    @pytest.mark.asyncio
    async def test_coverage_query_failure_is_understated(self):
        """2026-11-30 fix: a GENUINE transient failure of the coverage
        query itself (`_fetch_pnl_coverage()` returns `None` for its
        first element — see that function's own docstring for why this
        is distinct from `{}`) IS flagged `_UNDERSTATED_TAG`, unlike the
        deliberate "confirmed no coverage" case above — a transient DB
        hiccup must never silently flip every account's formula with no
        signal at all."""
        positions_df = pd.DataFrame([
            {"account": "ZG0790", "symbol": "X", "quantity": 0.0, "unrealised": 0.0, "realised": 1234.0},
        ])
        with patch(
            "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
        ), patch(
            "backend.brokers.broker_apis.fetch_margins", return_value=[pd.DataFrame()],
        ), patch(
            "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
        ), patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
        ), patch(
            "backend.brokers.broker_apis.fetch_holdings", return_value=[pd.DataFrame()],
        ), patch(
            "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            "backend.api.algo.nav._fetch_realized_pnl_phase",
            new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
        ), patch(
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=(None, {})),
        ):
            snap = await compute_firm_nav()

        assert snap["by_account"]["ZG0790"]["nav_formula"] == "v5", (
            "ZG0790 is Kite — always the Kite real-cash formula, "
            "regardless of broker_pnl_history coverage (2026-12-03 fix); "
            "the coverage-query failure is still flagged understated "
            "below via the cumulative_realized_pnl informational leg, "
            "even though it no longer drives nav"
        )
        assert any(
            "ZG0790" in e and "coverage query failed" in e for e in snap["understated"]
        ), "a genuine coverage-query failure must be flagged understated"


class TestGold26NovTwoDayRegression:
    """Pins the exact GOLD26NOV125000PE narrative from the task brief,
    across two simulated trading days, for BOTH a Kite account and a
    Dhan/Groww one — because the two use DIFFERENT formulas, and that
    difference is the single most important thing to verify before
    trusting this module WITHOUT introducing a regression for either
    broker.

    Day N: the position is open, carrying a running loss of −₹3,53,500
    (`daily_book`/live positions still have the row).
    Day N+1: the position has closed and rolled off — the symbol no
    longer appears in the live positions fetch AT ALL (the exact root
    cause described in nav.py's module docstring and the task brief).

    2026-12-03 Kite real-cash NAV fix — SUPERSEDES this class's
    pre-fix Kite narrative (kept as history only): the v5 formula that
    shipped 2026-11-30 carried a rolled-off position's loss forward via
    the Console-synced `cumulative_realized_pnl` term, which this
    module's module docstring's "Kite real-cash NAV fix" section
    documents as Defect A (substituting a stale/approximate figure for
    real cash). The CORRECTED Kite formula carries the loss forward via
    real cash instead — `test_covered_account_keeps_the_loss_after_rollout`
    below now proves this via the SAME day-over-day cash mechanism
    `test_uncovered_account_survives_rollout_via_v4_cash_inclusive_fallback`
    already proved for Dhan, rather than via `cumulative_realized_pnl`.
    """

    @pytest.mark.asyncio
    async def test_covered_account_keeps_the_loss_after_rollout(self):
        """Kite account: the −₹3,53,500 loss survives the symbol
        rolling off the live positions fetch entirely, via real cash —
        `opening_balance` on day N+1 already reflects the settled loss,
        the SAME mechanism the Dhan/Groww v4 fallback has always used.
        `cumulative_realized_pnl` is deliberately given NO coverage at
        all here (confirmed-absent, not a query failure) to prove it is
        NOT what carries the loss forward for a Kite account anymore."""
        from backend.shared.helpers.utils import register_accounts
        register_accounts(["DH3747", "DH6847", "GR87DF", "ZG0790", "ZJ6294"])

        day_n_positions_df = pd.DataFrame([
            {"account": "ZG0790", "symbol": "GOLD26NOV125000PE", "quantity": 10.0,
             "unrealised": -353500.0, "realised": 0.0},
        ])
        day_n_funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 500000.0, "util option_premium": 0.0},
        ])
        day_n1_positions_df = pd.DataFrame([
            # GOLD26NOV125000PE has already rolled off entirely — no row
            # for it at all, exactly like the real prod symptom.
            {"account": "ZG0790", "symbol": "SOMETHING_ELSE", "quantity": 10.0,
             "unrealised": 200.0, "realised": 0.0},
        ])
        day_n1_funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 146500.0, "util option_premium": 0.0},
        ])

        async def _compute_day(funds_df, positions_df):
            with patch(
                "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790"]),
            ), patch(
                "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
            ), patch(
                "backend.brokers.broker_apis.fetch_margins", return_value=[funds_df],
            ), patch(
                "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
            ), patch(
                "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
            ), patch(
                "backend.brokers.broker_apis.fetch_holdings", return_value=[pd.DataFrame()],
            ), patch(
                "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
            ), patch(
                "backend.api.algo.nav._fetch_realized_pnl_phase",
                new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
            ), patch(
                "backend.api.algo.nav._fetch_pnl_coverage",
                new=AsyncMock(return_value=({}, {})),  # confirmed no coverage
            ):
                return await compute_firm_nav()

        snap_n = await _compute_day(day_n_funds_df, day_n_positions_df)
        snap_n1 = await _compute_day(day_n1_funds_df, day_n1_positions_df)

        zg_n = snap_n["by_account"]["ZG0790"]
        zg_n1 = snap_n1["by_account"]["ZG0790"]

        assert zg_n["nav_formula"] == "v5"
        assert zg_n1["nav_formula"] == "v5"

        # Day N: holdings(0) + kite_positions_mtm("GOLD26NOV125000PE" IS
        # F&O-shaped but not parseable by this synthetic fixture's bare
        # "symbol" column lacking a real tradingsymbol — falls to the
        # non-option `pnl` fallback: unrealised(-353500)+realised(0)) +
        # kite_cash(500000 − 0 = 500000).
        assert zg_n["nav"] == pytest.approx(500000.0 - 353500.0, abs=0.01)

        # Day N+1: the symbol has rolled off entirely — kite_positions_mtm
        # is now just the unrelated open leg (200) — but kite_cash
        # (146500) already reflects the loss having settled into real
        # cash overnight.
        assert zg_n1["cumulative_realized_pnl"] == pytest.approx(0.0, abs=0.01), (
            "confirmed-absent coverage, informational only — NOT what "
            "carries the loss forward for this Kite account; cash is"
        )
        assert zg_n1["nav"] == pytest.approx(146500.0 + 200.0, abs=0.01), (
            "kite_cash(146500) + kite_positions_mtm(200) + "
            "holdings_mtm(0) — the −353500 loss survives via cash"
        )
        assert zg_n1["nav"] == pytest.approx(zg_n["nav"] + 200.0, abs=0.01)
        assert snap_n1["understated"] == []

    @pytest.mark.asyncio
    async def test_uncovered_account_survives_rollout_via_v4_cash_inclusive_fallback(self):
        """UNCOVERED account (today: every Dhan/Groww account — no
        broker_pnl_history rows exist for them at all, confirmed via a
        live prod query): per the 2026-11-30 operator-approved fix, this
        account's `nav` uses the OLD v4 formula in full — cash INCLUDED
        — instead of the v5 formula. The −₹3,53,500 loss therefore
        SURVIVES the symbol rolling off the live positions fetch, via
        the exact mechanism v4 always used: the loss already hit real
        broker cash on the day it was realized, and that cash balance
        persists into day N+1's margins fetch.

        This test exercises TWO simulated trading days with a REAL
        margins row on both days (not an empty frame — an empty frame
        would leave cash at 0 and could not distinguish "cash is
        genuinely included" from "cash happens to be zero"):

          Day N:   position open, cash = 500000.0 (before the loss is
                   realized into cash).
          Day N+1: position gone from the live fetch entirely; cash =
                   146500.0 (500000 − 353500), reflecting the loss
                   having hit real cash overnight — exactly how v4
                   always carried this forward, pre-v5.

        An earlier version of this exact test asserted the OPPOSITE —
        that the loss was permanently GONE from `nav` on day N+1 — which
        was true of the buggy firm-wide-v5 implementation this fix
        replaces. That assertion is flipped here because it was the
        actual bug, not the intended behaviour; see nav.py's module
        docstring ("PER-ACCOUNT FORMULA CHOICE") for the full narrative.
        """
        day_n_positions_df = pd.DataFrame([
            {"account": "DH6847", "symbol": "GOLD26NOV125000PE", "quantity": 10.0,
             "unrealised": -353500.0, "realised": 0.0},
        ])
        day_n_funds_df = pd.DataFrame([
            {"account": "DH6847", "avail opening_balance": 500000.0, "util option_premium": 0.0},
        ])
        day_n1_positions_df = pd.DataFrame([
            {"account": "DH6847", "symbol": "SOMETHING_ELSE", "quantity": 10.0,
             "unrealised": 200.0, "realised": 0.0},
        ])
        day_n1_funds_df = pd.DataFrame([
            {"account": "DH6847", "avail opening_balance": 146500.0, "util option_premium": 0.0},
        ])

        async def _compute_day(funds_df, positions_df):
            with patch(
                "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["DH6847"]),
            ), patch(
                "backend.brokers.registry._broker_id_for", side_effect=_test_broker_id_for,
            ), patch(
                "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
            ), patch(
                "backend.brokers.broker_apis.fetch_margins", return_value=[funds_df],
            ), patch(
                "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
            ), patch(
                "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
            ), patch(
                "backend.brokers.broker_apis.fetch_holdings", return_value=[pd.DataFrame()],
            ), patch(
                "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
            ), patch(
                "backend.api.algo.nav._fetch_realized_pnl_phase",
                new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
            ), patch(
                "backend.api.algo.nav._fetch_pnl_coverage",
                new=AsyncMock(return_value=({}, {})),  # Dhan: confirmed no coverage
            ):
                return await compute_firm_nav()

        snap_n = await _compute_day(day_n_funds_df, day_n_positions_df)
        snap_n1 = await _compute_day(day_n1_funds_df, day_n1_positions_df)

        dh_n = snap_n["by_account"]["DH6847"]
        dh_n1 = snap_n1["by_account"]["DH6847"]

        assert dh_n["nav_formula"] == "v4_fallback"
        assert dh_n1["nav_formula"] == "v4_fallback"

        # Day N: cash(500000) + positions_mtm_v4(unrealised -353500 +
        # realised 0) + holdings_mtm(0).
        assert dh_n["nav"] == pytest.approx(500000.0 - 353500.0, abs=0.01)

        # Day N+1: the symbol has rolled off entirely — positions_mtm_v4
        # is now just the unrelated open leg (200) — but cash(146500)
        # already reflects the loss having been realized into cash.
        assert dh_n1["cumulative_realized_pnl"] == pytest.approx(0.0, abs=0.01), (
            "informational only — NOT what carries the loss forward "
            "for this uncovered account; cash is"
        )
        assert dh_n1["nav"] == pytest.approx(146500.0 + 200.0, abs=0.01), (
            "cash(146500) + positions_mtm_v4(200) + holdings_mtm(0) — "
            "the −353500 loss survives via cash, exactly like v4 always did"
        )

        # The two days' totals differ by exactly the +200 new unrealised
        # gain on the unrelated leg — the −353500 loss is already fully
        # reflected in BOTH days (day N via unrealised, day N+1 via cash)
        # and is never double-counted or re-subtracted a second time.
        assert dh_n1["nav"] == pytest.approx(dh_n["nav"] + 200.0, abs=0.01)

        # Never flagged understated for lacking coverage — see the
        # dedicated test for this above.
        assert snap_n1["understated"] == []


class TestPerAccountFormulaBranching:
    """A direct, named assertion of the per-account branching itself.

    2026-12-03 Kite real-cash NAV fix — SUPERSEDES this class's
    pre-fix name/premise ("covered excludes cash, uncovered includes
    it"), which was Defect A: a Kite account's `nav` NO LONGER excludes
    cash — it includes a SIGN-FLIPPED cash term
    (`opening_balance − option_premium`) specifically so a real option
    position's premium is never double-counted against its own
    `quantity × last_price` market-value term. Both accounts here
    carry a NONZERO premium, so the assertions below can only pass if
    the sign genuinely differs per broker — not merely coincidentally
    equal (Dhan's option_premium is 0 in this fixture specifically to
    keep its unchanged v4 arithmetic simple to verify independently;
    the premium-sign distinction is Kite-only by design, since Dhan's
    `option_premium` field has no confirmed source/semantics at all —
    see `_funds_null_cash_accounts`'s own docstring)."""

    @pytest.mark.asyncio
    async def test_kite_cash_sign_flipped_dhan_cash_unchanged(self):
        from backend.shared.helpers.utils import register_accounts
        register_accounts(["DH3747", "DH6847", "GR87DF", "ZG0790", "ZJ6294"])

        funds_df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 50000.0, "util option_premium": 1000.0},
            {"account": "DH6847", "avail opening_balance": 70000.0, "util option_premium": 0.0},
        ])
        positions_df = pd.DataFrame([
            # A REAL option-shaped symbol for ZG0790 so the
            # `quantity × last_price` branch of `_positions_kite_mtm_from_df`
            # is genuinely exercised, not the non-option `pnl` fallback.
            {"account": "ZG0790", "tradingsymbol": "NIFTY24DEC20000CE",
             "quantity": -10.0, "last_price": 15.0,
             "unrealised": 1000.0, "realised": 0.0, "pnl": 1000.0},
            {"account": "DH6847", "symbol": "Y", "quantity": 5.0, "unrealised": 2000.0, "realised": 0.0},
        ])

        with patch(
            "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790", "DH6847"]),
        ), patch(
            "backend.brokers.registry._broker_id_for", side_effect=_test_broker_id_for,
        ), patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
        ), patch(
            "backend.brokers.broker_apis.fetch_margins", return_value=[funds_df],
        ), patch(
            "backend.brokers.broker_apis.fetch_positions", return_value=[positions_df],
        ), patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
        ), patch(
            "backend.brokers.broker_apis.fetch_holdings", return_value=[pd.DataFrame()],
        ), patch(
            "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            "backend.api.algo.nav._fetch_realized_pnl_phase",
            new=AsyncMock(side_effect=_real_fetch_realized_pnl_phase),
        ), patch(
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=({}, {})),
        ):
            snap = await compute_firm_nav()

        zg = snap["by_account"]["ZG0790"]
        dh = snap["by_account"]["DH6847"]

        assert zg["nav_formula"] == "v5"
        assert dh["nav_formula"] == "v4_fallback"

        # Kite: cash is SIGN-FLIPPED (opening_balance − premium), and
        # the option row contributes quantity × last_price, NOT pnl
        # (which would double-count the premium already reflected in
        # the sign-flipped cash term).
        assert zg["cash"] == pytest.approx(51000.0, abs=0.01), (
            "informational aggregate (cash + premium) — unchanged"
        )
        assert zg["nav"] == pytest.approx(
            0.0 + (-10.0 * 15.0) + (50000.0 - 1000.0), abs=0.01,
        ), (
            "holdings_mtm(0) + kite_positions_mtm(qty(-10) × last_price(15) "
            "= -150, NOT the row's pnl of 1000) + kite_cash(opening_balance"
            "(50000) − option_premium(1000) = 49000)"
        )

        # Dhan: cash is UNCHANGED (opening_balance + premium, premium=0
        # here) and positions use the unchanged v4 ungated leg.
        assert dh["cash"] == pytest.approx(70000.0, abs=0.01)
        assert dh["nav"] == pytest.approx(70000.0 + 2000.0, abs=0.01), (
            "cash(70000) + positions_mtm_v4(2000) + holdings_mtm(0) — "
            "byte-identical to the pre-2026-12-03 v4 formula"
        )
        assert dh["nav"] - dh["cash"] == pytest.approx(2000.0, abs=0.01)


class TestComputeFirmNavPhasesRunConcurrently:
    """Regression guard for the 2026-09-27 perf fix: compute_firm_nav()'s
    three broker phases (funds/positions/holdings) used to run as three
    sequential `await`s, so a cold cache paid the SUM of three broker
    round-trips — while the frontend's separate funds/positions/holdings
    HTTP requests fetch in parallel and each pay only one. Operator:
    "loading firm nav takes more time in performance page. the other grid
    elements are loaded fast." Fixed by firing all three via
    `asyncio.gather()`. This test proves the fix structurally: three
    phases that each sleep 0.2s must complete in ~0.2s total, not ~0.6s.
    """

    @pytest.mark.asyncio
    async def test_three_broker_phases_overlap_not_sum(self):
        import time

        delay = 0.2

        # These are called via `asyncio.to_thread(fetch_X)` in the real code
        # (a SYNCHRONOUS callable run in a worker thread), not awaited
        # directly — so the mocks must be plain sync functions using
        # time.sleep, not async def + asyncio.sleep. An earlier version of
        # this test used async mocks, which asyncio.to_thread just wrapped
        # into an unawaited coroutine object (silently returned as the
        # "result" without ever sleeping) — the test passed, but for the
        # wrong reason, since the delay never actually happened.
        def _slow_margins(*_a, **_kw):
            time.sleep(delay)
            return [pd.DataFrame([{"account": "ZG0790", "avail opening_balance": 1000.0, "util option_premium": 0.0}])]

        def _slow_positions(*_a, **_kw):
            time.sleep(delay)
            return [pd.DataFrame([{"account": "ZG0790", "symbol": "X", "quantity": 0.0, "unrealised": 0.0, "realised": 0.0}])]

        def _slow_holdings(*_a, **_kw):
            time.sleep(delay)
            return [pd.DataFrame([{"account": "ZG0790", "tradingsymbol": "Y", "opening_quantity": 0.0, "cur_val": 0.0}])]

        with patch(
            "backend.api.algo.nav._resolve_conn_keys", new=AsyncMock(return_value=["ZG0790"]),
        ), patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=True,
        ), patch(
            "backend.brokers.broker_apis.fetch_margins", side_effect=_slow_margins,
        ), patch(
            "backend.brokers.broker_apis.fetch_positions", side_effect=_slow_positions,
        ), patch(
            "backend.api.helpers.snapshot_gate.is_exchange_closed_now", return_value=False,
        ), patch(
            "backend.brokers.broker_apis.fetch_holdings", side_effect=_slow_holdings,
        ), patch(
            "backend.brokers.kite_ticker.get_ticker", return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ):
            t0 = time.monotonic()
            await compute_firm_nav()
            elapsed = time.monotonic() - t0

        # Sequential would take ~3*delay (0.6s); concurrent takes ~1*delay
        # (0.2s) plus scheduling overhead. Assert well under the halfway
        # point between the two so this fails loudly if it regresses back
        # to sequential awaits.
        assert elapsed < delay * 2, (
            f"compute_firm_nav() took {elapsed:.3f}s for 3 phases each "
            f"sleeping {delay}s — expected ~{delay:.3f}s (concurrent), "
            f"not ~{delay * 3:.3f}s (sequential). Phases may have regressed "
            f"back to sequential awaits."
        )
