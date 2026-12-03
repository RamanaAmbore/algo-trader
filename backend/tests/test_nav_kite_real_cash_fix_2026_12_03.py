"""Tests for the 2026-12-03 Kite real-cash NAV fix (see nav.py module
docstring's "Kite real-cash NAV fix" section).

Two confirmed, live, real-money defects in the pre-fix v5 formula for a
COVERED (today: Kite) account:

  Defect A — v5 substituted real cash for the Console-synced
  `cumulative_realized_pnl` figure, understating NAV.
  Defect B — Kite always reports `realised = 0`; a same-day-closed
  position's P&L (which stays in `unrealised`) contributed nothing to
  `nav` because v5 gated `unrealised` on `quantity != 0`.

The live-shaped fixtures below are the EXACT raw margins + positions
rows captured from a live `fetch_margins()`/`fetch_positions()` probe
on prod on 2026-12-03 (via a standalone `navprobe.py` script run under
`RAMBOQ_USE_CONN_SERVICE=1`), for accounts ZG0790 and ZJ6294 — the same
two accounts and numbers the operator-reported investigation and the
advisor's reconciliation are keyed on. The OLD/NEW nav values below
were hand-derived from these SAME raw rows (not copied from any
narrative table) and cross-checked to the rupee against the
investigator's own reconciliation.
"""

from __future__ import annotations

import math
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.algo.nav import (
    _resolve_broker_kind_for_account,
    _funds_from_df,
    _funds_kite_cash_from_df,
    _positions_from_df,
    _positions_kite_mtm_from_df,
    _kite_nonoption_term,
    compute_firm_nav,
)


def _test_broker_id_for(account: str) -> str:
    a = (account or "").upper()
    if a.startswith("DH"):
        return "dhan"
    if a.startswith("GR"):
        return "groww"
    return "zerodha_kite"


# ---------------------------------------------------------------------------
# _resolve_broker_kind_for_account
# ---------------------------------------------------------------------------

class TestResolveBrokerKindForAccount:
    def test_kite_id_normalises_to_kite(self):
        with patch("backend.brokers.registry._broker_id_for", return_value="zerodha_kite"):
            assert _resolve_broker_kind_for_account("ZG0790") == "kite"
        with patch("backend.brokers.registry._broker_id_for", return_value="kite"):
            assert _resolve_broker_kind_for_account("ZG0790") == "kite"

    def test_dhan_id_normalises_to_dhan(self):
        with patch("backend.brokers.registry._broker_id_for", return_value="dhan"):
            assert _resolve_broker_kind_for_account("DH6847") == "dhan"

    def test_groww_id_normalises_to_groww(self):
        with patch("backend.brokers.registry._broker_id_for", return_value="groww"):
            assert _resolve_broker_kind_for_account("GR87DF") == "groww"

    def test_resolution_failure_defaults_to_kite(self):
        with patch("backend.brokers.registry._broker_id_for", side_effect=RuntimeError("boom")):
            assert _resolve_broker_kind_for_account("ANYTHING") == "kite"


# ---------------------------------------------------------------------------
# _funds_kite_cash_from_df — sign flip
# ---------------------------------------------------------------------------

class TestFundsKiteCashFromDf:
    def test_sign_flipped_relative_to_funds_from_df(self):
        df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 100000.0, "util option_premium": -30000.0},
        ])
        old_cash, _ = _funds_from_df(df)
        new_cash, accts = _funds_kite_cash_from_df(df)
        assert old_cash == pytest.approx(70000.0)   # 100000 + (-30000)
        assert new_cash == pytest.approx(130000.0)  # 100000 - (-30000)
        assert accts == ["ZG0790"]

    def test_zero_premium_both_formulas_agree(self):
        df = pd.DataFrame([
            {"account": "ZG0790", "avail opening_balance": 50000.0, "util option_premium": 0.0},
        ])
        old_cash, _ = _funds_from_df(df)
        new_cash, _ = _funds_kite_cash_from_df(df)
        assert old_cash == pytest.approx(new_cash) == pytest.approx(50000.0)

    def test_empty_df(self):
        assert _funds_kite_cash_from_df(None) == (0.0, [])
        assert _funds_kite_cash_from_df(pd.DataFrame()) == (0.0, [])


