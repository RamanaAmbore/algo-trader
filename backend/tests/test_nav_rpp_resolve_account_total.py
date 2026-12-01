"""Unit tests for the NAV realized-P&L resolver helpers in `nav.py`.

`_rpp_colliding_masks()` and `_rpp_resolve_account_total()` were extracted
from `_fetch_realized_pnl_phase()` for cyclomatic-complexity reasons. Their
mask-collision branch and their freshness-gap `UNDERSTATED` branch were not
exercised by any test, so a regression there could silently drop prior
realized P&L from `cumulative_realized_pnl` or mis-flag an account.

These are pure functions, so the tests pass plain callables and dicts. No
broker, DB or mock objects are involved.
"""
from __future__ import annotations

from datetime import date

from backend.api.algo.nav import (
    _UNDERSTATED_TAG,
    _rpp_colliding_masks,
    _rpp_resolve_account_total,
)


def _mask(acct: str) -> str:
    """Deterministic stand-in for `mask_account`: prefixes the code."""
    return "M_" + acct


class TestRppCollidingMasks:
    def test_distinct_masks_produce_no_collision(self):
        result = _rpp_colliding_masks(["AAA1", "BBB2"], _mask)
        assert result == set(), f"expected no collisions, got {result!r}"

    def test_two_accounts_sharing_a_mask_are_reported(self):
        # A mask function that collapses both accounts to the same form.
        collapse = lambda a: "SAME"  # noqa: E731
        result = _rpp_colliding_masks(["AAA1", "BBB2"], collapse)
        assert result == {"SAME"}, f"expected {{'SAME'}}, got {result!r}"

    def test_total_and_blank_accounts_are_ignored(self):
        collapse = lambda a: "SAME"  # noqa: E731
        # Only one real account remains after skipping TOTAL and "", so no
        # collision is possible.
        result = _rpp_colliding_masks(["TOTAL", "", "AAA1"], collapse)
        assert result == set(), f"expected no collisions, got {result!r}"

    def test_mask_exception_falls_back_to_raw_account(self):
        def boom(a):
            raise ValueError("registry not populated")

        # Both raw codes differ, so the fallback keeps them distinct.
        result = _rpp_colliding_masks(["AAA1", "BBB2"], boom)
        assert result == set(), f"expected raw-code fallback to avoid collision, got {result!r}"


