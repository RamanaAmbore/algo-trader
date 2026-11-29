"""Tests for the per-segment Net addition to
`backend.api.algo.pnl_history.get_pnl_by_account_month()` — the
2026-11-29 Performance page "Historical Performance" flat-table redesign
(operator, verbatim: "account, month, gross commodity, net commodity,
gross f&o, net f&o, gross equity, net equity, total columns with
values").

Two layers:
  1. `TestPamFilterSegmentDict` / `TestPamBuildSegmentNetCells` — direct
     unit tests of the two new PURE functions (no I/O). This is the
     real logic under test.
  2. `TestGetPnlByAccountMonthSegmentNetCells` — an integration-style
     test of `get_pnl_by_account_month()` itself, exercising the real,
     unmodified function body end to end. `_pam_execute()` — the ONE
     chokepoint every real DB round-trip in this module's call tree
     goes through — is replaced with a deterministic `AsyncMock` whose
     `side_effect` returns canned rows in the exact order the real
     function issues its three queries (main pnl rows, combined
     pnl_summary/charges rows, per-segment pnl_summary/charges rows).
     This is the SAME "mock at the session/DB boundary" convention this
     test suite already uses for `BrokerPnlHistory`-backed functions
     elsewhere (see `test_kite_console_pnl_sync.py::TestIngestRowsSqlShape`,
     which mocks the session directly rather than standing up a real
     SQLite DB) — `BrokerPnlHistory.raw_row` is a Postgres JSONB column,
     which SQLite cannot model without a dialect-specific workaround, so
     a genuinely cross-dialect in-memory DB test is not attempted here.

Five quality dimensions:
  SSOT        — exercises the real shipped `_pam_filter_segment_dict`/
                `_pam_build_segment_net_cells`/`get_pnl_by_account_month`,
                never a re-implementation of their logic in the test.
  Correctness — the central invariant: a segment's Net is present ONLY
                when BOTH its own Gross and its own Charges exist for
                that EXACT (account, segment, month) leaf — no
                cross-segment leakage, no fabricated 0, no silent
                fallback to Gross.
  Performance — pure dict logic + mocked DB boundary; no real I/O.
  Reuse       — `get_pnl_by_account_month()` is exercised through its
                real public call path, not a duplicated reimplementation.
  UX          — the missing-vs-zero convention: a genuine net of 0.0
                survives; an unconfirmed leaf is simply absent from the
                list, never a fabricated entry.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import pnl_history as mod


# ---------------------------------------------------------------------------
# 1. Pure helpers
# ---------------------------------------------------------------------------

class TestPamFilterSegmentDict:
    def test_no_filters_returns_everything_unchanged(self):
        all_by_seg = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            ("Z2####", "equity", "2026-10"): 9000.0,
        }
        assert mod._pam_filter_segment_dict(all_by_seg, None, None) == all_by_seg

    def test_account_filter_narrows_to_matching_accounts_only(self):
        all_by_seg = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            ("Z2####", "equity", "2026-10"): 9000.0,
        }
        out = mod._pam_filter_segment_dict(all_by_seg, {"Z1####"}, None)
        assert out == {("Z1####", "commodities", "2026-10"): 30000.0}

    def test_month_filter_narrows_to_matching_months_only(self):
        all_by_seg = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            ("Z1####", "equity", "2026-11"): -11000.0,
        }
        out = mod._pam_filter_segment_dict(all_by_seg, None, {"2026-10"})
        assert out == {("Z1####", "commodities", "2026-10"): 30000.0}

    def test_both_filters_combine_as_and_not_or(self):
        all_by_seg = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            ("Z1####", "equity", "2026-11"): -11000.0,
            ("Z2####", "equity", "2026-10"): 9000.0,
        }
        out = mod._pam_filter_segment_dict(all_by_seg, {"Z1####"}, {"2026-10"})
        assert out == {("Z1####", "commodities", "2026-10"): 30000.0}


class TestPamBuildSegmentNetCells:
    def test_present_only_when_both_gross_and_charges_exist_for_the_exact_leaf(self):
        gross_by_segment = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            # derivatives has Gross but NO matching charges leaf below.
            ("Z1####", "derivatives", "2026-10"): 20000.0,
        }
        charge_by_segment = {
            ("Z1####", "commodities", "2026-10"): 1500.0,
        }
        out = mod._pam_build_segment_net_cells(gross_by_segment, charge_by_segment)
        assert out == [
            {"account": "Z1####", "month": "2026-10", "segment": "commodities",
             "realized_pnl": 28500.0},
        ]

    def test_a_genuine_zero_net_survives_is_not_confused_with_absent(self):
        gross_by_segment = {("Z1####", "equity", "2026-10"): 500.0}
        charge_by_segment = {("Z1####", "equity", "2026-10"): 500.0}
        out = mod._pam_build_segment_net_cells(gross_by_segment, charge_by_segment)
        assert len(out) == 1
        assert out[0]["realized_pnl"] == 0.0

    def test_no_charges_at_all_returns_an_empty_list_never_a_fabricated_entry(self):
        gross_by_segment = {("Z1####", "equity", "2026-10"): 500.0}
        assert mod._pam_build_segment_net_cells(gross_by_segment, {}) == []

    def test_a_charges_leaf_with_no_matching_gross_leaf_is_never_surfaced(self):
        """Net is Gross-driven — this function walks `gross_by_segment`,
        not `charge_by_segment`, so a stray charges-only leaf (gross not
        yet synced for it) can never appear as a Net cell with no Gross
        cell behind it."""
        gross_by_segment = {}
        charge_by_segment = {("Z1####", "equity", "2026-10"): 500.0}
        assert mod._pam_build_segment_net_cells(gross_by_segment, charge_by_segment) == []

    def test_a_negative_net_renders_correctly(self):
        gross_by_segment = {("Z1####", "equity", "2026-11"): -11000.0}
        charge_by_segment = {("Z1####", "equity", "2026-11"): 500.0}
        out = mod._pam_build_segment_net_cells(gross_by_segment, charge_by_segment)
        assert out[0]["realized_pnl"] == -11500.0

    def test_multiple_independent_leaves_each_resolve_on_their_own(self):
        gross_by_segment = {
            ("Z1####", "commodities", "2026-10"): 30000.0,
            ("Z1####", "equity", "2026-11"): -11000.0,
            ("Z2####", "equity", "2026-10"): 9000.0,
        }
        charge_by_segment = {
            ("Z1####", "commodities", "2026-10"): 1500.0,
            ("Z1####", "equity", "2026-11"): 500.0,
            ("Z2####", "equity", "2026-10"): 300.0,
        }
        out = mod._pam_build_segment_net_cells(gross_by_segment, charge_by_segment)
        by_key = {(c["account"], c["segment"], c["month"]): c["realized_pnl"] for c in out}
        assert by_key == {
            ("Z1####", "commodities", "2026-10"): 28500.0,
            ("Z1####", "equity", "2026-11"): -11500.0,
            ("Z2####", "equity", "2026-10"): 8700.0,
        }


# ---------------------------------------------------------------------------
# 2. get_pnl_by_account_month() integration — real function body, mocked
#    DB boundary.
# ---------------------------------------------------------------------------

def _row(account, segment, month_start, total):
    """One raw `(account, segment, pull_range_start, total_pnl)` tuple —
    the exact shape every real query in this module's call tree returns
    (see `_pam_aggregate_rows()`'s own docstring)."""
    return (account, segment, month_start, total)


class TestGetPnlByAccountMonthSegmentNetCells:
    @pytest.mark.asyncio
    async def test_segment_net_cells_present_only_for_fully_synced_leaves(self):
        # Query 1 — main `report_type='pnl'` rows.
        main_rows = [
            _row("Z1####", "commodities", date(2026, 10, 1), 30000.0),
            _row("Z1####", "derivatives", date(2026, 10, 1), 20000.0),
            _row("Z1####", "equity", date(2026, 11, 1), -11000.0),
            _row("Z2####", "equity", date(2026, 10, 1), 9000.0),
        ]
        # Query 2 — combined-charges fetch (`_pam_fetch_charges_cells`'s
        # own raw rows, still per-segment at the SQL layer — this is the
        # pre-existing, already-shipped combined-Net path; this test
        # does not assert anything about its own output).
        combined_charges_rows = [
            _row("Z1####", "commodities", date(2026, 10, 1), 1500.0),
            _row("Z1####", "equity", date(2026, 11, 1), 500.0),
            _row("Z2####", "equity", date(2026, 10, 1), 300.0),
        ]
        # Query 3 — `_pam_fetch_charges_by_segment()`'s own raw rows.
        # Byte-identical charges data to query 2 in this scenario (both
        # read the SAME underlying `pnl_summary` rows in real use) —
        # kept as a separate canned list to make clear the two are
        # genuinely independent queries, not literally the same mock
        # return value reused twice.
        segment_charges_rows = [
            _row("Z1####", "commodities", date(2026, 10, 1), 1500.0),
            _row("Z1####", "equity", date(2026, 11, 1), 500.0),
            _row("Z2####", "equity", date(2026, 10, 1), 300.0),
            # derivatives Oct deliberately has NO charges row at all —
            # the segment-leaf gap this test exists to pin.
        ]

        with patch.object(
            mod, "_pam_execute",
            new=AsyncMock(side_effect=[main_rows, combined_charges_rows, segment_charges_rows]),
        ):
            result = await mod.get_pnl_by_account_month()

        assert "segment_net_cells" in result
        by_key = {
            (c["account"], c["segment"], c["month"]): c["realized_pnl"]
            for c in result["segment_net_cells"]
        }
        assert by_key == {
            ("Z1####", "commodities", "2026-10"): 28500.0,
            ("Z1####", "equity", "2026-11"): -11500.0,
            ("Z2####", "equity", "2026-10"): 8700.0,
        }
        # derivatives Oct has real Gross (20000) but no synced Charges —
        # it must be ABSENT from segment_net_cells, never a fabricated
        # entry and never silently equal to Gross.
        assert ("Z1####", "derivatives", "2026-10") not in by_key

        # Gross — `segment_cells` — is completely unaffected by this
        # addition; every (account, segment, month) that has a real
        # `pnl` row still appears, derivatives Oct included.
        gross_by_key = {
            (c["account"], c["segment"], c["month"]): c["realized_pnl"]
            for c in result["segment_cells"]
        }
        assert gross_by_key[("Z1####", "derivatives", "2026-10")] == 20000.0

    @pytest.mark.asyncio
    async def test_account_filter_narrows_segment_net_cells_the_same_way_as_segment_cells(self):
        main_rows = [
            _row("Z1####", "commodities", date(2026, 10, 1), 30000.0),
            _row("Z2####", "equity", date(2026, 10, 1), 9000.0),
        ]
        charges_rows = [
            _row("Z1####", "commodities", date(2026, 10, 1), 1500.0),
            _row("Z2####", "equity", date(2026, 10, 1), 300.0),
        ]

        with patch.object(
            mod, "_pam_execute",
            new=AsyncMock(side_effect=[main_rows, charges_rows, charges_rows]),
        ):
            result = await mod.get_pnl_by_account_month(accounts=["Z1####"])

        accounts_in_result = {c["account"] for c in result["segment_net_cells"]}
        assert accounts_in_result == {"Z1####"}

    @pytest.mark.asyncio
    async def test_no_charges_rows_at_all_yields_an_empty_segment_net_cells_list(self):
        main_rows = [_row("Z1####", "commodities", date(2026, 10, 1), 30000.0)]

        with patch.object(
            mod, "_pam_execute",
            new=AsyncMock(side_effect=[main_rows, [], []]),
        ):
            result = await mod.get_pnl_by_account_month()

        assert result["segment_net_cells"] == []
        # Gross is still reported — the absence of charges narrows only
        # Net, never Gross.
        assert len(result["segment_cells"]) == 1