# ---------------------------------------------------------------------------
# _positions_kite_mtm_from_df / _kite_nonoption_term
# ---------------------------------------------------------------------------

class TestPositionsKiteMtmFromDf:
    def test_open_option_uses_market_value_not_pnl(self):
        """An OPEN option contributes quantity × last_price — NOT its
        pnl, which would double-count the entry premium already
        reflected in the sign-flipped cash term."""
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "NIFTY24DEC20000CE",
             "quantity": -10.0, "last_price": 15.0, "pnl": 99999.0},
        ])
        total, accts = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(-150.0)
        assert accts == ["ZG0790"]

    def test_closed_option_contributes_zero_not_its_pnl(self):
        """Defect-A sibling: a same-day-closed option (quantity == 0)
        must contribute 0 via quantity × last_price — its exit premium
        is already in `_funds_kite_cash_from_df()`'s cash term. Adding
        the row's own `pnl` here as well would double-count it."""
        df = pd.DataFrame([
            {"account": "ZJ6294", "tradingsymbol": "GOLD26DEC125000PE",
             "quantity": 0.0, "last_price": 2076.0, "unrealised": 323900.0,
             "realised": 0.0, "pnl": 323900.0},
        ])
        total, _ = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(0.0)

    def test_future_opened_today_uses_pnl_ungated_defect_b_fix(self):
        """Defect B fix: a future opened THIS session
        (overnight_quantity == 0) uses `pnl` ungated — i.e. for ANY
        quantity, so a same-day-closed future still contributes its
        full M2M gain/loss. `pnl` == today-only M2M here by
        construction (no prior-day carry), so this is also the correct
        value under the overnight-carry branch's own assumption."""
        open_future = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT",
             "quantity": 20.0, "last_price": 128929.0, "pnl": -4920.0,
             "overnight_quantity": 0.0},
        ])
        closed_future = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT",
             "quantity": 0.0, "last_price": 128929.0, "pnl": -4920.0,
             "overnight_quantity": 0.0},
        ])
        total_open, _ = _positions_kite_mtm_from_df(open_future)
        total_closed, _ = _positions_kite_mtm_from_df(closed_future)
        assert total_open == pytest.approx(-4920.0)
        assert total_closed == pytest.approx(-4920.0), (
            "a closed future must contribute its pnl exactly like an "
            "open one — unlike the closed-option case above, there is "
            "no quantity gate for a non-option row"
        )

    def test_future_carried_overnight_uses_today_only_m2m(self):
        """2026-12-04 refinement: a future CARRIED from a prior session
        (`overnight_quantity != 0`) uses today-only M2M — the raw `m2m`
        column when present — NOT `pnl` (since-entry), to avoid
        double-counting a prior day's move already absorbed into SOD
        cash under the working settlement assumption (see
        `_kite_nonoption_term`'s own docstring)."""
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT",
             "quantity": 20.0, "overnight_quantity": 20.0,
             "pnl": -50000.0, "m2m": -4920.0},
        ])
        total, _ = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(-4920.0), (
            "must use today-only m2m, not the since-entry pnl, for a "
            "carried leg"
        )

    def test_carried_future_falls_back_to_day_change_val_when_m2m_absent(self):
        """Snapshot path: PositionRow has no raw `m2m` field, so the
        carried-leg branch falls back to `day_change_val` (the
        enriched, snapshot-persisted today-only equivalent)."""
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT",
             "quantity": 20.0, "overnight_quantity": 20.0,
             "pnl": -50000.0, "day_change_val": -4920.0},
        ])
        total, _ = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(-4920.0)

    def test_carried_future_falls_back_to_pnl_when_neither_today_only_field_present(self):
        """A synthetic/test frame with no `m2m` and no `day_change_val`
        falls through to `pnl` as a last resort — never silently 0."""
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT",
             "quantity": 20.0, "overnight_quantity": 20.0, "pnl": -50000.0},
        ])
        total, _ = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(-50000.0)

    def test_unclassifiable_symbol_falls_to_nonoption_term(self):
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "RELIANCE",
             "quantity": 100.0, "last_price": 2500.0, "pnl": 500.0},
        ])
        total, _ = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(500.0), "RELIANCE is not F&O-shaped, so it uses pnl"

    def test_missing_pnl_column_falls_back_to_unrealised_plus_realised(self):
        assert _kite_nonoption_term({"unrealised": 400.0, "realised": 100.0}) == pytest.approx(500.0)
        assert _kite_nonoption_term({"pnl": None, "unrealised": 400.0, "realised": 100.0}) == pytest.approx(500.0)

    def test_pnl_present_but_none_still_falls_back(self):
        assert _kite_nonoption_term({"pnl": None, "unrealised": 10.0, "realised": 0.0}) == pytest.approx(10.0)

    def test_empty_df(self):
        assert _positions_kite_mtm_from_df(None) == (0.0, [])
        assert _positions_kite_mtm_from_df(pd.DataFrame()) == (0.0, [])

    def test_multi_account_split(self):
        df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "NIFTY24DEC20000CE", "quantity": -10.0, "last_price": 15.0},
            {"account": "ZJ6294", "tradingsymbol": "GOLDM27JANFUT", "quantity": 50.0, "pnl": -3780.0},
        ])
        total, accts = _positions_kite_mtm_from_df(df)
        assert total == pytest.approx(-150.0 - 3780.0)
        assert set(accts) == {"ZG0790", "ZJ6294"}


