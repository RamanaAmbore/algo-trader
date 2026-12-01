"""Unit tests for the `nav_by_account()` extraction helpers
(backend/api/routes/nav.py) — pins the pure, synchronous pieces that were
pulled out of that route handler during the 2026-11-30 CC-gate refactor
(D/23 -> A/4). The route's own end-to-end behaviour (masking, trader
scoping, partner block, error propagation, the TOTAL-row "mixed" rule)
stays covered by `test_nav_by_account_route.py` — these tests only pin
each extracted helper's own narrower contract so a future edit to one
helper can't silently break the aggregate behaviour those route tests
already check.
"""

from __future__ import annotations

from backend.api.routes.nav import (
    NavByAccountRow,
    _nav_build_total_row,
    _nav_mask_errors,
    _nav_total_formula,
)


def _row(**kw) -> NavByAccountRow:
    base = dict(
        account="X", cash=0.0, pos_m2m=0.0, holdings_mtm=0.0, nav=0.0,
        cumulative_realized_pnl=0.0, nav_formula="",
    )
    base.update(kw)
    return NavByAccountRow(**base)


class TestNavTotalFormula:
    def test_no_rows_gives_empty_string(self):
        assert _nav_total_formula([]) == ""

    def test_all_blank_formulas_gives_empty_string(self):
        rows = [_row(nav_formula=""), _row(nav_formula="")]
        assert _nav_total_formula(rows) == ""

    def test_single_shared_formula_is_returned_verbatim(self):
        rows = [_row(nav_formula="v5"), _row(nav_formula="v5")]
        assert _nav_total_formula(rows) == "v5"

    def test_two_distinct_formulas_give_mixed(self):
        rows = [_row(nav_formula="v5"), _row(nav_formula="v4_fallback")]
        assert _nav_total_formula(rows) == "mixed"

    def test_blanks_ignored_alongside_one_real_formula(self):
        rows = [_row(nav_formula=""), _row(nav_formula="v4_fallback")]
        assert _nav_total_formula(rows) == "v4_fallback"


class TestNavBuildTotalRow:
    def test_empty_rows_returns_none(self):
        assert _nav_build_total_row([]) is None

    def test_sums_fields_and_rounds(self):
        rows = [
            _row(cash=1.005, pos_m2m=2.0, holdings_mtm=3.0, nav=6.0,
                 cumulative_realized_pnl=0.5, nav_formula="v5"),
            _row(cash=1.005, pos_m2m=0.0, holdings_mtm=0.0, nav=1.0,
                 cumulative_realized_pnl=0.0, nav_formula="v5"),
        ]
        total = _nav_build_total_row(rows)
        assert total is not None
        assert total.account == "TOTAL"
        assert total.cash == 2.01
        assert total.nav == 7.0
        assert total.nav_formula == "v5"


class TestNavMaskErrors:
    def test_admin_gets_errors_unchanged(self):
        errs = ["margins: DH6847 fetch failed"]
        assert _nav_mask_errors(errs, admin=True) is errs

    def test_non_admin_gets_account_codes_masked(self):
        errs = ["margins: DH6847 fetch failed, no last-known-good available"]
        masked = _nav_mask_errors(errs, admin=False)
        assert len(masked) == 1
        assert "DH6847" not in masked[0]
        assert "fetch failed" in masked[0]