class TestRppResolveAccountTotal:
    TODAY = date(2026, 11, 27)

    def test_mask_collision_falls_back_to_today_and_is_flagged(self):
        errors: list[str] = []
        value, covered = _rpp_resolve_account_total(
            acct="AAA1", today_leg=123.0, mask_account=_mask,
            colliding_masks={"M_AAA1"}, cumulative_by_mask={"M_AAA1": 9999.0},
            latest_end_by_mask={"M_AAA1": self.TODAY}, today=self.TODAY,
            errors=errors,
        )
        assert (value, covered) == (123.0, False), (
            f"collision must fall back to today's leg uncovered, got {(value, covered)!r}"
        )
        assert len(errors) == 1 and errors[0].startswith(_UNDERSTATED_TAG), (
            f"collision must be flagged UNDERSTATED exactly once, got {errors!r}"
        )
        assert "shares an identical masked account form" in errors[0], (
            f"collision error must name the mask collision, got {errors[0]!r}"
        )

    def test_no_coverage_at_all_is_deliberate_and_not_flagged(self):
        errors: list[str] = []
        value, covered = _rpp_resolve_account_total(
            acct="DH6847", today_leg=50.0, mask_account=_mask,
            colliding_masks=set(), cumulative_by_mask={}, latest_end_by_mask={},
            today=self.TODAY, errors=errors,
        )
        assert (value, covered) == (50.0, False), (
            f"uncovered broker must use the v4 fallback, got {(value, covered)!r}"
        )
        assert errors == [], f"deliberate no-coverage must not be flagged, got {errors!r}"

    def test_coverage_query_failure_is_flagged_understated(self):
        errors: list[str] = []
        value, covered = _rpp_resolve_account_total(
            acct="ZG0790", today_leg=40.0, mask_account=_mask,
            colliding_masks=set(), cumulative_by_mask={}, latest_end_by_mask={},
            today=self.TODAY, errors=errors, coverage_query_failed=True,
        )
        assert (value, covered) == (40.0, False), (
            f"failed coverage query must fall back uncovered, got {(value, covered)!r}"
        )
        assert len(errors) == 1 and "coverage query failed" in errors[0], (
            f"transient coverage failure must be flagged, got {errors!r}"
        )

    def test_fully_covered_through_today_returns_base_without_today_leg(self):
        errors: list[str] = []
        value, covered = _rpp_resolve_account_total(
            acct="ZG0790", today_leg=40.0, mask_account=_mask,
            colliding_masks=set(), cumulative_by_mask={"M_ZG0790": 1000.0},
            latest_end_by_mask={"M_ZG0790": self.TODAY}, today=self.TODAY,
            errors=errors,
        )
        assert (value, covered) == (1000.0, True), (
            f"coverage through today must use the stored base only, got {(value, covered)!r}"
        )
        assert errors == [], f"fully covered account must not be flagged, got {errors!r}"

    def test_covered_with_missing_sessions_is_flagged_and_adds_today(self):
        errors: list[str] = []
        # Coverage ends Tue 24 Nov; today is Fri 27 Nov. Wed 25 and Thu 26
        # are real weekday sessions that are not yet synced.
        value, covered = _rpp_resolve_account_total(
            acct="ZG0790", today_leg=40.0, mask_account=_mask,
            colliding_masks=set(), cumulative_by_mask={"M_ZG0790": 1000.0},
            latest_end_by_mask={"M_ZG0790": date(2026, 11, 24)}, today=self.TODAY,
            errors=errors,
        )
        assert (value, covered) == (1040.0, True), (
            f"covered account must add today's leg to base, got {(value, covered)!r}"
        )
        assert len(errors) == 1, f"expected exactly one freshness-gap flag, got {errors!r}"
        assert errors[0].startswith(_UNDERSTATED_TAG), f"freshness gap must be UNDERSTATED, got {errors[0]!r}"
        assert "2 trading session(s)" in errors[0], (
            f"expected the count of 2 missing sessions in the message, got {errors[0]!r}"
        )

    def test_covered_across_a_weekend_only_is_not_flagged(self):
        errors: list[str] = []
        # Coverage ends Fri 27 Nov (a Friday) and today is Mon 30 Nov.
        # Only Sat/Sun lie between, so nothing is missing.
        value, covered = _rpp_resolve_account_total(
            acct="ZG0790", today_leg=40.0, mask_account=_mask,
            colliding_masks=set(), cumulative_by_mask={"M_ZG0790": 1000.0},
            latest_end_by_mask={"M_ZG0790": date(2026, 11, 27)}, today=date(2026, 11, 30),
            errors=errors,
        )
        assert (value, covered) == (1040.0, True), (
            f"weekend-only gap must still add today's leg, got {(value, covered)!r}"
        )
        assert errors == [], f"a weekend is not a missed session, got {errors!r}"

    def test_mask_exception_uses_raw_account_for_lookup(self):
        def boom(a):
            raise ValueError("registry not populated")

        errors: list[str] = []
        value, covered = _rpp_resolve_account_total(
            acct="RAW1", today_leg=5.0, mask_account=boom,
            colliding_masks=set(), cumulative_by_mask={"RAW1": 77.0},
            latest_end_by_mask={"RAW1": self.TODAY}, today=self.TODAY,
            errors=errors,
        )
        assert (value, covered) == (77.0, True), (
            f"lookup must fall back to the raw account code, got {(value, covered)!r}"
        )