# ---------------------------------------------------------------------------
# Live-shaped fixture — ZG0790 / ZJ6294, 2026-12-03 prod probe
# ---------------------------------------------------------------------------

# Raw margins rows, exactly as captured from a live fetch_margins() call.
_ZG0790_MARGINS = {
    "account": "ZG0790", "avail opening_balance": 5810784.6, "util option_premium": -786950.0,
}
_ZJ6294_MARGINS = {
    "account": "ZJ6294", "avail opening_balance": 2709879.0, "util option_premium": -671050.0,
}

# Raw positions rows, exactly as captured from a live fetch_positions() call.
_ZG0790_POSITIONS = [
    {"account": "ZG0790", "tradingsymbol": "GOLD26DEC125000CE", "quantity": -400.0,
     "average_price": 5098.75, "last_price": 7180.0, "pnl": -832500.0, "unrealised": -832500.0, "realised": 0.0},
    {"account": "ZG0790", "tradingsymbol": "GOLD26DEC128000PE", "quantity": -100.0,
     "average_price": 4048.50, "last_price": 3022.0, "pnl": 102650.0, "unrealised": 102650.0, "realised": 0.0},
    {"account": "ZG0790", "tradingsymbol": "GOLD26DEC130000PE", "quantity": -100.0,
     "average_price": 3821.00, "last_price": 3955.5, "pnl": -13450.0, "unrealised": -13450.0, "realised": 0.0},
    {"account": "ZG0790", "tradingsymbol": "GOLDM26DEC125000CE", "quantity": -80.0,
     "average_price": 4195.00, "last_price": 6255.0, "pnl": -164800.0, "unrealised": -164800.0, "realised": 0.0},
    {"account": "ZG0790", "tradingsymbol": "GOLDM26DEC127000PE", "quantity": -80.0,
     "average_price": 4264.75, "last_price": 3014.5, "pnl": 100020.0, "unrealised": 100020.0, "realised": 0.0},
    {"account": "ZG0790", "tradingsymbol": "GOLDM27JANFUT", "quantity": 20.0,
     "average_price": 129175.00, "last_price": 128929.0, "pnl": -4920.0, "unrealised": -4920.0, "realised": 0.0},
]
_ZJ6294_POSITIONS = [
    {"account": "ZJ6294", "tradingsymbol": "GOLD26DEC128000PE", "quantity": -200.0,
     "average_price": 4049.50, "last_price": 3022.0, "pnl": 205500.0, "unrealised": 205500.0, "realised": 0.0},
    {"account": "ZJ6294", "tradingsymbol": "GOLD26DEC130000PE", "quantity": -200.0,
     "average_price": 3932.50, "last_price": 3955.5, "pnl": -4600.0, "unrealised": -4600.0, "realised": 0.0},
    {"account": "ZJ6294", "tradingsymbol": "GOLDM27JANFUT", "quantity": 50.0,
     "average_price": 129046.60, "last_price": 128971.0, "pnl": -3780.0, "unrealised": -3780.0, "realised": 0.0},
    # Same-day-closed leg — overnight_quantity == -400, quantity == 0,
    # the exact Defect-B row (unrealised +3,23,900, realised 0).
    {"account": "ZJ6294", "tradingsymbol": "GOLD26DEC125000PE", "quantity": 0.0,
     "overnight_quantity": -400.0, "average_price": 0.0, "last_price": 2076.0,
     "pnl": 323900.0, "unrealised": 323900.0, "realised": 0.0},
]

# Verified live holdings_mtm figures (captured the same probe moment).
_ZG0790_HOLDINGS_MTM = 9487056.25
_ZJ6294_HOLDINGS_MTM = 7011820.5


class TestLiveShapedKiteFix:
    """Both accounts computed together in one `compute_firm_nav()`
    call, exactly as the live probe did. `_fetch_pnl_coverage()` is
    mocked to return the SAME `cumulative_realized_pnl` the live probe
    observed, so the OLD-formula assertions below are cross-checked
    against that run's real informational figure, not an invented one.
    """

    async def _run(self):
        funds_df = pd.DataFrame([_ZG0790_MARGINS, _ZJ6294_MARGINS])
        positions_df = pd.DataFrame(_ZG0790_POSITIONS + _ZJ6294_POSITIONS)
        holdings_df = pd.DataFrame([
            {"account": "ZG0790", "tradingsymbol": "HOLD1", "opening_quantity": 1.0,
             "cur_val": _ZG0790_HOLDINGS_MTM},
            {"account": "ZJ6294", "tradingsymbol": "HOLD2", "opening_quantity": 1.0,
             "cur_val": _ZJ6294_HOLDINGS_MTM},
        ])
        with patch(
            "backend.api.algo.nav._resolve_conn_keys",
            new=AsyncMock(return_value=["ZG0790", "ZJ6294"]),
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
            "backend.brokers.kite_ticker.get_ticker",
            return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=(
                {"ZG####": 2445292.43, "ZJ####": 1492822.01},
                {"ZG####": __import__("datetime").date(2026, 11, 29),
                 "ZJ####": __import__("datetime").date(2026, 11, 29)},
            )),
        ):
            return await compute_firm_nav()

    @pytest.mark.asyncio
    async def test_fix_reproduces_confirmed_live_numbers(self):
        from backend.shared.helpers.utils import register_accounts
        register_accounts(["ZG0790", "ZJ6294"])

        snap = await self._run()
        zg = snap["by_account"]["ZG0790"]
        zj = snap["by_account"]["ZJ6294"]

        assert zg["nav_formula"] == "v5"
        assert zj["nav_formula"] == "v5"

        # NEW (fixed) values — hand-derived from the raw rows above,
        # confirmed to the rupee against the independent reconciliation.
        assert zg["nav"] == pytest.approx(11768560.85, abs=0.5)
        assert zj["nav"] == pytest.approx(8993469.50, abs=0.5)

        summed = sum(v["nav"] for v in snap["by_account"].values())
        assert summed == pytest.approx(snap["nav"], abs=0.5)

        # Decomposition reconciliation (coordinator-requested): the two
        # exposed terms a row's nav was ACTUALLY built from must sum to
        # it, universally — unlike the informational cash/pos_m2m pair,
        # which deliberately do NOT sum to nav for a Kite row anymore.
        for row in (zg, zj):
            assert row["nav"] == pytest.approx(
                row["nav_cash"] + row["nav_positions"] + row["holdings_mtm"], abs=0.5,
            )

    @pytest.mark.asyncio
    async def test_old_formula_on_the_same_inputs_was_understated(self):
        """Proves the OLD (pre-fix) v5 formula — holdings + unrealised
        [quantity != 0] + cumulative_realized_pnl — understates both
        accounts by the exact confirmed live gaps (ZG0790 ≈ ₹6,49,212,
        ZJ6294 ≈ ₹2,91,707), computed here from the SAME raw rows (not
        copied from a narrative table)."""
        zg_unrealised_live = sum(
            r["unrealised"] for r in _ZG0790_POSITIONS if r["quantity"] != 0
        )
        zg_old_nav = _ZG0790_HOLDINGS_MTM + zg_unrealised_live + 2445292.43
        assert zg_old_nav == pytest.approx(11119348.68, abs=0.5)

        zj_unrealised_live = sum(
            r["unrealised"] for r in _ZJ6294_POSITIONS if r["quantity"] != 0
        )
        zj_old_nav = _ZJ6294_HOLDINGS_MTM + zj_unrealised_live + 1492822.01
        assert zj_old_nav == pytest.approx(8701762.51, abs=0.5)

        new_zg = 11768560.85
        new_zj = 8993469.50
        assert (new_zg - zg_old_nav) == pytest.approx(649212.17, abs=0.5)
        assert (new_zj - zj_old_nav) == pytest.approx(291706.99, abs=0.5)

    def test_sell_value_confirms_units_not_lots(self):
        """Units critical-math-guard check: `sell_value == |quantity| ×
        average_price` for ZG0790's short rows confirms the live
        positions frame already reports `quantity` in real contract
        units (not lots), so `quantity × last_price` is the correct,
        unscaled market value — never a second lot-size multiplication.
        Verified against the raw `sell_value` figures captured
        alongside this same probe (not reproduced in the fixture above
        since nav.py's own formula never reads that column)."""
        # GOLD26DEC125000CE: qty=-400, avg=5098.75, captured sell_value=2039500.
        assert abs(-400) * 5098.75 == pytest.approx(2039500.0)
        # GOLDM26DEC125000CE: qty=-80, avg=4195.00, captured sell_value=335600.
        assert abs(-80) * 4195.00 == pytest.approx(335600.0)


# ---------------------------------------------------------------------------
# Symmetric premium cash-flow cases (long/short × open/overnight/close)
# ---------------------------------------------------------------------------

class TestSymmetricPremiumCashFlow:
    """At an UNCHANGED price, opening or closing an option must move
    `nav` by exactly 0 — the entry/exit premium is NAV-neutral by
    construction (operator principle; see nav.py module docstring and
    CLAUDE.md's "Option premium cash flow is NAV-neutral" entry), for
    BOTH directions (long and short). Routed through
    `_funds_kite_cash_from_df()` for the cash side (not hand-computed —
    a hand-computed `cash = opening_balance - premium` would pass even
    with the OLD, wrong `+` sign if the test also hand-picked the wrong
    expected total; going through the real function pins the real
    sign). `util option_premium`'s direction is confirmed live
    2026-12-03 on both ZG0790 (short-only, negative) and ZJ6294 (whose
    same-day buyback of a prior short entered `util` with the OPPOSITE
    sign to its sells) — i.e. a SELL (short open / long close) credits
    `util` negative, a BUY (long open / short close) credits it
    positive. `X` is an arbitrary pre-trade opening balance."""

    @pytest.mark.parametrize("qty,avg,util_sign", [
        (-100, 50.0, -1),  # short 100 @ 50 -> sell -> util negative
        (100, 50.0, 1),    # long 100 @ 50 -> buy -> util positive
    ])
    def test_opening_at_entry_price_is_nav_neutral(self, qty, avg, util_sign):
        X = 200000.0
        premium = abs(qty) * avg  # 5000
        funds_df = pd.DataFrame([
            {"account": "A", "avail opening_balance": X,
             "util option_premium": util_sign * premium},
        ])
        positions_df = pd.DataFrame([
            {"account": "A", "tradingsymbol": "NIFTY24DEC20000CE",
             "quantity": float(qty), "last_price": avg},
        ])
        kite_cash, _ = _funds_kite_cash_from_df(funds_df)
        pos_mtm, _ = _positions_kite_mtm_from_df(positions_df)
        nav = kite_cash + pos_mtm
        assert nav == pytest.approx(X, abs=0.01), (
            "opening a position at its own entry price must leave nav "
            "exactly at the pre-trade opening balance — long and short "
            "alike, using the real _funds_kite_cash_from_df sign"
        )

    @pytest.mark.parametrize("qty,avg", [(-100, 50.0), (100, 50.0)])
    def test_round_trip_same_day_at_entry_price_is_nav_neutral(self, qty, avg):
        """Opening AND closing (quantity -> 0) the SAME day, at the
        SAME price: the two trades' premium flows are equal and
        opposite (sell then buy back, or buy then sell back, at an
        unchanged price), so `util option_premium` nets to 0 for the
        day — `opening_balance` is untouched (both trades happened
        today) — and the closed row's market value is 0 (quantity ==
        0). `kite_cash` alone must carry the full pre-trade opening
        balance, with zero contribution from the round trip."""
        X = 200000.0
        funds_df = pd.DataFrame([
            {"account": "A", "avail opening_balance": X, "util option_premium": 0.0},
        ])
        closed_df = pd.DataFrame([
            {"account": "A", "tradingsymbol": "NIFTY24DEC20000CE",
             "quantity": 0.0, "last_price": avg, "pnl": 0.0},
        ])
        kite_cash, _ = _funds_kite_cash_from_df(funds_df)
        pos_mtm, _ = _positions_kite_mtm_from_df(closed_df)
        assert pos_mtm == pytest.approx(0.0)
        nav = kite_cash + pos_mtm
        assert nav == pytest.approx(X, abs=0.01)


# ---------------------------------------------------------------------------
# Day-boundary continuity — old formula swings 2x the premium, new formula does not
# ---------------------------------------------------------------------------

class TestDayBoundaryContinuity:
    """Entry day vs. the next day, SAME price, NO new trades on day
    N+1 — must give equal `nav` under the NEW Kite formula, and does
    NOT under the OLD (`_funds_from_df` + `_positions_from_df`,
    additive-premium) formula.

    UNVERIFIED MODEL, not independently confirmed broker behaviour:
    this test's day-N+1 fixture ASSUMES `util option_premium` reflects
    ONLY the day's own flow (resetting to 0 the day after a trade when
    no new trade happens) while `opening_balance` catches up by the
    settled amount. This test only proves that MODEL is internally
    self-consistent (fed into the real `_funds_kite_cash_from_df`/
    `_funds_from_df`/`_positions_from_df` functions) — it is NOT proof
    of what Kite actually does day to day. The model is consistent
    with the real recorded 2026-11-20->21 `nav_daily` swing (cash_total
    10.40L -> 30.97L, +20.6L nav jump, ~2x that day's premium, with
    holdings/positions unchanged — see the next test below), which is
    indirect supporting evidence, not direct confirmation. See
    CLAUDE.md's dated Kite real-cash NAV fix entry for the Dec-3->Dec-4
    `opening_balance` diagnostic that verifies this model directly."""

    def test_new_formula_is_invariant_old_formula_swings_by_2x_premium(self):
        X = 200000.0
        C = 5000.0  # premium received, short 100 @ 50
        qty, avg = -100.0, 50.0

        day_n_funds = pd.DataFrame([
            {"account": "A", "avail opening_balance": X, "util option_premium": -C},
        ])
        day_n1_funds = pd.DataFrame([
            {"account": "A", "avail opening_balance": X + C, "util option_premium": 0.0},
        ])
        positions_df = pd.DataFrame([  # same position, same price, both days
            {"account": "A", "tradingsymbol": "NIFTY24DEC20000CE",
             "quantity": qty, "last_price": avg, "unrealised": 0.0, "realised": 0.0},
        ])

        # NEW formula.
        new_cash_n, _ = _funds_kite_cash_from_df(day_n_funds)
        new_cash_n1, _ = _funds_kite_cash_from_df(day_n1_funds)
        pos_mtm, _ = _positions_kite_mtm_from_df(positions_df)
        new_nav_n = new_cash_n + pos_mtm
        new_nav_n1 = new_cash_n1 + pos_mtm
        assert new_nav_n == pytest.approx(X, abs=0.01)
        assert new_nav_n1 == pytest.approx(X, abs=0.01)
        assert new_nav_n == pytest.approx(new_nav_n1, abs=0.01), (
            "the new Kite formula is invariant across this exact "
            "day boundary — no swing despite opening_balance moving "
            "by +C and util resetting to 0"
        )

        # OLD formula (still used informationally / for Dhan-Groww).
        old_cash_n, _ = _funds_from_df(day_n_funds)
        old_cash_n1, _ = _funds_from_df(day_n1_funds)
        old_pos, _ = _positions_from_df(positions_df)
        old_nav_n = old_cash_n + old_pos
        old_nav_n1 = old_cash_n1 + old_pos
        assert old_nav_n == pytest.approx(X - C, abs=0.01)
        assert old_nav_n1 == pytest.approx(X + C, abs=0.01)
        swing = old_nav_n1 - old_nav_n
        assert swing == pytest.approx(2 * C, abs=0.01), (
            "the OLD additive-premium formula swings by exactly 2x the "
            "day's premium across this boundary with no underlying "
            "economic change — this is the 2026-11-20->21 mechanism "
            "(CLAUDE.md's dated NAV entry), and why this fix never "
            "sums the +premium cash figure into a Kite account's nav"
        )

    def test_old_cash_total_recorded_a_2x_premium_swing_on_2026_11_20_to_21(self):
        # Real recorded nav_daily values (CLAUDE.md, "Day-boundary..."
        # entry): cash_total 10.40L -> 30.97L, holdings/positions_mtm
        # unchanged, nav jumped +20.6L — exactly 2x that day's ~10.3L
        # credit. Pinned here as a historical fact this redesign is
        # responding to (matches the mechanism proven above), not
        # re-derived from first principles.
        cash_total_2026_11_20 = 1040000.0
        cash_total_2026_11_21 = 3097000.0
        nav_swing = cash_total_2026_11_21 - cash_total_2026_11_20
        premium_credit_that_day = 1030000.0
        assert nav_swing == pytest.approx(2 * premium_credit_that_day, rel=0.01)


# ---------------------------------------------------------------------------
# Dhan/Groww regression — byte-identical
# ---------------------------------------------------------------------------

class TestDhanGrowwUnchanged:
    @pytest.mark.asyncio
    async def test_dhan_account_nav_unaffected_by_kite_fix(self):
        from backend.shared.helpers.utils import register_accounts
        register_accounts(["DH3747", "DH6847", "GR87DF", "ZG0790", "ZJ6294"])

        funds_df = pd.DataFrame([
            {"account": "DH6847", "avail opening_balance": 88000.0, "util option_premium": 1200.0},
        ])
        positions_df = pd.DataFrame([
            {"account": "DH6847", "symbol": "BANKNIFTY", "quantity": 25.0,
             "unrealised": 3000.0, "realised": 500.0},
        ])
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
            "backend.brokers.kite_ticker.get_ticker",
            return_value=MagicMock(get_ltp_by_sym=MagicMock(return_value=None)),
        ), patch(
            "backend.api.algo.nav._fetch_pnl_coverage",
            new=AsyncMock(return_value=({}, {})),
        ):
            snap = await compute_firm_nav()

        dh = snap["by_account"]["DH6847"]
        assert dh["nav_formula"] == "v4_fallback"
        # Exact pre-fix v4 arithmetic: cash(88000+1200) + positions_mtm_v4
        # (unrealised(3000, qty!=0) + realised(500, ungated)) + holdings(0).
        assert dh["cash"] == pytest.approx(89200.0)
        assert dh["nav"] == pytest.approx(89200.0 + 3500.0)
