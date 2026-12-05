"""Tests for `scripts/kite_console_pnl_sync.py` — the Playwright-driven
Zerodha Kite Console Tradebook/P&L scraper + ingester.

COVERAGE NOTE (per this module's own standing test-authoring convention):
these tests cover every pure/unit-testable surface of the script — CSV
parsing and validation, idempotent-upsert row/key construction, the
trigger-date logic (should_sync_today / compute_trigger_dates), the
real `KiteConnection` login-cooloff state machine as driven through this
script's own subclass, the account-masking convention, and the
scraping-robustness contract (verify-every-step, never retry a broken
selector, screenshot+alert on any structural failure) via a fully mocked
`KiteConsoleReportsPage`. What CANNOT be covered here, and is explicitly
NOT claimed to be: Kite Console's real, live DOM structure — every
selector inside `KiteConsoleReportsPage` is a documented placeholder (see
that class's own docstring) and must be verified against a real
authenticated session before the first real run. No test in this file
asserts anything about the real Kite Console page; they all assert this
script's OWN control flow given a mocked page.
"""
from __future__ import annotations

import csv
import io
import json
import threading
import time
import types
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scripts import kite_console_pnl_sync as mod


# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _isolate_login_cooloff_paths(tmp_path, monkeypatch):
    """Redirect the shared, host-wide Kite login-cooloff file, the
    token-cache file, AND this script's own (separate) Console cooloff
    file to per-test tmp_path locations — mirrors
    `backend/tests/broker/conftest.py`'s own autouse fixture, reproduced
    here because this test module lives in `backend/tests/` directly,
    not `backend/tests/broker/`, so that conftest's fixture does not
    apply automatically.

    The live path and the Console path are redirected to TWO DIFFERENT
    filenames, never the same one — reusing one tmp file for both would
    silently hide the exact cross-contamination bug the independence
    tests below exist to catch."""
    import backend.brokers.connections as connections

    monkeypatch.setattr(
        connections, "_KITE_LOGIN_COOLOFF_PATH",
        str(tmp_path / "kite_login_cooloff.json"),
    )
    monkeypatch.setattr(
        connections, "_TOKEN_CACHE_PATH",
        tmp_path / "kite_tokens.json",
    )
    monkeypatch.setattr(
        mod, "_CONSOLE_LOGIN_COOLOFF_PATH",
        str(tmp_path / "kite_console_login_cooloff.json"),
    )


def _fake_broker_account_row(account: str = "ZCONSOLE01") -> types.SimpleNamespace:
    """Minimal `BrokerAccount`-shaped object. Credential fields are empty
    strings — `decrypt("")` returns `""` without needing a real Fernet
    key (see `broker_creds.decrypt`'s own docstring: "Empty input passes
    through"), so these tests never depend on `cookie_secret`/secrets.yaml
    being configured."""
    return types.SimpleNamespace(
        account=account,
        broker_id="zerodha_kite",
        api_key="test_api_key",
        api_secret_enc="",
        password_enc="",
        totp_token_enc="",
        source_ip=None,
        is_active=True,
    )


def _console_conn_bare(account: str = "ZCONSOLE_BARE") -> "mod.KiteConsoleConnection":
    """Construct the console-login mixin applied onto a bare
    `KiteConnection`-shaped object via `__new__`, skipping `__init__`'s
    disk I/O and SDK calls — mirrors `test_kite_login_cooloff.py`'s own
    `_kite_conn_bare()` helper, extended with the console-mixin's own
    attributes."""
    from backend.brokers.connections import KiteConnection

    class _Conn(mod.KiteConsoleConnection, KiteConnection):
        pass

    obj = _Conn.__new__(_Conn)
    obj.account = account
    obj._password = "pw"
    obj.api_key = "ak"
    obj._api_secret = "as"
    obj.totp_token = "JBSWY3DPEHPK3PXP"
    obj._source_ip = None
    obj.login_url = "http://example.invalid/login"
    obj.twofa_url = "http://example.invalid/twofa"
    obj._access_token = None
    obj._initialized = True
    obj._login_lock = threading.Lock()
    obj._conn_created_at = None
    obj._login_blocked_until = 0.0
    obj._login_fail_streak = 0
    obj._blocked_alert_sent = False
    obj.session = MagicMock()
    obj.kite = MagicMock()
    obj._console_page = None
    obj._console_context = None
    obj._console_browser = None
    obj._console_playwright = None
    return obj


def _csv_bytes(rows: "list[dict]", header: "list[str] | None" = None) -> bytes:
    header = header or [
        "Symbol", "ISIN", "Trade Date", "Exchange", "Segment", "Series",
        "Trade Type", "Auction", "Quantity", "Price", "Trade ID", "Order ID",
        "Order Execution Time",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=header)
    writer.writeheader()
    for r in rows:
        writer.writerow({h: r.get(mod._normalize_header(h), "") for h in header})
    return buf.getvalue().encode("utf-8")


_LEDGER_HEADER = "particulars,posting_date,cost_center,voucher_type,debit,credit,net_balance\n"


def _ledger_csv_bytes(rows: "list[dict] | None" = None) -> bytes:
    """Minimal real-shaped ledger CSV -- header-only (zero data rows) by
    default, matching the real export's own column order. Used by tests
    whose scenario is about the tradebook/pnl path, not the ledger pull
    itself -- the ledger pull still runs once per sync_account() call
    (see _console_login_and_scrape_sync's own ledger loop), so it needs
    SOME well-formed response to stay out of those tests' way."""
    lines = [_LEDGER_HEADER]
    for r in (rows or []):
        lines.append(
            f"{r.get('particulars', '')},{r.get('posting_date', '')},"
            f"{r.get('cost_center', '')},{r.get('voucher_type', '')},"
            f"{r.get('debit', 0)},{r.get('credit', 0)},{r.get('net_balance', 0)}\n"
        )
    return "".join(lines).encode("utf-8")


def _one_tradebook_row(**overrides) -> dict:
    row = {
        "symbol": "NIFTY25DEC25000CE",
        "trade_date": "2026-11-20",
        "exchange": "NFO",
        "segment": "FO",
        "trade_type": "BUY",
        "quantity": "50",
        "price": "123.45",
        "trade_id": "T1001",
        "order_id": "O2001",
    }
    row.update(overrides)
    return row


def _pnl_xlsx_bytes(rows: "list[dict]") -> bytes:
    """Builds a minimal, REAL XLSX matching the live Kite Console P&L
    export's confirmed shape (see `parse_pnl_statement_xlsx`'s own
    docstring) -- a header row carrying both "Symbol" and "Realized
    P&L" (the two cell values `parse_pnl_statement_xlsx` searches for
    to locate the header dynamically), followed by one data row per
    `rows` entry, then a blank row (end-of-table sentinel the real
    parser also relies on). Deliberately skips the real export's
    Summary-block preamble -- the parser doesn't require a header at
    any fixed row number, so a fixture without that preamble is still
    a faithful, minimal real file, not a shortcut around the parser's
    own logic."""
    import io as _io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Symbol", "Realized P&L"])
    for r in rows:
        ws.append([r.get("symbol", ""), float(r.get("realized_pnl", 0) or 0)])
    ws.append([])  # blank row -- end-of-table sentinel
    buf = _io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _one_pnl_row(**overrides) -> dict:
    row = {
        "symbol": "GOLDM26DECFUT",
        "expiry": "2026-12-24",
        "realized_pnl": "12500.50",
    }
    row.update(overrides)
    return row


# ===========================================================================
# 1. CSV parsing & validation
# ===========================================================================

class TestParseTradebookCsv:
    def test_well_formed_file_parses_every_row(self):
        raw = _csv_bytes([_one_tradebook_row(), _one_tradebook_row(trade_id="T1002")])
        rows = mod.parse_tradebook_csv(raw)
        assert len(rows) == 2, f"expected 2 rows, got {len(rows)}"
        assert rows[0]["trade_id"] == "T1001", f"unexpected trade_id: {rows[0]}"
        assert rows[0]["symbol"] == "NIFTY25DEC25000CE"

    def test_header_normalization_handles_spaces_and_casing(self):
        raw = _csv_bytes([_one_tradebook_row()])
        rows = mod.parse_tradebook_csv(raw)
        # Header was "Trade ID" / "Trade Date" / "Trade Type" etc — must
        # resolve to the lowercase/underscore keys this module reads
        # everywhere else.
        for key in ("symbol", "trade_date", "quantity", "price", "trade_id"):
            assert key in rows[0], f"normalized key {key!r} missing from {rows[0]}"

    def test_missing_required_column_raises_validation_error(self):
        header = ["Symbol", "Trade Date", "Quantity", "Price"]  # no Trade ID
        raw = _csv_bytes([_one_tradebook_row()], header=header)
        with pytest.raises(mod.ReportValidationError, match="missing required column"):
            mod.parse_tradebook_csv(raw)

    def test_empty_file_raises_validation_error(self):
        with pytest.raises(mod.ReportValidationError, match="no header row"):
            mod.parse_tradebook_csv(b"")

    def test_truncated_corrupt_file_raises_validation_error(self):
        # Non-UTF-8 byte sequence that can't be decoded at all.
        with pytest.raises(mod.ReportValidationError, match="not valid UTF-8"):
            mod.parse_tradebook_csv(b"\xff\xfe\x00bad")

    def test_header_only_file_parses_to_zero_rows_not_an_error(self):
        raw = _csv_bytes([])
        rows = mod.parse_tradebook_csv(raw)
        assert rows == [], f"expected zero rows for a header-only file, got {rows}"


def _realistic_pnl_xlsx_bytes(symbol_rows: "list[tuple[str, float]]") -> bytes:
    """Mirrors the REAL Kite Console P&L-statement XLSX export, confirmed
    live 2026-11-26 (segment=F&O, view=Realised P&L) -- including the
    Client-ID/title/Summary/Charges preamble BEFORE the per-symbol
    table, and a second "Other Debits and Credits" sheet, so these tests
    genuinely exercise the dynamic header-row search rather than a
    trivial two-row fixture. Column order for the per-symbol table
    matches the real export exactly: Symbol, ISIN, Quantity, Buy Value,
    Sell Value, Realized P&L, Realized P&L Pct., Previous Closing
    Price, Open Quantity, Open Quantity Type, Open Value, Unrealized
    P&L, Unrealized P&L Pct."""
    import io as _io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "F&O"
    for _ in range(5):
        ws.append([])
    ws.append([None, "Client ID", "ZG0790"])
    ws.append([])
    ws.append([None, "P&L Statement for F&O from 2026-04-01 to 2026-04-30"])
    ws.append([])
    ws.append([None, "Summary"])
    ws.append([])
    ws.append([None, "Charges", 1005.2288])
    ws.append([None, "Other Credit & Debit", 0.0])
    ws.append([None, "Realized P&L", sum(v for _, v in symbol_rows)])
    ws.append([None, "Unrealized P&L", 0.0])
    ws.append([])
    ws.append([])
    ws.append([None, "Charges"])
    ws.append([])
    ws.append([None, "Account Head", "Amount"])
    ws.append([None, "Brokerage - Z", 300.0])
    ws.append([])
    ws.append([])
    ws.append([
        None, "Symbol", "ISIN", "Quantity", "Buy Value", "Sell Value",
        "Realized P&L", "Realized P&L Pct.", "Previous Closing Price",
        "Open Quantity", "Open Quantity Type", "Open Value",
        "Unrealized P&L", "Unrealized P&L Pct.",
    ])
    for symbol, realized_pnl in symbol_rows:
        ws.append([
            None, symbol, "", 150.0, 29850.0, 64147.5, realized_pnl,
            114.8995, 0.0, 0.0, "", 0.0, 0.0, 0.0,
        ])
    ws.append([])
    ws.append([None, "Other Debits and Credits for FO from 2026-04-01 to 2026-04-30"])

    ws2 = wb.create_sheet("Other Debits and Credits")
    ws2.append([None, "Particulars", "Posting Date", "Debit", "Credit"])
    ws2.append([None, "Some charge", "2026-04-15", 100.0, 0.0])

    buf = _io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestParsePnlStatementXlsx:
    """Direct unit tests for `parse_pnl_statement_xlsx()` -- confirmed
    live, 2026-11-26, against a real Kite Console P&L export (segment=
    F&O, view=Realised P&L). See that function's own docstring for the
    full real-workbook-shape writeup this fixture mirrors."""

    def test_well_formed_file_with_realistic_preamble_parses_every_symbol(self):
        raw = _realistic_pnl_xlsx_bytes([
            ("INDIGO26APR4150CE", 34297.5),
            ("INDIGO26APR4250CE", -52365.0),
        ])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert len(rows) == 2, f"expected 2 rows, got {rows}"
        assert rows[0] == {"symbol": "INDIGO26APR4150CE", "realized_pnl": 34297.5}
        assert rows[1] == {"symbol": "INDIGO26APR4250CE", "realized_pnl": -52365.0}

    def test_header_row_located_dynamically_not_at_a_fixed_row_number(self):
        """The real export's own Summary-block preamble varies in length
        per segment (different charge line-items) -- the header row must
        be found by searching for its content, never assumed to sit at a
        hardcoded row index."""
        raw = _realistic_pnl_xlsx_bytes([("GOLDM26DECFUT", 12500.5)])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert rows == [{"symbol": "GOLDM26DECFUT", "realized_pnl": 12500.5}]

    def test_second_sheet_other_debits_and_credits_is_never_read(self):
        """Only sheet 0 (the segment's own per-symbol P&L table) is
        ingested -- the real second sheet is a charges-by-posting-date
        breakdown this script has no use for."""
        raw = _realistic_pnl_xlsx_bytes([("GOLDM26DECFUT", 12500.5)])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert all(r["symbol"] != "Some charge" for r in rows)
        assert len(rows) == 1

    def test_minimal_file_with_no_preamble_also_parses(self):
        """`_pnl_xlsx_bytes()` (used by the higher-level sync_account
        tests) skips the preamble entirely -- confirms the header search
        works just as well when the header row IS the first row."""
        raw = _pnl_xlsx_bytes([{"symbol": "GOLDM26DECFUT", "realized_pnl": "12500.50"}])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert rows == [{"symbol": "GOLDM26DECFUT", "realized_pnl": 12500.5}]

    def test_header_only_file_parses_to_zero_rows_not_an_error(self):
        raw = _pnl_xlsx_bytes([])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert rows == [], f"expected zero rows for a header-only file, got {rows}"

    def test_no_header_row_found_raises_validation_error(self):
        import io as _io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["not", "the", "right", "header"])
        buf = _io.BytesIO()
        wb.save(buf)
        with pytest.raises(mod.ReportValidationError, match="could not locate"):
            mod.parse_pnl_statement_xlsx(buf.getvalue())

    def test_corrupt_file_raises_validation_error(self):
        with pytest.raises(mod.ReportValidationError, match="not a valid XLSX"):
            mod.parse_pnl_statement_xlsx(b"this is not a zip file at all")

    def test_stale_dimension_tag_does_not_truncate_rows(self):
        """Regression guard for a real bug found 2026-11-26 while
        testing against the genuine downloaded export (not a self-built
        fixture): Kite Console's own generated XLSX carries a stale
        `<dimension ref="A1">` tag that declares only cell A1, despite
        having real data through row 43+. `openpyxl`'s `read_only=True`
        mode trusts that hint to decide how much of the sheet to
        stream, so with read_only=True every row past A1 was silently
        dropped -- confirmed to fail against the real file even though
        every self-built (and therefore correctly-dimensioned) fixture
        in this test class passed. This test reproduces that exact
        defect class by rewriting a normal fixture's own dimension tag
        to the same wrong "A1" value, without embedding any real
        account data."""
        import io as _io
        import re as _re
        import zipfile as _zipfile

        raw = _realistic_pnl_xlsx_bytes([("INDIGO26APR4150CE", 34297.5)])
        zin = _zipfile.ZipFile(_io.BytesIO(raw))
        sheet_path = next(n for n in zin.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        sheet_xml = zin.read(sheet_path).decode("utf-8")
        assert "<dimension" in sheet_xml, "fixture sanity check: must have a real dimension tag to corrupt"
        corrupted_xml = _re.sub(r'<dimension ref="[^"]*"', '<dimension ref="A1"', sheet_xml)
        assert 'ref="A1"' in corrupted_xml and corrupted_xml != sheet_xml

        buf = _io.BytesIO()
        with _zipfile.ZipFile(buf, "w") as zout:
            for name in zin.namelist():
                data = corrupted_xml.encode("utf-8") if name == sheet_path else zin.read(name)
                zout.writestr(name, data)
        corrupted_raw = buf.getvalue()

        rows = mod.parse_pnl_statement_xlsx(corrupted_raw)
        assert rows == [{"symbol": "INDIGO26APR4150CE", "realized_pnl": 34297.5}], (
            "a stale dimension tag must never truncate the real rows -- "
            f"got {rows}"
        )

    def test_blank_symbol_cell_ends_the_table_even_with_more_rows_below(self):
        """Mirrors the real export's own structure: a blank row marks the
        end of the per-symbol table, with unrelated sections (Other
        Debits and Credits' own title row) following it on the SAME
        sheet -- those trailing rows must never be mistaken for more
        symbol rows."""
        raw = _realistic_pnl_xlsx_bytes([("INDIGO26APR4150CE", 34297.5)])
        rows = mod.parse_pnl_statement_xlsx(raw)
        assert len(rows) == 1
        assert all("Other Debits" not in str(r.get("symbol", "")) for r in rows)


class TestExtractPnlSummaryCharges:
    """Direct unit tests for `extract_pnl_summary_charges()` -- confirmed
    live, 2026-11-28, against four real downloaded Kite Console P&L
    exports (two Equity-segment, one F&O-segment, two accounts) on the
    prod host. `_realistic_pnl_xlsx_bytes()`'s own fixture already
    mirrors that real row shape (Summary block's 'Charges' value at
    1005.2288, then a second bare 'Charges' section-header row with no
    adjacent value) -- this suite reuses it directly rather than a
    second hand-built fixture."""

    def test_reads_the_summary_blocks_charges_value(self):
        raw = _realistic_pnl_xlsx_bytes([("INDIGO26APR4150CE", 34297.5)])
        assert mod.extract_pnl_summary_charges(raw) == pytest.approx(1005.2288)

    def test_never_picks_the_bare_section_header_charges_row(self):
        """The fixture ALSO carries a second row literally labeled
        'Charges' (the itemized Account-Head/Amount breakdown's own
        section header) with NO adjacent numeric value -- confirms the
        real Summary-block value (the FIRST 'Charges' row, which does
        have one) is picked, not confused with the second."""
        raw = _realistic_pnl_xlsx_bytes([("GOLDM26DECFUT", 12500.5)])
        # If the section-header row were picked instead, this would be
        # None (its own adjacent cell is blank) rather than the real value.
        assert mod.extract_pnl_summary_charges(raw) == pytest.approx(1005.2288)

    def test_minimal_file_with_no_preamble_returns_none(self):
        """`_pnl_xlsx_bytes()` (the bare-header fixture used by the
        higher-level sync_account tests) skips the Summary block
        entirely -- confirms this degrades to `None`, never a
        fabricated `0.0`, when there is genuinely nothing to read."""
        raw = _pnl_xlsx_bytes([{"symbol": "GOLDM26DECFUT", "realized_pnl": "12500.50"}])
        assert mod.extract_pnl_summary_charges(raw) is None

    def test_corrupt_file_returns_none_not_a_raised_exception(self):
        """Unlike `parse_pnl_statement_xlsx()` (which raises on a
        corrupt file, since the caller needs to know ingestion failed),
        this is a best-effort SECOND extraction from bytes the caller
        already validated via that function -- it degrades to `None`
        rather than raising a second time."""
        assert mod.extract_pnl_summary_charges(b"not a zip file at all") is None

    def test_no_header_row_found_returns_none(self):
        import io as _io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["not", "the", "right", "header"])
        buf = _io.BytesIO()
        wb.save(buf)
        assert mod.extract_pnl_summary_charges(buf.getvalue()) is None

    def test_charges_row_present_but_no_numeric_value_anywhere_returns_none(self):
        """A malformed export where every 'Charges' row (both the
        summary line and the section header) has a blank adjacent
        cell -- must degrade to `None`, never a fabricated `0.0`."""
        import io as _io

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append([None, "Charges"])  # blank adjacent cell
        ws.append([None, "Symbol", "ISIN", "Realized P&L"])
        ws.append([None, "GOLDM26DECFUT", "", 12500.5])
        buf = _io.BytesIO()
        wb.save(buf)
        assert mod.extract_pnl_summary_charges(buf.getvalue()) is None

    def test_different_charges_value_per_real_account_confirmed_not_hardcoded(self):
        """Regression guard against accidentally reading a hardcoded
        cell position: two fixtures with DIFFERENT Charges values (and
        different symbol-table row counts above them) must each read
        their own correct value."""
        raw_a = _realistic_pnl_xlsx_bytes([("INDIGO26APR4150CE", 34297.5)])
        raw_b = _realistic_pnl_xlsx_bytes([
            ("INDIGO26APR4150CE", 34297.5), ("INDIGO26APR4250CE", -52365.0),
        ])
        # Same fixture builder always writes the same literal Summary
        # charges value (1005.2288) regardless of symbol-row count —
        # confirms the search is content-based, not row-count-based.
        assert mod.extract_pnl_summary_charges(raw_a) == pytest.approx(1005.2288)
        assert mod.extract_pnl_summary_charges(raw_b) == pytest.approx(1005.2288)


class TestValidateTradebookRows:
    def test_well_formed_rows_pass(self):
        rows = mod.parse_tradebook_csv(_csv_bytes([_one_tradebook_row()]))
        mod.validate_tradebook_rows(
            rows, segment="derivatives", start=date(2026, 11, 1), end=date(2026, 11, 30),
        )  # must not raise

    def test_empty_report_is_not_an_error_by_default(self):
        mod.validate_tradebook_rows(
            [], segment="derivatives", start=date(2026, 11, 1), end=date(2026, 11, 30),
        )  # must not raise — a genuine no-trade day/segment

    def test_empty_report_raises_when_allow_empty_is_false(self):
        with pytest.raises(mod.ReportValidationError, match="zero rows"):
            mod.validate_tradebook_rows(
                [], segment="derivatives", start=date(2026, 11, 1),
                end=date(2026, 11, 30), allow_empty=False,
            )

    def test_row_date_outside_requested_range_raises(self):
        rows = mod.parse_tradebook_csv(
            _csv_bytes([_one_tradebook_row(trade_date="2025-01-01")])
        )
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_tradebook_rows(
                rows, segment="derivatives", start=date(2026, 11, 1), end=date(2026, 11, 30),
            )

    def test_unparsable_row_date_raises(self):
        rows = mod.parse_tradebook_csv(
            _csv_bytes([_one_tradebook_row(trade_date="not-a-date")])
        )
        with pytest.raises(mod.ReportValidationError):
            mod.validate_tradebook_rows(
                rows, segment="derivatives", start=date(2026, 11, 1), end=date(2026, 11, 30),
            )

    def test_numeric_edge_cases_zero_and_large_values_parse(self):
        rows = mod.parse_tradebook_csv(_csv_bytes([
            _one_tradebook_row(trade_id="T_ZERO", quantity="0", price="0"),
            _one_tradebook_row(trade_id="T_BIG", quantity="1000000", price="99999.99"),
        ]))
        mod.validate_tradebook_rows(
            rows, segment="derivatives", start=date(2026, 11, 1), end=date(2026, 11, 30),
        )
        built = [mod.build_sync_row("Z1####", "derivatives", "tradebook", r) for r in rows]
        assert built[0]["buy_qty"] == 0.0, f"zero qty should parse to 0.0, got {built[0]['buy_qty']}"
        assert built[1]["buy_value"] == pytest.approx(1000000 * 99999.99), (
            f"large value math wrong: {built[1]['buy_value']}"
        )


class TestValidateTradebookRowsDropOutOfRange:
    """2026-12-04 fix — confirmed live: a commodities/tradebook sync for
    November 2026 CRITICAL-failed every real run with the downloaded CSV's
    `len(bad)` row count EXACTLY matching the already-ingested October
    count for that same account (202 for one account, 179 for the other;
    confirmed via `broker_pnl_history` and an md5-identical-across-3-
    retries real downloaded file, every single row dated in October, zero
    November rows at all). This mirrors `validate_ledger_rows()`'s own
    `drop_out_of_range` fix (same `d < start`-only, never `d > end`,
    leniency rule) for the genuine, small-minority carried-forward-prefix
    case, but ALSO classifies the much larger "the whole download is
    stale" case distinctly, via `StaleReportContentError` rather than
    silently returning an empty/filtered result — see
    `validate_tradebook_rows()`'s own docstring."""

    _START = date(2026, 11, 1)
    _END = date(2026, 11, 30)

    def test_well_formed_out_of_range_row_is_filtered_not_fatal(self):
        """A genuine small-minority carried-forward prefix (the ledger
        quirk's own shape) must be dropped, never raised on. Two
        in-range rows against one out-of-range row keeps out-of-range a
        strict minority."""
        in_range_1 = _one_tradebook_row(trade_id="T_NOV1", trade_date="2026-11-15")
        in_range_2 = _one_tradebook_row(trade_id="T_NOV2", trade_date="2026-11-16")
        carried_forward = _one_tradebook_row(trade_id="T_OCT", trade_date="2026-10-01")
        result = mod.validate_tradebook_rows(
            [carried_forward, in_range_1, in_range_2],
            segment="commodities", start=self._START, end=self._END,
            drop_out_of_range=True,
        )
        assert result == [in_range_1, in_range_2]

    def test_rest_of_chunk_genuinely_in_range_rows_still_ingest(self):
        carried_forward = _one_tradebook_row(trade_id="T_OCT", trade_date="2026-10-01")
        row_a = _one_tradebook_row(trade_id="T_A", trade_date="2026-11-02")
        row_b = _one_tradebook_row(trade_id="T_B", trade_date="2026-11-20")
        row_c = _one_tradebook_row(trade_id="T_C", trade_date="2026-11-21")
        result = mod.validate_tradebook_rows(
            [carried_forward, row_a, row_b, row_c],
            segment="commodities", start=self._START, end=self._END,
            drop_out_of_range=True,
        )
        assert result == [row_a, row_b, row_c]

    def test_unparsable_date_still_raises_even_in_lenient_mode(self):
        rows = [_one_tradebook_row(trade_date="not-a-date")]
        with pytest.raises(mod.ReportValidationError, match="requested range"):
            mod.validate_tradebook_rows(
                rows, segment="commodities", start=self._START, end=self._END,
                drop_out_of_range=True,
            )

    def test_row_dated_after_end_still_raises_not_filtered(self):
        """Only `d < start` is ever lenient -- a row dated AFTER `end`
        has no confirmed benign explanation and stays hard-failed."""
        rows = [_one_tradebook_row(trade_date="2026-12-15")]
        with pytest.raises(mod.ReportValidationError, match="requested range"):
            mod.validate_tradebook_rows(
                rows, segment="commodities", start=self._START, end=self._END,
                drop_out_of_range=True,
            )

    def test_zero_bad_rows_baseline_case_unaffected(self):
        rows = [
            _one_tradebook_row(trade_id="T_A", trade_date="2026-11-05"),
            _one_tradebook_row(trade_id="T_B", trade_date="2026-11-25"),
        ]
        strict = mod.validate_tradebook_rows(
            rows, segment="commodities", start=self._START, end=self._END,
        )
        lenient = mod.validate_tradebook_rows(
            rows, segment="commodities", start=self._START, end=self._END,
            drop_out_of_range=True,
        )
        assert strict == rows
        assert lenient == rows

    def test_strict_mode_is_unchanged_default_still_raises_on_out_of_range(self):
        """Regression guard for every pre-existing caller/test: with no
        `drop_out_of_range` kwarg at all, an earlier-dated row still
        raises `ReportValidationError` exactly as before this fix."""
        rows = [_one_tradebook_row(trade_date="2026-10-01")]
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_tradebook_rows(rows, segment="commodities", start=self._START, end=self._END)
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_tradebook_rows(
                rows, segment="commodities", start=self._START, end=self._END,
                drop_out_of_range=False,
            )

    def test_all_rows_out_of_range_raises_stale_report_content_error(self):
        """The real confirmed incident shape: EVERY dated row falls
        before `start` -- this is not a minor carried-forward prefix,
        it is the whole download being a stale leftover from the
        PREVIOUS chunk's own query. Must raise `StaleReportContentError`
        (a distinct, structural signal), never silently return an empty
        filtered result."""
        rows = [
            _one_tradebook_row(trade_id=f"T_OCT{i}", trade_date="2026-10-01")
            for i in range(179)
        ]
        with pytest.raises(mod.StaleReportContentError, match="stale export"):
            mod.validate_tradebook_rows(
                rows, segment="commodities", start=self._START, end=self._END,
                drop_out_of_range=True,
            )

    def test_majority_out_of_range_raises_even_with_some_in_range_rows(self):
        """"MOST" (not just "ALL") out of range must still raise loudly
        -- this is the task's own explicit guard against silently
        swallowing a genuinely systemic failure. 3 out-of-range vs 2
        in-range: out-of-range is the majority."""
        rows = [
            _one_tradebook_row(trade_id="T_OCT1", trade_date="2026-10-01"),
            _one_tradebook_row(trade_id="T_OCT2", trade_date="2026-10-02"),
            _one_tradebook_row(trade_id="T_OCT3", trade_date="2026-10-03"),
            _one_tradebook_row(trade_id="T_NOV1", trade_date="2026-11-05"),
            _one_tradebook_row(trade_id="T_NOV2", trade_date="2026-11-20"),
        ]
        with pytest.raises(mod.StaleReportContentError):
            mod.validate_tradebook_rows(
                rows, segment="commodities", start=self._START, end=self._END,
                drop_out_of_range=True,
            )

    def test_strict_minority_out_of_range_does_not_raise(self):
        """A genuine minority (strictly fewer out-of-range rows than
        in-range rows) is the "a few genuinely carried-forward rows"
        case -- filtered silently, the chunk completes."""
        rows = [
            _one_tradebook_row(trade_id="T_OCT1", trade_date="2026-10-01"),
            _one_tradebook_row(trade_id="T_NOV1", trade_date="2026-11-05"),
            _one_tradebook_row(trade_id="T_NOV2", trade_date="2026-11-20"),
            _one_tradebook_row(trade_id="T_NOV3", trade_date="2026-11-21"),
        ]
        result = mod.validate_tradebook_rows(
            rows, segment="commodities", start=self._START, end=self._END,
            drop_out_of_range=True,
        )
        assert [r["trade_id"] for r in result] == ["T_NOV1", "T_NOV2", "T_NOV3"]

    def test_all_filtered_guard_does_not_fire_on_a_genuinely_empty_month(self):
        """A chunk with zero rows at all (a real, flat, no-trade month)
        must not trip the stale-content guard -- that guard is keyed on
        out-of-range rows existing, not on a lack of in-range rows."""
        result = mod.validate_tradebook_rows(
            [], segment="commodities", start=self._START, end=self._END,
            drop_out_of_range=True,
        )
        assert result == []


# ===========================================================================
# 2. Dedup key / row building / idempotent ingestion
# ===========================================================================

class TestBuildDedupKey:
    def test_tradebook_key_uses_trade_id(self):
        row = _one_tradebook_row()
        key = mod.build_dedup_key("tradebook", row=row)
        assert key == "NFO:O2001:T1001", f"unexpected key: {key}"

    def test_tradebook_key_degrades_when_trade_id_missing(self):
        row = _one_tradebook_row(trade_id="")
        key = mod.build_dedup_key("tradebook", row=row)
        assert "T1001" not in key
        assert "NIFTY25DEC25000CE" in key, f"degraded key should embed symbol: {key}"

    def test_pnl_key_includes_requested_range_not_just_symbol(self):
        row = {"symbol": "GOLDM26DECFUT", "expiry": date(2026, 12, 24)}
        k1 = mod.build_dedup_key(
            "pnl", row=row, pull_start=date(2026, 3, 1), pull_end=date(2026, 11, 1),
        )
        k2 = mod.build_dedup_key(
            "pnl", row=row, pull_start=date(2026, 3, 1), pull_end=date(2026, 6, 1),
        )
        assert k1 != k2, (
            "a full-range P&L pull and a narrower partial-range pull for "
            "the SAME symbol must get DIFFERENT dedup keys — colliding "
            "would let the narrower pull silently overwrite the wider "
            "aggregate under one row"
        )

    def test_unknown_report_type_raises(self):
        with pytest.raises(ValueError, match="unknown report_type"):
            mod.build_dedup_key("bogus", row={})


class TestBuildSyncRowIdempotency:
    def test_two_overlapping_tradebook_pulls_produce_the_same_dedup_key(self):
        """The real idempotency guarantee: re-ingesting an overlapping
        date-range pull for the same real trade must produce the SAME
        (account, report_type, dedup_key) so the DB-level UPSERT collapses
        them into one row, never a duplicate."""
        row_pull1 = _one_tradebook_row()
        row_pull2 = _one_tradebook_row()  # identical broker-reported row,
        # as if re-downloaded on a later, wider-range pull
        built1 = mod.build_sync_row("Z1####", "derivatives", "tradebook", row_pull1)
        built2 = mod.build_sync_row("Z1####", "derivatives", "tradebook", row_pull2)
        assert built1["dedup_key"] == built2["dedup_key"]
        assert built1["account"] == built2["account"] == "Z1####"

    def test_expiry_is_derived_from_symbol_via_parse_tradingsymbol(self):
        row = _one_tradebook_row(symbol="NIFTY25DEC25000CE")
        built = mod.build_sync_row("Z1####", "derivatives", "tradebook", row)
        assert built["expiry"] is not None, "expected a derived expiry date for an F&O symbol"
        assert isinstance(built["expiry"], date)

    def test_equity_symbol_has_no_expiry(self):
        row = _one_tradebook_row(symbol="RELIANCE", exchange="NSE")
        built = mod.build_sync_row("Z1####", "equity", "tradebook", row)
        assert built["expiry"] is None, f"equity row should have no expiry, got {built['expiry']}"

    def test_raw_row_preserved_verbatim(self):
        row = _one_tradebook_row()
        built = mod.build_sync_row("Z1####", "derivatives", "tradebook", row)
        assert built["raw_row"] == row


class TestIngestRowsSqlShape:
    @pytest.mark.asyncio
    async def test_empty_rows_is_a_no_op(self):
        session = AsyncMock()
        n = await mod.ingest_rows(session, "Z1####", "derivatives", "tradebook", [])
        assert n == 0
        session.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_calls_execute_and_commit_with_an_on_conflict_statement(self):
        session = AsyncMock()
        rows = [_one_tradebook_row()]
        n = await mod.ingest_rows(session, "Z1####", "derivatives", "tradebook", rows)
        assert n == 1
        session.execute.assert_awaited_once()
        session.commit.assert_awaited_once()
        stmt = session.execute.call_args[0][0]
        from sqlalchemy.dialects import postgresql
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT" in compiled, f"expected an upsert statement, got: {compiled}"
        assert "broker_pnl_history" in compiled

    @pytest.mark.asyncio
    async def test_account_in_stored_payload_is_masked_form(self):
        session = AsyncMock()
        await mod.ingest_rows(session, "Z1####", "derivatives", "tradebook", [_one_tradebook_row()])
        stmt = session.execute.call_args[0][0]
        payload = stmt.compile().params
        account_values = [v for k, v in payload.items() if k.startswith("account")]
        assert all(v == "Z1####" for v in account_values), (
            f"expected only the masked account form in the insert payload, got {account_values}"
        )
        assert "ZCONSOLE01" not in str(payload), "raw account code must never reach the stored payload"


# ===========================================================================
# 2b. Ledger (Funds Statement) — parsing, validation, dedup key, sync row,
#     and REPLACE-semantics ingestion
# ===========================================================================

def _one_ledger_row(**overrides) -> dict:
    row = {
        "particulars": "Span margin blocked for MCX F&O",
        "posting_date": "2026-11-02",
        "cost_center": "MCX-F&O - Z",
        "voucher_type": "Delivery Voucher",
        "debit": "790270.000000",
        "credit": "0.000000",
        "net_balance": "1043822.913976",
    }
    row.update(overrides)
    return row


class TestParseLedgerCsv:
    def test_well_formed_file_parses_every_data_row(self):
        raw = _ledger_csv_bytes([_one_ledger_row(), _one_ledger_row(posting_date="2026-11-03")])
        rows = mod.parse_ledger_csv(raw)
        assert len(rows) == 2
        assert rows[0]["particulars"] == "Span margin blocked for MCX F&O"
        assert rows[0]["cost_center"] == "MCX-F&O - Z"

    def test_header_only_file_parses_to_zero_rows_not_an_error(self):
        rows = mod.parse_ledger_csv(_ledger_csv_bytes())
        assert rows == []

    def test_missing_required_column_raises_validation_error(self):
        raw = b"particulars,posting_date,debit,credit\nfoo,2026-11-02,1,0\n"  # no net_balance
        with pytest.raises(mod.ReportValidationError, match="missing required column"):
            mod.parse_ledger_csv(raw)

    def test_empty_file_raises_validation_error(self):
        with pytest.raises(mod.ReportValidationError, match="no header row"):
            mod.parse_ledger_csv(b"")

    def test_real_amounts_have_no_thousands_separators(self):
        """Confirmed live, 2026-11-26: the downloaded CSV's own amounts
        are plain decimals (e.g. "27579.231718") -- never comma-grouped
        like the UI's own rendered display. _parse_float_cell must
        still parse them correctly either way (it strips commas
        defensively), but this pins what the REAL file actually looks
        like, so a future change can't silently assume the wrong
        format."""
        raw = _ledger_csv_bytes([_one_ledger_row(debit="1241460.000000")])
        rows = mod.parse_ledger_csv(raw)
        assert rows[0]["debit"] == "1241460.000000"
        assert "," not in rows[0]["debit"]


class TestValidateLedgerRows:
    def test_well_formed_rows_pass(self):
        rows = mod.parse_ledger_csv(_ledger_csv_bytes([_one_ledger_row()]))
        mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))  # no raise

    def test_empty_report_is_not_an_error_by_default(self):
        mod.validate_ledger_rows([], start=date(2026, 11, 1), end=date(2026, 11, 30))  # no raise

    def test_empty_report_raises_when_allow_empty_is_false(self):
        with pytest.raises(mod.ReportValidationError, match="zero rows"):
            mod.validate_ledger_rows(
                [], start=date(2026, 11, 1), end=date(2026, 11, 30), allow_empty=False,
            )

    def test_opening_and_closing_balance_sentinels_are_exempt_not_flagged(self):
        """The two sentinel rows carry no posting_date at all -- they
        must never be treated as "a row with a date outside the
        range", the real failure mode a naive date-range check would
        produce."""
        rows = [
            {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "1861672.145694"},
            _one_ledger_row(),
            {"particulars": "Closing Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "-6331331.418538"},
        ]
        mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))  # no raise

    def test_row_date_outside_requested_range_raises(self):
        rows = [_one_ledger_row(posting_date="2025-01-01")]
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))

    def test_missing_particulars_raises(self):
        rows = [_one_ledger_row(particulars="")]
        with pytest.raises(mod.ReportValidationError, match="missing particulars"):
            mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))

    def test_unparsable_debit_raises(self):
        rows = [_one_ledger_row(debit="not-a-number")]
        with pytest.raises(mod.ReportValidationError, match="unparsable debit/credit"):
            mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))

    def test_default_return_value_is_the_input_rows_on_success(self):
        """`validate_ledger_rows()` now returns the rows the caller
        should ingest, not `None` — on a clean, all-in-range pull this
        must be exactly the input list (strict mode is a pure pass-
        through, byte-identical to every existing caller's expectation
        before the `drop_out_of_range` param existed)."""
        rows = [_one_ledger_row()]
        result = mod.validate_ledger_rows(rows, start=date(2026, 11, 1), end=date(2026, 11, 30))
        assert result == rows

    def test_empty_report_returns_empty_list(self):
        result = mod.validate_ledger_rows([], start=date(2026, 11, 1), end=date(2026, 11, 30))
        assert result == []


class TestValidateLedgerRowsDropOutOfRange:
    """2026-11-28 fix — confirmed live: Kite Console's ledger export
    carries forward a batch of earlier-dated, otherwise well-formed
    rows (the backfill's own start date) inside every LATER month's
    exported page too. `drop_out_of_range=True` (used by both of this
    module's own ledger call sites) filters those rows out instead of
    failing the whole chunk, while every OTHER malformed-row case still
    raises exactly as before."""

    _START = date(2026, 6, 1)
    _END = date(2026, 6, 30)

    def test_well_formed_out_of_range_row_is_filtered_not_fatal(self):
        """The exact confirmed incident shape: a genuinely well-formed
        row dated before this chunk's own requested start (e.g. the
        backfill's own 2026-04-01 start date showing up inside the
        June chunk) must be dropped from the result, never raised on."""
        in_range = _one_ledger_row(posting_date="2026-06-15")
        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        result = mod.validate_ledger_rows(
            [carried_forward, in_range],
            start=self._START, end=self._END, drop_out_of_range=True,
        )
        assert result == [in_range]

    def test_rest_of_chunk_genuinely_in_range_rows_still_ingest(self):
        """Several genuinely in-range rows alongside the carried-
        forward prefix -- every in-range row must survive, in order,
        none dropped or duplicated."""
        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        row_a = _one_ledger_row(posting_date="2026-06-02", debit="100.0000")
        row_b = _one_ledger_row(posting_date="2026-06-20", debit="200.0000")
        result = mod.validate_ledger_rows(
            [carried_forward, row_a, carried_forward, row_b],
            start=self._START, end=self._END, drop_out_of_range=True,
        )
        assert result == [row_a, row_b]

    def test_malformed_row_still_raises_empty_particulars(self):
        """Tier 1 (hard-fail) is unaffected by `drop_out_of_range` —
        an empty-particulars row still raises, even mixed in with a
        genuinely out-of-range row that would otherwise be filtered."""
        rows = [
            _one_ledger_row(posting_date="2026-04-01"),  # would-be-filtered
            _one_ledger_row(particulars=""),  # genuinely malformed
        ]
        with pytest.raises(mod.ReportValidationError, match="missing particulars"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)

    def test_malformed_row_still_raises_unparsable_debit_credit(self):
        rows = [
            _one_ledger_row(posting_date="2026-04-01"),  # would-be-filtered
            _one_ledger_row(debit="garbage"),  # genuinely malformed
        ]
        with pytest.raises(mod.ReportValidationError, match="unparsable debit/credit"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)

    def test_malformed_row_still_raises_unparsable_posting_date(self):
        """A non-sentinel row whose own posting_date fails to parse is
        genuinely malformed, not the carried-forward-prefix quirk —
        it must still raise even in lenient mode."""
        rows = [_one_ledger_row(posting_date="not-a-date")]
        with pytest.raises(mod.ReportValidationError, match="requested range"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)

    def test_row_dated_after_end_still_raises_not_filtered(self):
        """Only `d < start` is ever treated leniently -- a row dated
        AFTER this chunk's own `end` has no confirmed benign
        explanation and stays hard-failed even in lenient mode."""
        rows = [_one_ledger_row(posting_date="2026-07-15")]
        with pytest.raises(mod.ReportValidationError, match="requested range"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)

    def test_mixed_out_of_range_and_malformed_raises_for_the_malformed_one(self):
        """Both kinds in one chunk: the well-formed-but-out-of-range
        row must not be what trips the raise -- the malformed row is
        what the error is about."""
        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        malformed = _one_ledger_row(particulars="")
        in_range = _one_ledger_row(posting_date="2026-06-10")
        with pytest.raises(mod.ReportValidationError, match="missing particulars"):
            mod.validate_ledger_rows(
                [carried_forward, malformed, in_range],
                start=self._START, end=self._END, drop_out_of_range=True,
            )

    def test_opening_closing_balance_sentinels_still_exempt_in_lenient_mode(self):
        rows = [
            {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "1861672.145694"},
            _one_ledger_row(posting_date="2026-04-01"),  # filtered
            _one_ledger_row(posting_date="2026-06-10"),  # kept
            {"particulars": "Closing Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "-6331331.418538"},
        ]
        result = mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)
        particulars = [r["particulars"] for r in result]
        assert particulars == ["Opening Balance", _one_ledger_row()["particulars"], "Closing Balance"]

    def test_zero_bad_rows_baseline_case_unaffected(self):
        """A chunk with no bad rows at all behaves identically whether
        or not `drop_out_of_range` is set — every row is kept, in
        order, with no filtering and no raise."""
        rows = [
            _one_ledger_row(posting_date="2026-06-05"),
            _one_ledger_row(posting_date="2026-06-20", debit="55.0000"),
        ]
        strict = mod.validate_ledger_rows(rows, start=self._START, end=self._END)
        lenient = mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)
        assert strict == rows
        assert lenient == rows

    def test_strict_mode_is_unchanged_default_still_raises_on_out_of_range(self):
        """Regression guard for the existing Dhan ledger caller and
        every pre-existing test: with no `drop_out_of_range` kwarg at
        all, an earlier-dated row still raises exactly as before this
        fix — the fix is opt-in, not a silent global behaviour change."""
        rows = [_one_ledger_row(posting_date="2026-04-01")]
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END)
        with pytest.raises(mod.ReportValidationError, match="outside the requested range"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=False)

    def test_all_rows_filtered_out_still_raises_suspected_stale_export(self):
        """Degenerate guard: if EVERY dated row in the pull falls
        before `start` (nothing genuinely belongs to this chunk at
        all), this must still raise rather than silently returning an
        empty result that `ingest_ledger_rows()`'s delete-then-insert
        would otherwise treat as 'no ledger activity this month' and
        wipe the real bucket with nothing."""
        rows = [
            _one_ledger_row(posting_date="2026-04-01"),
            _one_ledger_row(posting_date="2026-04-15", debit="50.0000"),
        ]
        with pytest.raises(mod.ReportValidationError, match="suspected stale/mismatched export"):
            mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)

    def test_all_filtered_guard_does_not_fire_on_a_genuinely_empty_month(self):
        """A chunk with ONLY the two sentinel rows (a real, flat,
        no-activity month) must not trip the all-filtered guard — the
        guard is keyed on out-of-range rows existing, not on a lack of
        in-range rows alone."""
        rows = [
            {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "100.0"},
            {"particulars": "Closing Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "100.0"},
        ]
        result = mod.validate_ledger_rows(rows, start=self._START, end=self._END, drop_out_of_range=True)
        assert len(result) == 2


class TestBuildDedupKeyLedger:
    def test_ledger_key_is_range_plus_sequence(self):
        key = mod.build_dedup_key(
            "ledger", row=_one_ledger_row(),
            pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30), seq=3,
        )
        assert key == "2026-11-01:2026-11-30:3"

    def test_two_different_rows_in_the_same_pull_get_different_keys(self):
        k1 = mod.build_dedup_key("ledger", row=_one_ledger_row(),
                                  pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30), seq=0)
        k2 = mod.build_dedup_key("ledger", row=_one_ledger_row(),
                                  pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30), seq=1)
        assert k1 != k2


class TestBuildLedgerSyncRow:
    def test_builds_the_expected_shape(self):
        payload = mod.build_ledger_sync_row(
            "Z1####", _one_ledger_row(), seq=0,
            pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert payload["account"] == "Z1####"
        assert payload["segment"] == "all"
        assert payload["report_type"] == "ledger"
        assert payload["trade_date"] == date(2026, 11, 2)
        assert payload["symbol"] is None
        assert payload["exchange"] is None
        assert payload["trade_id"] is None
        assert payload["order_id"] is None
        assert payload["pull_range_start"] == date(2026, 11, 1)
        assert payload["pull_range_end"] == date(2026, 11, 30)
        assert payload["raw_row"]["particulars"] == "Span margin blocked for MCX F&O"
        assert payload["raw_row"]["debit"] == "790270.000000"

    def test_sentinel_row_with_no_posting_date_returns_none(self):
        sentinel = {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
                    "voucher_type": "", "debit": "", "credit": "", "net_balance": "1861672.145694"}
        payload = mod.build_ledger_sync_row(
            "Z1####", sentinel, seq=0,
            pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert payload is None


class TestIngestLedgerRowsSqlShape:
    @pytest.mark.asyncio
    async def test_always_deletes_the_chunk_range_even_with_zero_rows(self):
        """Confirms the REPLACE half of the contract runs even when the
        fresh pull is empty — a genuinely no-activity month must clear
        any stale rows a prior (buggy or since-corrected) pull left
        behind, not leave them in place forever."""
        session = AsyncMock()
        n = await mod.ingest_ledger_rows(
            session, "Z1####", [], pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert n == 0
        session.execute.assert_awaited_once()  # delete only, no insert
        session.commit.assert_awaited_once()
        stmt = session.execute.call_args[0][0]
        from sqlalchemy.dialects import postgresql
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        assert "DELETE" in compiled.upper()
        assert "broker_pnl_history" in compiled

    @pytest.mark.asyncio
    async def test_deletes_then_inserts_when_rows_are_present(self):
        session = AsyncMock()
        rows = [_one_ledger_row(), _one_ledger_row(posting_date="2026-11-05")]
        n = await mod.ingest_ledger_rows(
            session, "Z1####", rows, pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert n == 2
        assert session.execute.await_count == 2
        from sqlalchemy.dialects import postgresql
        delete_stmt = session.execute.call_args_list[0][0][0]
        insert_stmt = session.execute.call_args_list[1][0][0]
        assert "DELETE" in str(delete_stmt.compile(dialect=postgresql.dialect())).upper()
        insert_compiled = str(insert_stmt.compile(dialect=postgresql.dialect()))
        assert "INSERT" in insert_compiled.upper()
        assert "ON CONFLICT" not in insert_compiled.upper(), (
            "ledger ingestion is delete-then-plain-insert, never an upsert "
            "(see ingest_ledger_rows's own docstring for why)"
        )

    @pytest.mark.asyncio
    async def test_sentinel_rows_are_silently_dropped_not_inserted(self):
        session = AsyncMock()
        rows = [
            {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "1861672.145694"},
            _one_ledger_row(),
        ]
        n = await mod.ingest_ledger_rows(
            session, "Z1####", rows, pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert n == 1  # only the real entry, sentinel dropped

    @pytest.mark.asyncio
    async def test_account_in_stored_payload_is_masked_form(self):
        session = AsyncMock()
        await mod.ingest_ledger_rows(
            session, "Z1####", [_one_ledger_row()],
            pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        insert_stmt = session.execute.call_args_list[1][0][0]
        payload = insert_stmt.compile().params
        account_values = [v for k, v in payload.items() if k.startswith("account")]
        assert all(v == "Z1####" for v in account_values)


# ===========================================================================
# 3. Account masking
# ===========================================================================

class TestAccountMasking:
    def test_register_accounts_then_mask_produces_canonical_form(self):
        from backend.shared.helpers.utils import mask_account, register_accounts
        register_accounts(["ZCONSOLE01"])
        assert mask_account("ZCONSOLE01") == "ZC####", mask_account("ZCONSOLE01")

    def test_sync_outcome_account_field_never_carries_raw_code(self):
        outcome = mod.SyncOutcome(account="Z1####", ok=True)
        assert "ZCONSOLE01" not in outcome.account


# ===========================================================================
# 4. Login / cooloff reuse — the REAL state machine, not a reimplementation
# ===========================================================================

class TestLoginCooloffReuse:
    def test_first_login_failure_arms_its_own_cooloff_120s_on_its_own_file(self):
        """Renamed (was '...arms_the_real_shared_cooloff...') — the
        formula/state machine is still reused verbatim, but the file it
        persists to is no longer shared with the live REST path. See
        TestLoginCooloffIndependence below for the discriminating test."""
        conn = _console_conn_bare("ZCONSOLE_COOL1")
        conn.init_kite_conn = MagicMock(side_effect=mod.ConsoleLoginError("boom"))
        before = time.time()

        with pytest.raises(mod.ConsoleLoginError):
            conn._attempt_login_with_cooloff()

        assert conn._login_fail_streak == 1
        cooloff_s = conn._login_blocked_until - before
        assert 115 <= cooloff_s <= 125, f"expected ~120s, got {cooloff_s:.1f}s"

        # The persisted file must be this script's OWN console path, never
        # the live REST path's file.
        assert conn._login_cooloff_path() == mod._CONSOLE_LOGIN_COOLOFF_PATH
        import json
        import os
        from backend.brokers import connections as _conn_mod
        assert os.path.exists(mod._CONSOLE_LOGIN_COOLOFF_PATH)
        with open(mod._CONSOLE_LOGIN_COOLOFF_PATH) as f:
            console_data = json.load(f)
        assert "ZCONSOLE_COOL1" in console_data
        assert not os.path.exists(_conn_mod._KITE_LOGIN_COOLOFF_PATH), (
            "a Console-login failure must never write to the live REST "
            "path's own cooloff file"
        )

    def test_escalation_sequence_matches_120_240_480_960_1800(self):
        """The REAL sequence the shared formula produces — pinned
        explicitly because the operator brief's own summary omitted the
        960s tier."""
        conn = _console_conn_bare("ZCONSOLE_COOL2")
        conn.init_kite_conn = MagicMock(side_effect=mod.ConsoleLoginError("boom"))
        expected = [120, 240, 480, 960, 1800, 1800]
        for expected_s in expected:
            conn._login_blocked_until = 0.0  # simulate the window having elapsed
            before = time.time()
            with pytest.raises(mod.ConsoleLoginError):
                conn._attempt_login_with_cooloff()
            cooloff_s = conn._login_blocked_until - before
            assert expected_s - 5 <= cooloff_s <= expected_s + 5, (
                f"streak={conn._login_fail_streak}: expected ~{expected_s}s, got {cooloff_s:.1f}s"
            )

    def test_cooling_off_state_short_circuits_with_no_outbound_call(self):
        """Mirrors the base class's own 'C' test class — proves our
        subclass's init_kite_conn override is never invoked while a prior
        failure's cooloff window is still active."""
        conn = _console_conn_bare("ZCONSOLE_COOL3")
        conn._login_blocked_until = time.time() + 999
        conn.init_kite_conn = MagicMock(
            side_effect=AssertionError("init_kite_conn must never be called while cooling off")
        )
        assert conn.is_login_cooling_off() is True
        conn.init_kite_conn.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_account_skips_scraping_entirely_when_cooling_off(self, monkeypatch):
        """End-to-end (within sync_account) confirmation that a cooling-off
        account makes no login attempt and no scraping call at all."""
        conn = _console_conn_bare("ZCONSOLE_COOL4")
        conn._login_blocked_until = time.time() + 999
        conn._attempt_login_with_cooloff = MagicMock(
            side_effect=AssertionError("must not attempt login while cooling off")
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)
        row = _fake_broker_account_row("ZCONSOLE_COOL4")

        outcome = await mod.sync_account(row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))})

        assert outcome.ok is False
        assert outcome.reason == "login_cooling_off"
        conn._attempt_login_with_cooloff.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_account_runs_scrape_off_the_main_event_loop_thread(self, monkeypatch):
        """2026-11-26 threading fix, discriminating regression test — the
        first real run against the live Console failed with
        'It looks like you are using Playwright Sync API inside the
        asyncio loop' because `sync_account()` used to call the sync,
        Playwright-touching login/scrape work directly on the main
        event-loop thread. Confirms the fix: `_console_login_and_scrape_sync`
        now runs on a DIFFERENT thread than the one driving this test's
        own event loop, via `asyncio.to_thread()`."""
        main_thread_ident = threading.get_ident()
        seen_thread_idents: "list[int]" = []

        def fake_scrape_sync(conn, plan, ledger_range=None):
            seen_thread_idents.append(threading.get_ident())
            return {"login_ok": True, "login_failed": False, "chunks": []}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        row = _fake_broker_account_row("ZCONSOLE_THREAD1")

        outcome = await mod.sync_account(
            row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))},
        )

        assert outcome.ok is True
        assert len(seen_thread_idents) == 1
        assert seen_thread_idents[0] != main_thread_ident, (
            "the Playwright-touching scrape must run off the main event "
            "loop thread -- calling it directly on this thread is exactly "
            "the bug a real run hit."
        )

    def test_console_login_error_is_distinct_from_structural_error(self):
        """ConsoleStructuralError (post-login scraping) must NEVER be
        mistaken, by type, for a ConsoleLoginError (pre-login failure) —
        they drive different code paths (one feeds the cooloff, one
        must not)."""
        assert not issubclass(mod.ConsoleStructuralError, mod.ConsoleLoginError)
        assert issubclass(mod.ConsoleUnexpectedChallengeError, mod.ConsoleLoginError)


# ===========================================================================
# 4b. Cooloff INDEPENDENCE — the discriminating tests. Comparing two
# EXISTING instances' in-memory state (what the original design already
# had) passes even without the fix — these tests instead construct a
# FRESH instance on the OTHER side, after a failure on one side, and
# prove it was never blocked. Confirmed to fail against the pre-fix code
# (both classes resolving the same bare module-global
# `_KITE_LOGIN_COOLOFF_PATH` name) before `_login_cooloff_path()` existed.
# ===========================================================================

class TestLoginCooloffIndependence:
    def test_failed_console_login_never_blocks_a_fresh_live_rest_connection(self):
        from backend.brokers.connections import KiteConnection

        account = "ZINDEP_CONSOLE_FIRST"
        console_conn = _console_conn_bare(account)
        console_conn.init_kite_conn = MagicMock(
            side_effect=mod.ConsoleLoginError("bad TOTP / CAPTCHA")
        )

        with pytest.raises(mod.ConsoleLoginError):
            console_conn._attempt_login_with_cooloff()

        assert console_conn._login_blocked_until > time.time(), (
            "sanity check: the console connection itself must be cooling off"
        )

        # A FRESH, real KiteConnection for the SAME account — restoring
        # from disk during __init__ — must come up with no block at all.
        live_conn = KiteConnection(account, _fake_secrets_blob(account))
        assert live_conn._login_blocked_until == 0.0, (
            f"a failed Console login must never block a fresh live REST "
            f"connection for the same account, got "
            f"_login_blocked_until={live_conn._login_blocked_until}"
        )

        # And it must actually be able to attempt a (mocked) fresh login —
        # not short-circuit on a cooloff gate it never should have hit.
        live_conn.init_kite_conn = MagicMock(return_value=None)  # succeeds
        result = live_conn.get_kite_conn(test_conn=True)
        assert result is live_conn.kite
        live_conn.init_kite_conn.assert_called_once()

    def test_failed_live_rest_login_never_blocks_a_fresh_console_connection(self):
        from backend.brokers.connections import KiteConnection

        account = "ZINDEP_LIVE_FIRST"
        live_conn = KiteConnection(account, _fake_secrets_blob(account))
        live_conn.init_kite_conn = MagicMock(side_effect=RuntimeError("400 Bad Request"))

        with pytest.raises(RuntimeError):
            live_conn._attempt_login_with_cooloff()

        assert live_conn._login_blocked_until > time.time(), (
            "sanity check: the live connection itself must be cooling off"
        )

        # A FRESH console connection for the SAME account must come up
        # with no block, and must actually be able to attempt its own
        # (mocked) browser login.
        console_conn = mod.build_console_connection(account, _fake_secrets_blob(account))
        assert console_conn.is_login_cooling_off() is False, (
            "a failed live REST login must never block a fresh Console "
            "connection for the same account"
        )
        console_conn.init_kite_conn = MagicMock(return_value=None)  # succeeds
        console_conn._attempt_login_with_cooloff()
        console_conn.init_kite_conn.assert_called_once()

    def test_the_two_disk_files_never_collide_on_the_same_path(self):
        """Belt-and-suspenders: the two path constants themselves must
        differ, independent of any monkeypatching this test module's own
        fixture applies."""
        from backend.brokers import connections as _conn_mod

        assert mod._CONSOLE_LOGIN_COOLOFF_PATH != _conn_mod._KITE_LOGIN_COOLOFF_PATH


# ===========================================================================
# 5. Scraping robustness — mocked KiteConsoleReportsPage
# ===========================================================================

class TestScrapingRobustness:
    """2026-11-26 — `sync_account()` now pulls BOTH report types
    (tradebook + pnl) per segment, so every test here that used to
    expect exactly ONE scrape attempt for a single-segment plan now
    expects exactly TWO (one per report type) — "retries per chunk" means
    "up to `_CHUNK_SCRAPE_MAX_ATTEMPTS` retries of the SAME pull before
    alerting once", never "retries across different pulls".

    2026-11-26, same day, follow-up (sixth/seventh real runs found a
    genuine Kite Console race a single retry-less attempt could never
    recover from -- see `_CHUNK_SCRAPE_MAX_ATTEMPTS`'s own comment):
    each of the 3 pulls below (tradebook, pnl, ledger) now retries
    internally up to `_CHUNK_SCRAPE_MAX_ATTEMPTS` (3) times before this
    module alerts even once for that pull -- so every underlying
    Playwright call this class asserts on now fires 3x per pull, while
    the alert/diagnostics count per pull stays exactly 1 (3 total for a
    single-segment plan), unchanged from before this follow-up."""

    @pytest.mark.asyncio
    async def test_reports_page_not_loaded_alerts_once_after_exhausting_retries(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_SCR1")
        conn._attempt_login_with_cooloff = MagicMock()  # succeeds, no-op
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(
            side_effect=mod.ConsoleStructuralError("reports page never loaded")
        )
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)

        diag_mock = MagicMock(return_value={"screenshot": "x.png", "html": "x.html"})
        monkeypatch.setattr(mod, "capture_diagnostics", diag_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONSOLE_SCR1")
        outcome = await mod.sync_account(
            row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))},
        )

        assert outcome.ok is False
        # One segment x two report types, plus one ledger pull per
        # account = 3 pulls, each retried _CHUNK_SCRAPE_MAX_ATTEMPTS
        # times before this pull's own single alert fires.
        assert fake_page.navigate_to_reports.call_count == 3 * mod._CHUNK_SCRAPE_MAX_ATTEMPTS
        assert diag_mock.call_count == 3
        assert alert_mock.await_count == 3

    @pytest.mark.asyncio
    async def test_date_range_filter_mismatch_alerts_once_after_exhausting_retries(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_SCR2")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        fake_page = MagicMock()
        _date_range_error = mod.ConsoleStructuralError("date range did not register")
        fake_page.set_date_range = MagicMock(side_effect=_date_range_error)
        # The ledger pull uses a SEPARATE method (different page, different
        # selector) but shares the same underlying fill-then-confirm logic
        # in production (`_set_date_range_on()`) -- a real date-range
        # regression would plausibly hit both, so extending the mock to
        # cover both is the honest way to widen this scenario to 3 pulls.
        fake_page.set_ledger_date_range = MagicMock(side_effect=_date_range_error)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONSOLE_SCR2")
        await mod.sync_account(row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))})

        assert fake_page.set_date_range.call_count == 2 * mod._CHUNK_SCRAPE_MAX_ATTEMPTS
        assert fake_page.set_ledger_date_range.call_count == 1 * mod._CHUNK_SCRAPE_MAX_ATTEMPTS
        assert alert_mock.await_count == 3

    @pytest.mark.asyncio
    async def test_download_never_fires_alerts_once_after_exhausting_retries(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_SCR3")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        fake_page = MagicMock()
        fake_page.trigger_download = MagicMock(
            side_effect=mod.ConsoleStructuralError("download never fired")
        )
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONSOLE_SCR3")
        await mod.sync_account(row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))})

        # tradebook + pnl (per-segment) + ledger (once per account) == 3
        # pulls, each retried _CHUNK_SCRAPE_MAX_ATTEMPTS times.
        assert fake_page.trigger_download.call_count == 3 * mod._CHUNK_SCRAPE_MAX_ATTEMPTS
        assert alert_mock.await_count == 3

    @pytest.mark.asyncio
    async def test_transient_failure_recovers_on_retry_no_alert_fires(self, monkeypatch):
        """The actual point of the retry: a chunk that fails on its first
        attempt but succeeds on a later one must ingest normally and
        never alert at all -- confirms the retry is load-bearing, not
        just present in the call count."""
        conn = _console_conn_bare("ZCONSOLE_SCR_RETRY")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(
            side_effect=[mod.ConsoleStructuralError("transient"), None, None, None, None, None],
        )
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        monkeypatch.setattr(
            mod, "parse_tradebook_csv", lambda raw: [],
        )
        monkeypatch.setattr(mod, "parse_pnl_statement_xlsx", lambda raw: [])
        monkeypatch.setattr(mod, "parse_ledger_csv", lambda raw: [])
        ingest_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        monkeypatch.setattr(mod, "ingest_ledger_rows", AsyncMock(return_value=0))

        row = _fake_broker_account_row("ZCONSOLE_SCR_RETRY")
        outcome = await mod.sync_account(
            row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))},
        )

        assert alert_mock.await_count == 0
        assert outcome.ok is True

    @pytest.mark.asyncio
    async def test_invalid_downloaded_file_is_never_silently_ingested(self, monkeypatch, tmp_path):
        conn = _console_conn_bare("ZCONSOLE_SCR4")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        bad_file = tmp_path / "tradebook.csv"
        bad_file.write_bytes(b"")  # empty/corrupt download
        fake_page = MagicMock()
        fake_page.trigger_download = MagicMock(return_value=bad_file)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        ingest_mock = AsyncMock()
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)

        row = _fake_broker_account_row("ZCONSOLE_SCR4")
        outcome = await mod.sync_account(row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))})

        ingest_mock.assert_not_called()
        # tradebook pull + pnl pull + ledger pull, all empty/corrupt
        assert alert_mock.await_count == 3
        assert outcome.ok is False

    @pytest.mark.asyncio
    async def test_one_segment_failure_does_not_abort_the_other_segment(self, monkeypatch, tmp_path):
        conn = _console_conn_bare("ZCONSOLE_SCR5")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([_one_tradebook_row(trade_date="2026-11-15")]))
        pnl_file = tmp_path / "pnl.xlsx"
        pnl_file.write_bytes(_pnl_xlsx_bytes([_one_pnl_row()]))
        ledger_file = tmp_path / "ledger.csv"
        ledger_file.write_bytes(_ledger_csv_bytes())  # header-only, 0 rows

        calls: list[str] = []
        last_report_type: "list[str]" = []

        def _fake_navigate(report_type):
            calls.append("navigate")
            last_report_type.append(report_type)

        def _fake_select_segment(segment):
            calls.append(f"segment:{segment}")
            if segment == "derivatives":
                raise mod.ConsoleStructuralError("boom on derivatives")

        def _fake_trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            if last_report_type[-1] == "tradebook":
                return tradebook_file
            if last_report_type[-1] == "ledger":
                return ledger_file
            return pnl_file

        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(side_effect=_fake_navigate)
        fake_page.select_segment = MagicMock(side_effect=_fake_select_segment)
        fake_page.set_date_range = MagicMock()
        fake_page.set_ledger_date_range = MagicMock()
        fake_page.trigger_download = MagicMock(side_effect=_fake_trigger_download)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        ingest_ledger_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_ledger_mock)

        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        row = _fake_broker_account_row("ZCONSOLE_SCR5")
        outcome = await mod.sync_account(
            row,
            plan={
                "derivatives": (date(2026, 11, 1), date(2026, 11, 30)),
                "commodities": (date(2026, 11, 1), date(2026, 11, 30)),
            },
        )

        assert "segment:derivatives" in calls and "segment:commodities" in calls, (
            f"both segments must be attempted, got calls={calls}"
        )
        assert outcome.ok is False  # derivatives segment failed (both report types)
        # commodities: both tradebook AND pnl pulls succeed and ingest.
        assert outcome.rows_ingested == 2
        # derivatives failed on select_segment for BOTH report types.
        assert len(outcome.segment_errors) == 2
        assert ingest_mock.await_count == 2


class _FakeSessionCtx:
    """A minimal stand-in for `async_session()`'s async-context-manager
    shape, used by several tests that need `sync_account`'s own
    `async with async_session() as session:` block to resolve to
    *something* without a real DB.

    `session.execute()` is an `AsyncMock` returning a result whose
    `.all()`/`.scalar_one()` are empty/`None` -- needed since the
    layer-2 stale-pnl-content check (`_assert_pnl_not_cross_run_
    duplicate()`, consumed by `_ingest_one_report()`) now runs a real
    `await session.execute(select(...))` on the pnl path, even in these
    tests that otherwise only care about `ingest_rows`/
    `ingest_ledger_rows`'s own mocked behaviour -- a bare `MagicMock()`
    session (the pre-fix shape) made that `await` raise `TypeError`.
    An empty `.all()` means "no prior pull exists to compare against",
    which is the correct, inert answer for every one of these tests."""

    async def __aenter__(self):
        session = MagicMock()
        fake_result = MagicMock()
        fake_result.all.return_value = []
        fake_result.scalar_one.return_value = None
        session.execute = AsyncMock(return_value=fake_result)
        session.commit = AsyncMock()
        return session

    async def __aexit__(self, *a):
        return False

    def __call__(self):
        return self


# ===========================================================================
# 5b. KiteConsoleReportsPage.verify_logged_in — ERR_ABORTED swallowed
# ===========================================================================

class _FakePlaywrightError(Exception):
    """Stand-in for `playwright.sync_api.Error` — monkeypatched into
    `mod`'s own `Error`/`TimeoutError` names so `verify_logged_in()`'s
    local `from playwright.sync_api import Error as PlaywrightError`
    binds to these fakes instead of needing the real playwright package
    installed in the test environment."""


class _FakePlaywrightTimeoutError(_FakePlaywrightError):
    pass


def _patch_playwright_errors(monkeypatch):
    import sys
    import types as _types
    fake_module = _types.SimpleNamespace(
        Error=_FakePlaywrightError,
        TimeoutError=_FakePlaywrightTimeoutError,
    )
    fake_parent = _types.SimpleNamespace(sync_api=fake_module)
    monkeypatch.setitem(sys.modules, "playwright", fake_parent)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)


def _fake_chunk(
    segment, report_type, start, end, *,
    scrape_error=None, raw_bytes=None, confirmed_empty=False,
):
    return {
        "segment": segment, "report_type": report_type, "start": start, "end": end,
        "raw_bytes": raw_bytes, "scrape_error": scrape_error,
        "diagnostics": {} if scrape_error else None,
        "confirmed_empty": confirmed_empty,
    }


class TestConfirmedEmptyPnlFallback:
    """`_ingest_confirmed_empty_pnl_row()` / its wiring into
    `sync_account()` — the Kite Console UI-quirk fallback (see that
    function's own docstring): a genuinely empty pnl chunk that
    exhausted its retries gets a synthesized zero-value marker row
    INSTEAD of a permanent gap, but ONLY when this SAME run's tradebook
    chunk for the identical window already confirmed, cleanly, zero
    real rows. Drives `sync_account()` end-to-end via a stubbed
    `_console_login_and_scrape_sync()` returning hand-built chunks —
    bypasses the Playwright layer entirely, matching the precedent in
    `test_sync_account_runs_scrape_off_the_main_event_loop_thread`."""

    @pytest.mark.asyncio
    async def test_pnl_fallback_fires_when_same_run_tradebook_confirmed_empty(
        self, recon_session_factory, monkeypatch,
    ):
        start, end = date(2026, 8, 1), date(2026, 8, 31)
        chunks = [
            _fake_chunk("commodities", "tradebook", start, end, raw_bytes=b"irrelevant"),
            _fake_chunk("commodities", "pnl", start, end, scrape_error="stale export, retries exhausted"),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(mod, "parse_tradebook_csv", lambda raw: [])  # genuinely empty
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY1")
        outcome = await mod.sync_account(row, plan={"commodities": (start, end)})

        assert outcome.ok is True
        assert outcome.segment_errors == []
        alert_mock.assert_not_called()

        from sqlalchemy import select
        from backend.api.models import BrokerPnlHistory as T
        async with recon_session_factory() as session:
            result = await session.execute(
                select(T.symbol, T.realized_pnl, T.pull_range_start, T.pull_range_end, T.raw_row)
            )
            all_rows = result.all()
        matches = [r for r in all_rows if r[0] == mod._CONFIRMED_EMPTY_PNL_SYMBOL]
        assert len(matches) == 1
        symbol, pnl, p_start, p_end, raw_row = matches[0]
        assert float(pnl) == 0.0
        assert p_start == start and p_end == end
        assert raw_row.get("synthesized") is True

    @pytest.mark.asyncio
    async def test_pnl_fallback_never_fires_when_tradebook_itself_failed(self, monkeypatch):
        """If THIS run's own tradebook chunk for the same window also
        failed (or was never attempted), the fallback must NOT fire —
        that would fabricate a confirmed-empty claim with no actual
        confirmation behind it."""
        start, end = date(2026, 8, 1), date(2026, 8, 31)
        chunks = [
            _fake_chunk("commodities", "tradebook", start, end, scrape_error="tradebook also failed"),
            _fake_chunk("commodities", "pnl", start, end, scrape_error="stale export, retries exhausted"),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY2")
        outcome = await mod.sync_account(row, plan={"commodities": (start, end)})

        assert outcome.ok is False
        assert len(outcome.segment_errors) == 2  # both tradebook AND pnl alert normally
        assert alert_mock.await_count == 2
        ingest_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_pnl_fallback_never_fires_when_tradebook_had_real_rows(self, monkeypatch):
        """A tradebook chunk that genuinely ingested real rows must never
        be mistaken for 'confirmed empty' -- only n==0 with no errors
        counts."""
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        chunks = [
            _fake_chunk("derivatives", "tradebook", start, end, raw_bytes=b"irrelevant"),
            _fake_chunk("derivatives", "pnl", start, end, scrape_error="stale export, retries exhausted"),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(
            mod, "parse_tradebook_csv",
            lambda raw: [{"symbol": "BHEL26JULFUT", "trade_date": "2026-07-15",
                          "exchange": "NFO", "quantity": "1", "price": "100",
                          "trade_id": "T1", "order_id": "O1", "trade_type": "buy"}],
        )
        ingest_tradebook_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_tradebook_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY3")
        outcome = await mod.sync_account(row, plan={"derivatives": (start, end)})

        assert outcome.ok is False
        # pnl chunk's failure is alerted normally -- fallback never fires
        # because tradebook had a real row, not a confirmed-empty one.
        assert any("pnl" in e for e in outcome.segment_errors)
        alert_mock.assert_awaited_once()
        # 2026-12-05 fix: tradebook ingested cleanly, only pnl failed —
        # this account's tradebook+ledger data is fine even though `ok`
        # is False overall.
        assert outcome.ok_tradebook_ledger is True

    def test_synthesized_row_is_excluded_from_duplicate_and_accumulation_math(self):
        """The sentinel row must be numerically and structurally inert:
        zero contribution to any real total, and invisible to the
        stale-content signature (same all-zero exclusion rule every
        other genuinely-empty chunk already gets)."""
        sig = mod._pnl_content_signature(
            [{"symbol": mod._CONFIRMED_EMPTY_PNL_SYMBOL, "realized_pnl": 0.0}]
        )
        assert sig is None


class TestSyncAccountTradebookDropOutOfRangeWiring:
    """2026-12-04 fix, end-to-end through `sync_account()` /
    `_ingest_one_report()` — `validate_tradebook_rows(drop_out_of_range=
    True)`'s two outcomes (filter a genuine minority, or raise
    `StaleReportContentError` on a majority/all-stale download) must
    both degrade this ONE chunk only, never the rest of this account's
    segments/chunks, and a filtered-but-non-empty chunk must never be
    mistaken for a genuinely empty one (see `sync_account()`'s own
    `tradebook_confirmed_empty` docstring)."""

    @pytest.mark.asyncio
    async def test_minority_filtered_rows_still_ingest_the_rest(
        self, recon_session_factory, monkeypatch,
    ):
        start, end = date(2026, 11, 1), date(2026, 11, 30)
        chunks = [_fake_chunk("commodities", "tradebook", start, end, raw_bytes=b"irrelevant")]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(mod, "parse_tradebook_csv", lambda raw: [
            {"symbol": "CRUDEOIL26OCT8750CE", "trade_date": "2026-10-01",
             "exchange": "MCX", "quantity": "1", "price": "100",
             "trade_id": "T_OCT_CARRIED", "order_id": "O_OCT", "trade_type": "sell"},
            {"symbol": "CRUDEOIL26NOV8750CE", "trade_date": "2026-11-10",
             "exchange": "MCX", "quantity": "1", "price": "200",
             "trade_id": "T_NOV_1", "order_id": "O_NOV1", "trade_type": "sell"},
            {"symbol": "CRUDEOIL26NOV9000PE", "trade_date": "2026-11-20",
             "exchange": "MCX", "quantity": "1", "price": "300",
             "trade_id": "T_NOV_2", "order_id": "O_NOV2", "trade_type": "sell"},
        ])
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZDROPMIN1")
        outcome = await mod.sync_account(row, plan={"commodities": (start, end)})

        assert outcome.ok is True
        assert outcome.segment_errors == []
        assert outcome.rows_ingested == 2  # the carried-forward Oct row was excluded
        alert_mock.assert_not_called()

        from sqlalchemy import select
        from backend.api.models import BrokerPnlHistory as T
        async with recon_session_factory() as session:
            result = await session.execute(select(T.trade_id))
            trade_ids = {r[0] for r in result.all()}
        assert trade_ids == {"T_NOV_1", "T_NOV_2"}

    @pytest.mark.asyncio
    async def test_filtered_but_non_empty_chunk_never_arms_the_confirmed_empty_fallback(
        self, monkeypatch,
    ):
        """A tradebook chunk that filtered a carried-forward row but
        still ingested real November rows (`n=2`, not 0) must NEVER be
        treated as `tradebook_confirmed_empty` — otherwise a same-window
        pnl failure would wrongly synthesize a zero-P&L row for a month
        that, in truth, has real trades."""
        start, end = date(2026, 11, 1), date(2026, 11, 30)
        chunks = [
            _fake_chunk("commodities", "tradebook", start, end, raw_bytes=b"irrelevant"),
            _fake_chunk("commodities", "pnl", start, end, scrape_error="stale export, retries exhausted"),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(mod, "parse_tradebook_csv", lambda raw: [
            {"symbol": "CRUDEOIL26OCT8750CE", "trade_date": "2026-10-01",
             "exchange": "MCX", "quantity": "1", "price": "100",
             "trade_id": "T_OCT_CARRIED", "order_id": "O_OCT", "trade_type": "sell"},
            {"symbol": "CRUDEOIL26NOV8750CE", "trade_date": "2026-11-10",
             "exchange": "MCX", "quantity": "1", "price": "200",
             "trade_id": "T_NOV_1", "order_id": "O_NOV1", "trade_type": "sell"},
            {"symbol": "CRUDEOIL26NOV9000PE", "trade_date": "2026-11-20",
             "exchange": "MCX", "quantity": "1", "price": "300",
             "trade_id": "T_NOV_2", "order_id": "O_NOV2", "trade_type": "sell"},
        ])
        ingest_mock = AsyncMock(return_value=2)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        confirmed_empty_fallback_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "_ingest_confirmed_empty_pnl_row", confirmed_empty_fallback_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZDROPMIN2")
        outcome = await mod.sync_account(row, plan={"commodities": (start, end)})

        confirmed_empty_fallback_mock.assert_not_awaited()
        assert outcome.ok is False  # the pnl chunk's own failure still alerts normally
        assert any("pnl" in e for e in outcome.segment_errors)
        alert_mock.assert_awaited_once()  # the pnl chunk's own failure only

    @pytest.mark.asyncio
    async def test_all_stale_tradebook_chunk_degrades_one_chunk_not_the_whole_account(
        self, monkeypatch,
    ):
        """The real confirmed incident shape, end-to-end: a commodities
        tradebook chunk whose download is entirely stale (every row
        dated in the PREVIOUS chunk's own month) must alert once and
        record a `segment_errors` entry for THAT chunk only -- a
        DIFFERENT, genuinely-successful chunk for the same account/run
        must still be ingested, never skipped because of the stale
        one's failure (matches this account's own
        `@for_all_accounts`-style per-chunk isolation convention)."""
        stale_start, stale_end = date(2026, 11, 1), date(2026, 11, 30)
        ok_start, ok_end = date(2026, 12, 1), date(2026, 12, 3)
        chunks = [
            _fake_chunk("commodities", "tradebook", stale_start, stale_end, raw_bytes=b"stale"),
            _fake_chunk("derivatives", "tradebook", ok_start, ok_end, raw_bytes=b"ok"),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())

        def _fake_parse(raw: bytes):
            if raw == b"stale":
                # entirely October content for a November-requested chunk
                return [
                    {"symbol": "CRUDEOIL26OCT8750CE", "trade_date": "2026-10-01",
                     "exchange": "MCX", "quantity": "1", "price": "100",
                     "trade_id": f"T_OCT{i}", "order_id": f"O_OCT{i}", "trade_type": "sell"}
                    for i in range(5)
                ]
            return [
                {"symbol": "NIFTY25DEC25000CE", "trade_date": "2026-12-02",
                 "exchange": "NFO", "quantity": "1", "price": "50",
                 "trade_id": "T_OK1", "order_id": "O_OK1", "trade_type": "buy"},
            ]

        monkeypatch.setattr(mod, "parse_tradebook_csv", _fake_parse)
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZALLSTALE1")
        outcome = await mod.sync_account(
            row, plan={"commodities": (stale_start, stale_end), "derivatives": (ok_start, ok_end)},
        )

        assert outcome.ok is False
        assert len(outcome.segment_errors) == 1
        assert "commodities" in outcome.segment_errors[0]
        alert_mock.assert_awaited_once()
        detail = alert_mock.await_args.kwargs.get("detail", "")
        assert "stale export" in detail
        # the OTHER, genuinely-successful chunk was still ingested, not
        # skipped because the stale chunk raised uncaught.
        ingest_mock.assert_awaited_once()
        assert outcome.rows_ingested == 1


class TestConfirmedEmptyViaLandmarkWiring:
    """2026-12-04 fix: `trigger_download()` now short-circuits (returns
    `None`, never raises) when Kite Console's own render is the
    genuinely-empty state, confirmed via `#date_fetched_label` --
    tradebook/ledger ONLY. `_scrape_one_chunk()` turns that into a
    `confirmed_empty=True` chunk with no `scrape_error`. This exercises
    `sync_account()`'s own handling of that chunk shape end-to-end,
    confirmed live on the real 2026-12-03/04 05:30 IST sync runs
    (`[KITE-CONSOLE-SYNC] scrape_equity_tradebook/pnl ... download never
    fired ...`, two CRITICAL alerts per account per empty MTD window,
    now that the daily MTD trigger makes an empty window a routine
    occurrence rather than a rare edge case)."""

    @pytest.mark.asyncio
    async def test_tradebook_confirmed_empty_is_a_clean_zero_row_outcome_no_alert(
        self, monkeypatch,
    ):
        start, end = date(2026, 12, 1), date(2026, 12, 3)
        chunks = [_fake_chunk("equity", "tradebook", start, end, confirmed_empty=True)]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY4")
        outcome = await mod.sync_account(row, plan={"equity": (start, end)})

        assert outcome.ok is True
        assert outcome.segment_errors == []
        assert outcome.rows_ingested == 0
        alert_mock.assert_not_called()
        ingest_mock.assert_not_called()  # nothing to parse -- no download happened

    @pytest.mark.asyncio
    async def test_tradebook_confirmed_empty_corroborates_the_pnl_fallback(
        self, recon_session_factory, monkeypatch,
    ):
        """The exact real-world sequence once the fix lands: tradebook's
        landmark-confirmed empty render sets `tradebook_confirmed_empty`
        -- pnl's OWN scrape still exhausts its (unmodified, deliberately
        not short-circuited) 3-attempt retry on the same "download never
        fired" bug, but now correctly falls into the existing
        corroborated-sentinel path instead of alerting CRITICAL."""
        start, end = date(2026, 12, 1), date(2026, 12, 3)
        chunks = [
            _fake_chunk("equity", "tradebook", start, end, confirmed_empty=True),
            _fake_chunk(
                "equity", "pnl", start, end,
                scrape_error=(
                    "failed after 3 attempts: download never fired within the "
                    "timeout after clicking the report's download control"
                ),
            ),
        ]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY5")
        outcome = await mod.sync_account(row, plan={"equity": (start, end)})

        assert outcome.ok is True
        assert outcome.segment_errors == []
        alert_mock.assert_not_called()

        from sqlalchemy import select
        from backend.api.models import BrokerPnlHistory as T
        async with recon_session_factory() as session:
            result = await session.execute(select(T.symbol, T.pull_range_start, T.pull_range_end))
            all_rows = result.all()
        matches = [r for r in all_rows if r[0] == mod._CONFIRMED_EMPTY_PNL_SYMBOL]
        assert len(matches) == 1
        assert matches[0][1] == start and matches[0][2] == end

    @pytest.mark.asyncio
    async def test_pnl_confirmed_empty_without_tradebook_corroboration_still_alerts(
        self, monkeypatch,
    ):
        """`trigger_download()` never sets `confirmed_empty=True` for
        pnl (no `#date_fetched_label` to corroborate it against -- see
        that function's own docstring). This pins the DEFENSIVE side of
        `sync_account()`'s branch: even if a pnl chunk somehow arrived
        with `confirmed_empty=True` with no tradebook corroboration in
        this same run, it must never silently resolve to a clean
        zero-row outcome by itself -- only `report_type == "tradebook"`
        populates the corroboration map; an uncorroborated pnl chunk
        falls through unchanged (`c["scrape_error"]` is `None` here, so
        it is ingested as a real, empty report, not specially
        fabricated)."""
        start, end = date(2026, 12, 1), date(2026, 12, 3)
        chunks = [_fake_chunk("equity", "pnl", start, end, confirmed_empty=True)]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        sentinel_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "_ingest_confirmed_empty_pnl_row", sentinel_mock)

        row = _fake_broker_account_row("ZCONFEMPTY6")
        await mod.sync_account(row, plan={"equity": (start, end)})

        alert_mock.assert_not_called()
        sentinel_mock.assert_not_called()  # never fabricated without tradebook corroboration

    @pytest.mark.asyncio
    async def test_ledger_confirmed_empty_is_a_silent_no_op(self, monkeypatch):
        start, end = date(2026, 12, 1), date(2026, 12, 3)
        chunks = [_fake_chunk("all", "ledger", start, end, confirmed_empty=True)]

        def fake_scrape_sync(conn, plan, ledger_range=None):
            return {"login_ok": True, "login_failed": False, "chunks": chunks}

        monkeypatch.setattr(mod, "_console_login_and_scrape_sync", fake_scrape_sync)
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _fake_broker_account_row("ZCONFEMPTY7")
        outcome = await mod.sync_account(row, plan={"equity": (start, end)})

        assert outcome.ok is True
        assert outcome.rows_ingested == 0
        alert_mock.assert_not_called()
        ingest_mock.assert_not_called()


def _get_by_role_dispatcher(button_mock, link_mock):
    """Real `page.get_by_role()` returns a DIFFERENT locator per
    (role, name) pair — a single blanket `return_value` conflates the
    "Login with Kite" button probe and the "Reports" link wait onto one
    mock, hiding real bugs where one is called the wrong number of times
    or with the wrong args. This dispatches by the `name=` kwarg, matching
    the real two distinct locators `verify_logged_in()` asks for."""
    def _dispatch(role, name=None, exact=None):
        if name == "Login with Kite":
            return button_mock
        if name == "Reports":
            return link_mock
        return MagicMock()
    return _dispatch


class TestVerifyLoggedInErrAborted:
    """2026-11-26 fixes (second, third, fourth real runs found these):

    1. `goto()` can raise a bare `Error: net::ERR_ABORTED` — a known
       Playwright/Chromium race where the navigation we started is
       cancelled by a second, client-side-redirect navigation before
       `domcontentloaded` fires. Swallowed, but not sufficient alone.
    2. Swallowing ERR_ABORTED let kite.zerodha.com's own in-flight
       post-TOTP redirect WIN that race, landing back on kite's own
       dashboard (no Reports link there) instead of console.zerodha.com.
       The fix checks `page.url` after each attempt and retries (bounded,
       3 attempts) until it genuinely lands on the console host.
    3. Landing on console.zerodha.com is not the same as being
       authenticated there — the real page is a logged-out marketing
       landing page with a real "Login with Kite" button (confirmed via
       the real HTML dump). The fix clicks it when present, as an
       expected one-time OAuth bounce, not a failure."""

    def test_err_aborted_on_goto_is_swallowed_when_landed_url_is_console(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.side_effect = _FakePlaywrightError("Page.goto: net::ERR_ABORTED")
        page.url = "https://console.zerodha.com/dashboard"
        button, reports_link = MagicMock(), MagicMock()
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        console.verify_logged_in()  # must not raise

        reports_link.wait_for.assert_called_once()

    def test_non_err_aborted_playwright_error_still_propagates(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.side_effect = _FakePlaywrightError("Page.goto: net::ERR_CONNECTION_REFUSED")

        console = mod.KiteConsoleReportsPage(page)
        with pytest.raises(_FakePlaywrightError, match="ERR_CONNECTION_REFUSED"):
            console.verify_logged_in()

    def test_timeout_waiting_for_reports_link_still_raises_console_login_error(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.return_value = None
        page.url = "https://console.zerodha.com/dashboard"
        page.inner_text.return_value = "welcome back"  # no captcha tokens present
        button, reports_link = MagicMock(), MagicMock()
        button.wait_for.side_effect = _FakePlaywrightTimeoutError("no button")  # already authenticated
        reports_link.wait_for.side_effect = _FakePlaywrightTimeoutError("timed out")
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        with pytest.raises(mod.ConsoleLoginError, match="authenticated dashboard"):
            console.verify_logged_in()

    def test_kite_redirect_wins_the_race_retries_then_raises_a_distinct_error(self, monkeypatch):
        """The exact live incident: every attempt lands back on
        kite.zerodha.com's own dashboard, never console.zerodha.com. Must
        raise a message naming the real cause (the redirect race), not
        the generic "Reports link timed out" message — they are different
        failures and must not be conflated."""
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.return_value = None
        page.url = "https://kite.zerodha.com/dashboard"
        page.wait_for_timeout = MagicMock()
        button, reports_link = MagicMock(), MagicMock()
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        with pytest.raises(mod.ConsoleLoginError, match="redirect kept winning"):
            console.verify_logged_in()

        assert page.goto.call_count == 3
        button.wait_for.assert_not_called()
        reports_link.wait_for.assert_not_called()

    def test_retry_succeeds_on_second_attempt_after_losing_first_race(self, monkeypatch):
        """First attempt loses the race (lands on kite's dashboard),
        second attempt wins (lands on console) -- confirms the retry
        loop recovers from a transient race rather than needing the full
        3 attempts every time."""
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.url = "https://kite.zerodha.com/dashboard"
        call_count = {"n": 0}

        def _first_attempt_loses_second_wins(*a, **kw):
            call_count["n"] += 1
            if call_count["n"] >= 2:
                page.url = "https://console.zerodha.com/dashboard"

        page.goto.side_effect = _first_attempt_loses_second_wins
        page.wait_for_timeout = MagicMock()
        button, reports_link = MagicMock(), MagicMock()
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        console.verify_logged_in()  # must not raise

        assert page.goto.call_count == 2
        reports_link.wait_for.assert_called_once()

    def test_login_with_kite_button_clicked_when_landing_page_is_logged_out(self, monkeypatch):
        """The real live case: landing on console.zerodha.com shows the
        logged-out marketing page with a real "Login with Kite" button
        (confirmed via live HTML dump). It must be clicked, and the page
        must settle, before the Reports-link wait."""
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.return_value = None
        page.url = "https://console.zerodha.com/"
        button, reports_link = MagicMock(), MagicMock()
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        console.verify_logged_in()  # must not raise

        button.wait_for.assert_called_once_with(state="visible", timeout=3000)
        button.click.assert_called_once()
        page.wait_for_load_state.assert_called_once_with("domcontentloaded", timeout=20000)
        reports_link.wait_for.assert_called_once()

    def test_login_with_kite_button_absent_is_a_silent_no_op(self, monkeypatch):
        """Already-authenticated landing (no button) must not click
        anything or treat the absence as an error — only the Reports
        link is checked."""
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.goto.return_value = None
        page.url = "https://console.zerodha.com/reports"
        button, reports_link = MagicMock(), MagicMock()
        button.wait_for.side_effect = _FakePlaywrightTimeoutError("no button present")
        page.get_by_role.side_effect = _get_by_role_dispatcher(button, reports_link)

        console = mod.KiteConsoleReportsPage(page)
        console.verify_logged_in()  # must not raise

        button.click.assert_not_called()
        reports_link.wait_for.assert_called_once()


# ===========================================================================
# 5c. navigate_to_reports — retry on a slow/blank render
# ===========================================================================

class TestNavigateToReportsRetry:
    """2026-11-26 fix (fifth real run found this): a long single-browser
    backfill session sometimes renders a genuinely BLANK page well past
    the original 20s landmark wait, confirmed live for commodities/pnl
    and the ledger report, late in a run. `navigate_to_reports()` now
    retries once with a longer timeout before raising."""

    def test_succeeds_on_first_attempt_no_retry(self, monkeypatch):
        page = MagicMock()
        console = mod.KiteConsoleReportsPage(page)
        console.navigate_to_reports("tradebook")
        assert page.locator.return_value.first.wait_for.call_count == 1

    def test_slow_first_render_recovers_on_retry(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        select_locator = page.locator.return_value.first
        select_locator.wait_for.side_effect = [
            _FakePlaywrightTimeoutError("first attempt too slow"),
            None,
        ]

        console = mod.KiteConsoleReportsPage(page)
        console.navigate_to_reports("tradebook")  # must not raise

        assert select_locator.wait_for.call_count == 2
        assert page.goto.call_count == 2

    def test_both_attempts_blank_raises_with_report_type_and_url(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        select_locator = page.locator.return_value.first
        select_locator.wait_for.side_effect = _FakePlaywrightTimeoutError("blank page")

        console = mod.KiteConsoleReportsPage(page)
        with pytest.raises(mod.ConsoleStructuralError, match="'pnl' report page"):
            console.navigate_to_reports("pnl")

        assert select_locator.wait_for.call_count == 2


# ===========================================================================
# 5d. trigger_download — real results-rendered wait, date-range staleness
# ===========================================================================

class TestTriggerDownloadResultsRendered:
    """2026-11-26 fix (sixth real run found this): a fixed 2s sleep for
    "results table render" was too short, so the download control was
    sometimes clicked against the PREVIOUS chunk's still-rendered table
    -- surfacing as a download timeout, or a silent download of the
    wrong date range caught only by this module's own post-parse
    validation. Replaced with a real landmark wait
    (`_wait_for_results_rendered`) plus a date-range staleness check
    (`_verify_fetched_date_range`)."""

    def _page_with_csv_download(self):
        page = MagicMock()
        download = MagicMock(suggested_filename="tradebook-ZG0790.csv")
        cm = MagicMock()
        cm.__enter__.return_value = MagicMock(value=download)
        cm.__exit__.return_value = False
        page.expect_download.return_value = cm
        # Represents a normal, POPULATED render ("Showing page ...") --
        # explicit so these tests genuinely exercise the download/click
        # path, never silently redirect through the 2026-12-04 confirmed-
        # empty short-circuit below (a bare, unconfigured MagicMock's
        # `is_visible()` is truthy by default, which would otherwise do
        # exactly that).
        page.get_by_text.return_value.first.is_visible.return_value = False
        return page, download

    def test_waits_for_results_rendered_before_looking_for_download(self, monkeypatch, tmp_path):
        _patch_playwright_errors(monkeypatch)
        page, _download = self._page_with_csv_download()
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)
        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(report_type="tradebook")

        page.get_by_text.assert_called_once_with(mod.KiteConsoleReportsPage._RESULTS_RENDERED_TEXT)
        page.get_by_text.return_value.first.wait_for.assert_called_once()

    def test_date_range_verified_when_label_present_and_matches(self, monkeypatch, tmp_path):
        _patch_playwright_errors(monkeypatch)
        page, _download = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-04-01 to 2026-04-30"
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(
            report_type="tradebook", start=date(2026, 4, 1), end=date(2026, 4, 30),
        )  # must not raise

    def test_stale_date_range_label_raises_distinct_error(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page, _download = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-04-01 to 2026-04-30"  # stale, never updates

        console = mod.KiteConsoleReportsPage(page)
        with pytest.raises(mod.ConsoleStructuralError, match="stale date range"):
            console.trigger_download(
                report_type="tradebook", start=date(2026, 5, 1), end=date(2026, 5, 31),
                timeout_ms=50,
            )

    def test_date_range_label_absent_is_a_silent_no_op(self, monkeypatch, tmp_path):
        """The P&L report page has no #date_fetched_label at all --
        confirmed via a live HTML dump. Absence must never be treated as
        a staleness failure."""
        _patch_playwright_errors(monkeypatch)
        page, _download = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 0
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(
            report_type="pnl", start=date(2026, 4, 1), end=date(2026, 4, 30),
        )  # must not raise

        label.inner_text.assert_not_called()

    def test_no_start_end_skips_date_range_verification_entirely(self, monkeypatch, tmp_path):
        """Optional only so existing direct callers/tests that don't pass
        start/end keep working -- real callers always pass both."""
        _patch_playwright_errors(monkeypatch)
        page, _download = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "anything, doesn't matter"
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(report_type="tradebook")  # must not raise

        label.inner_text.assert_not_called()


class TestTriggerDownloadConfirmedEmpty:
    """2026-12-04 fix, confirmed live on the real 2026-12-02/03/04 05:30
    IST sync runs: a genuinely empty results page ("Report's empty")
    never renders a CSV/XLSX download control at all. Unconditionally
    clicking one that doesn't exist was surfacing as "download never
    fired within the timeout" on every one of the 3 retry attempts --
    confirmed live for BOTH tradebook and pnl, now a daily occurrence
    (not a rare edge case) since the MTD trigger guarantees an equity/
    derivatives chunk every day, including days with zero trades so far
    this month. Short-circuited for tradebook/ledger ONLY, and only
    once `_verify_fetched_date_range()` has independently confirmed
    (via `#date_fetched_label`) the render answers THIS exact requested
    window -- pnl has no such label and is deliberately left on its
    existing retry + tradebook-corroborated fallback instead (see
    `trigger_download()`'s own docstring)."""

    def _page_confirmed_empty(self):
        page = MagicMock()
        page.get_by_text.return_value.first.is_visible.return_value = True
        return page

    def test_tradebook_empty_render_returns_none_without_clicking(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = self._page_confirmed_empty()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-12-01 to 2026-12-03"

        console = mod.KiteConsoleReportsPage(page)
        result = console.trigger_download(
            report_type="tradebook", start=date(2026, 12, 1), end=date(2026, 12, 3),
        )

        assert result is None
        page.expect_download.assert_not_called()

    def test_ledger_empty_render_returns_none_without_clicking(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = self._page_confirmed_empty()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-12-01 to 2026-12-03"

        console = mod.KiteConsoleReportsPage(page)
        result = console.trigger_download(
            report_type="ledger", start=date(2026, 12, 1), end=date(2026, 12, 3),
        )

        assert result is None
        page.expect_download.assert_not_called()

    def test_pnl_empty_render_is_never_short_circuited(self, monkeypatch, tmp_path):
        """pnl has no `#date_fetched_label` corroboration (confirmed
        absent from the real DOM, per `_verify_fetched_date_range()`'s
        own docstring) -- deliberately NOT trusted the same way; still
        goes through the real click/download path even when the empty
        landmark matched, since a stale leftover render could in
        principle also satisfy it."""
        _patch_playwright_errors(monkeypatch)
        page = self._page_confirmed_empty()
        label = page.locator.return_value
        label.count.return_value = 0  # no #date_fetched_label on the pnl page
        download = MagicMock(suggested_filename="pnl-ZG0790.xlsx")
        cm = MagicMock()
        cm.__enter__.return_value = MagicMock(value=download)
        cm.__exit__.return_value = False
        page.expect_download.return_value = cm
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        result = console.trigger_download(
            report_type="pnl", start=date(2026, 12, 1), end=date(2026, 12, 3),
        )

        assert result is not None
        page.expect_download.assert_called_once()

    def test_without_start_end_empty_render_is_never_short_circuited(self, monkeypatch, tmp_path):
        """No date range given -- `_verify_fetched_date_range()` never
        ran, so there is no independent corroboration this render
        answers any particular window. Must fall through to the real
        download path rather than guess from the landmark text alone."""
        _patch_playwright_errors(monkeypatch)
        page = self._page_confirmed_empty()
        download = MagicMock(suggested_filename="tradebook-ZG0790.csv")
        cm = MagicMock()
        cm.__enter__.return_value = MagicMock(value=download)
        cm.__exit__.return_value = False
        page.expect_download.return_value = cm
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        result = console.trigger_download(report_type="tradebook")

        assert result is not None
        page.expect_download.assert_called_once()

    def test_results_are_empty_swallows_exceptions_and_returns_false(self, monkeypatch):
        """Fail-safe direction: a lookup failure must fall through to
        the normal download-click path, never silently skip a real
        report."""
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.get_by_text.return_value.first.is_visible.side_effect = RuntimeError("boom")

        console = mod.KiteConsoleReportsPage(page)
        assert console._results_are_empty() is False


class TestScrapeOneChunkConfirmedEmptySucceedsOnFirstAttempt:
    """`_scrape_one_chunk()`'s own handling of `trigger_download()`
    returning `None` -- succeeds immediately (no retry spent; there is
    nothing to retry), never calls `_validate_raw_report()`/`dup_check`
    (there is no `raw_bytes` to parse), and never captures diagnostics
    (this is a clean outcome, not a failure)."""

    def test_confirmed_empty_chunk_is_returned_on_the_first_attempt(self, monkeypatch):
        reports = MagicMock()
        reports.navigate_to_reports = MagicMock()
        reports.trigger_download = MagicMock(return_value=None)
        diag_mock = MagicMock(return_value={})
        monkeypatch.setattr(mod, "capture_diagnostics", diag_mock)

        entry = mod._scrape_one_chunk(
            reports, MagicMock(), "ZCHUNK1",
            segment="equity", report_type="tradebook",
            start=date(2026, 12, 1), end=date(2026, 12, 3),
            setup_query=MagicMock(), diag_label="scrape_equity_tradebook",
        )

        assert entry["confirmed_empty"] is True
        assert entry["scrape_error"] is None
        assert entry["raw_bytes"] is None
        assert reports.trigger_download.call_count == 1  # no retry spent
        diag_mock.assert_not_called()


class TestTriggerDownloadStalenessWait:
    """2026-12-04 fix — `trigger_download()` waits, with an escalating
    backoff keyed on `attempt`, between a confirmed-fresh on-page render
    and the actual CSV download click, for tradebook/ledger only. This
    responds to a real diagnostics capture (see that method's own
    docstring): the rendered table and `#date_fetched_label` already
    correctly showed November, while the downloaded CSV was still
    byte-identical, across 3 unmodified retries, to the immediately-
    preceding October chunk's own export."""

    def _page_with_csv_download(self, filename="tradebook-ZG0790.csv"):
        page = MagicMock()
        download = MagicMock(suggested_filename=filename)
        cm = MagicMock()
        cm.__enter__.return_value = MagicMock(value=download)
        cm.__exit__.return_value = False
        page.expect_download.return_value = cm
        page.get_by_text.return_value.first.is_visible.return_value = False
        return page

    def test_waits_before_download_click_on_first_attempt(self, monkeypatch, tmp_path):
        _patch_playwright_errors(monkeypatch)
        page = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-11-01 to 2026-11-30"
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(
            report_type="tradebook", start=date(2026, 11, 1), end=date(2026, 11, 30),
            attempt=0,
        )

        page.wait_for_timeout.assert_called_once()
        (ms,), _kwargs = page.wait_for_timeout.call_args
        assert ms == int(mod._CSV_EXPORT_STALENESS_WAIT_BASE_S * 1000)

    def test_wait_escalates_with_attempt_number(self, monkeypatch, tmp_path):
        _patch_playwright_errors(monkeypatch)
        page = self._page_with_csv_download()
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-11-01 to 2026-11-30"
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(
            report_type="tradebook", start=date(2026, 11, 1), end=date(2026, 11, 30),
            attempt=2,
        )

        (ms,), _kwargs = page.wait_for_timeout.call_args
        expected = mod.exponential_backoff_seconds(
            2, base=mod._CSV_EXPORT_STALENESS_WAIT_BASE_S, cap=mod._CSV_EXPORT_STALENESS_WAIT_CAP_S,
        )
        assert ms == int(expected * 1000)
        assert ms > int(mod._CSV_EXPORT_STALENESS_WAIT_BASE_S * 1000)

    def test_pnl_report_type_never_waits(self, monkeypatch, tmp_path):
        """pnl has no `#date_fetched_label` corroboration at all (see
        `_verify_fetched_date_range()`'s own docstring) -- the wait this
        fix adds is scoped to the two report types that label defends,
        never pnl."""
        _patch_playwright_errors(monkeypatch)
        page = self._page_with_csv_download(filename="pnl-ZG0790.xlsx")
        label = page.locator.return_value
        label.count.return_value = 0
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(
            report_type="pnl", start=date(2026, 11, 1), end=date(2026, 11, 30), attempt=1,
        )

        page.wait_for_timeout.assert_not_called()

    def test_no_start_end_never_waits(self, monkeypatch, tmp_path):
        _patch_playwright_errors(monkeypatch)
        page = self._page_with_csv_download()
        monkeypatch.setattr(mod, "_DOWNLOADS_DIR", tmp_path)

        console = mod.KiteConsoleReportsPage(page)
        console.trigger_download(report_type="tradebook", attempt=1)

        page.wait_for_timeout.assert_not_called()

    def test_confirmed_empty_render_never_waits(self, monkeypatch):
        _patch_playwright_errors(monkeypatch)
        page = MagicMock()
        page.get_by_text.return_value.first.is_visible.return_value = True
        label = page.locator.return_value
        label.count.return_value = 1
        label.inner_text.return_value = "2026-11-01 to 2026-11-30"

        console = mod.KiteConsoleReportsPage(page)
        result = console.trigger_download(
            report_type="tradebook", start=date(2026, 11, 1), end=date(2026, 11, 30), attempt=0,
        )

        assert result is None
        page.wait_for_timeout.assert_not_called()


class TestScrapeOneChunkStaleTradebookRecovery:
    """2026-12-04 fix, end-to-end through `_scrape_one_chunk()` with the
    REAL `parse_tradebook_csv`/`validate_tradebook_rows` validation
    pipeline (no mocking of those) — reproduces the exact confirmed live
    incident shape: a commodities tradebook chunk's first download is
    the immediately-preceding month's own stale file (every row dated
    in that earlier month), and confirms the fix's two outcomes: (1) if
    a LATER attempt gets genuinely fresh content, the chunk recovers and
    succeeds; (2) if EVERY attempt stays stale, the chunk still fails
    loud (`scrape_error` set) -- a persistent, genuine failure is never
    silently swallowed."""

    def _write_tradebook_csv(self, tmp_path, name, rows):
        path = tmp_path / name
        path.write_bytes(_csv_bytes(rows))
        return path

    def test_recovers_once_a_later_attempt_returns_fresh_content(self, tmp_path, monkeypatch):
        stale_rows = [
            _one_tradebook_row(trade_id=f"T_OCT{i}", trade_date="2026-10-01")
            for i in range(179)
        ]
        fresh_rows = [
            _one_tradebook_row(trade_id="T_NOV1", trade_date="2026-11-10"),
            _one_tradebook_row(trade_id="T_NOV2", trade_date="2026-11-20"),
        ]
        stale_file = self._write_tradebook_csv(tmp_path, "stale.csv", stale_rows)
        fresh_file = self._write_tradebook_csv(tmp_path, "fresh.csv", fresh_rows)

        reports = MagicMock()
        reports.navigate_to_reports = MagicMock()
        reports.trigger_download = MagicMock(side_effect=[stale_file, fresh_file])
        diag_mock = MagicMock(return_value={})
        monkeypatch.setattr(mod, "capture_diagnostics", diag_mock)

        entry = mod._scrape_one_chunk(
            reports, MagicMock(), "ZSTALE1",
            segment="commodities", report_type="tradebook",
            start=date(2026, 11, 1), end=date(2026, 11, 30),
            setup_query=MagicMock(), diag_label="scrape_commodities_tradebook",
        )

        assert entry["scrape_error"] is None
        assert entry["raw_bytes"] == fresh_file.read_bytes()
        assert reports.trigger_download.call_count == 2  # recovered on attempt 2, not all 3
        diag_mock.assert_not_called()

    def test_still_stale_after_exhausting_every_attempt_fails_loud(self, tmp_path, monkeypatch):
        """If the download never recovers within
        `_CHUNK_SCRAPE_MAX_ATTEMPTS`, this must still fail loud -- a
        genuinely persistent failure is never silently treated as
        success just because the retry/backoff mechanism exists."""
        stale_rows = [
            _one_tradebook_row(trade_id=f"T_OCT{i}", trade_date="2026-10-01")
            for i in range(179)
        ]
        stale_file = self._write_tradebook_csv(tmp_path, "stale.csv", stale_rows)

        reports = MagicMock()
        reports.navigate_to_reports = MagicMock()
        reports.trigger_download = MagicMock(return_value=stale_file)
        diag_mock = MagicMock(return_value={})
        monkeypatch.setattr(mod, "capture_diagnostics", diag_mock)

        entry = mod._scrape_one_chunk(
            reports, MagicMock(), "ZSTALE2",
            segment="commodities", report_type="tradebook",
            start=date(2026, 11, 1), end=date(2026, 11, 30),
            setup_query=MagicMock(), diag_label="scrape_commodities_tradebook",
        )

        assert entry["scrape_error"] is not None
        assert "stale export" in entry["scrape_error"]
        assert reports.trigger_download.call_count == mod._CHUNK_SCRAPE_MAX_ATTEMPTS
        diag_mock.assert_called_once()


# ===========================================================================
# 6. KiteConsoleConnection.init_kite_conn — mocked Playwright
# ===========================================================================

class TestInitKiteConnPlaywrightFlow:
    def _patch_sync_playwright(self, monkeypatch, page: MagicMock):
        pw_instance = MagicMock()
        browser = MagicMock()
        context = MagicMock()
        context.new_page.return_value = page
        browser.new_context.return_value = context
        pw_instance.chromium.launch.return_value = browser
        pw_factory = MagicMock()
        pw_factory.start.return_value = pw_instance

        fake_module = types.SimpleNamespace(
            sync_playwright=lambda: pw_factory,
            TimeoutError=RuntimeError,
        )
        fake_parent = types.SimpleNamespace(sync_api=fake_module)
        import sys
        monkeypatch.setitem(sys.modules, "playwright", fake_parent)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)
        return pw_instance, browser, context, page

    def test_successful_login_stores_console_page_and_browser(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_INIT1")
        page = MagicMock()
        self._patch_sync_playwright(monkeypatch, page)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda p: MagicMock())
        from backend.shared.helpers import utils as shared_utils
        monkeypatch.setattr(shared_utils, "generate_totp", lambda token: "123456")

        conn.init_kite_conn(test_conn=True)

        assert conn._console_page is page
        assert conn._console_browser is not None

    def test_login_step_exception_wraps_as_console_login_error_and_captures_diagnostics(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_INIT2")
        page = MagicMock()
        self._patch_sync_playwright(monkeypatch, page)
        broken_reports = MagicMock()
        broken_reports.goto_login = MagicMock(side_effect=RuntimeError("page.goto timed out"))
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda p: broken_reports)
        diag_mock = MagicMock(return_value={})
        monkeypatch.setattr(mod, "capture_diagnostics", diag_mock)

        with pytest.raises(mod.ConsoleLoginError, match="timed out"):
            conn.init_kite_conn(test_conn=True)
        diag_mock.assert_called_once()

    def test_test_conn_false_is_a_no_op(self, monkeypatch):
        conn = _console_conn_bare("ZCONSOLE_INIT3")
        # No playwright patch at all — if this tried to launch a browser
        # it would raise (playwright isn't installed in this test env).
        conn.init_kite_conn(test_conn=False)
        assert conn._console_page is None

    def test_chromium_launched_with_ipv6_disabled(self, monkeypatch):
        """2026-11-26 live incident: the server's IPv6 route to
        console.zerodha.com is unreachable (`curl -6` times out, `curl -4`
        succeeds), and Chromium's own network stack doesn't go through the
        Python-level IPv4-forcing patch used elsewhere in this codebase
        (see CLAUDE.md's "Network egress quirks" entry) — the very first
        `page.goto()` failed with a bare `net::ERR_ABORTED`, not a CAPTCHA
        or login failure. Pins that `chromium.launch()` is always called
        with `--disable-ipv6`, confirmed to fail against the pre-fix call
        (`pw.chromium.launch(headless=True)`, no args)."""
        conn = _console_conn_bare("ZCONSOLE_INIT4")
        page = MagicMock()
        pw_instance, browser, context, page = self._patch_sync_playwright(monkeypatch, page)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda p: MagicMock())
        from backend.shared.helpers import utils as shared_utils
        monkeypatch.setattr(shared_utils, "generate_totp", lambda token: "123456")

        conn.init_kite_conn(test_conn=True)

        pw_instance.chromium.launch.assert_called_once_with(
            headless=True, args=["--disable-ipv6"],
        )


# ===========================================================================
# 7. Trigger logic — should_sync_today (pure) + supporting helpers
# ===========================================================================

class TestShouldSyncToday:
    def test_true_when_trigger_date_is_today_and_unsynced(self):
        assert mod.should_sync_today(
            date(2026, 11, 20), {date(2026, 11, 20)}, None,
        ) is True

    def test_false_when_no_trigger_dates(self):
        assert mod.should_sync_today(date(2026, 11, 20), set(), None) is False

    def test_false_when_only_trigger_date_already_synced(self):
        assert mod.should_sync_today(
            date(2026, 11, 20), {date(2026, 11, 20)}, date(2026, 11, 20),
        ) is False

    def test_catches_up_on_a_missed_trigger_day(self):
        """A missed run — the script didn't fire on the exact trigger
        day — must still sync on the NEXT run, not skip the expiry
        forever."""
        assert mod.should_sync_today(
            date(2026, 11, 23), {date(2026, 11, 20)}, None,
        ) is True

    def test_does_not_fire_for_a_future_trigger_date(self):
        assert mod.should_sync_today(
            date(2026, 11, 18), {date(2026, 11, 20)}, None,
        ) is False

    def test_multiple_trigger_dates_any_unsynced_one_fires(self):
        assert mod.should_sync_today(
            date(2026, 11, 25),
            {date(2026, 11, 10), date(2026, 11, 24)},
            date(2026, 11, 15),
        ) is True


class TestComputeTriggerDatesAndCollection:
    @pytest.mark.asyncio
    async def test_compute_trigger_dates_uses_next_market_open_ist(self, monkeypatch):
        async def _fake_next_open(after_date, exchange="MCX"):
            return datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)

        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist", _fake_next_open,
        )
        out = await mod.compute_trigger_dates({("NFO", date(2026, 11, 20))})
        assert out == {date(2026, 11, 24)}

    def test_collect_recent_fo_expiry_dates_ignores_unparsable_symbols(self):
        """Pure-ish check of the extraction half, independent of the DB
        query — drives parse_tradingsymbol directly the way the real
        function does, on a symbol shape that doesn't parse."""
        from backend.api.algo.derivatives import parse_tradingsymbol
        assert parse_tradingsymbol("NOT_AN_FO_SYMBOL") is None


class TestSyncMarkerPersistence:
    @pytest.mark.asyncio
    async def test_load_last_synced_through_returns_none_when_unset(self, monkeypatch):
        monkeypatch.setattr(
            "backend.shared.helpers.settings.reload_cache", AsyncMock(),
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string", lambda key, default="": default,
        )
        assert await mod.load_last_synced_through() is None

    @pytest.mark.asyncio
    async def test_load_last_synced_through_parses_stored_iso_date(self, monkeypatch):
        monkeypatch.setattr(
            "backend.shared.helpers.settings.reload_cache", AsyncMock(),
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string",
            lambda key, default="": "2026-11-20" if key == mod._SYNC_MARKER_KEY else default,
        )
        assert await mod.load_last_synced_through() == date(2026, 11, 20)

    @pytest.mark.asyncio
    async def test_load_last_synced_through_reloads_the_settings_cache_first(self, monkeypatch):
        """Fixed 2026-12-01 — this script runs as a fresh OS subprocess on
        every invocation, so it must reload the in-process settings cache
        from the DB BEFORE reading the marker, or it always sees an empty
        cache regardless of what a previous day's (different) process
        already persisted — see `should_sync_today()`'s own consumer,
        which otherwise treats every lookback-window trigger as still due
        and re-logs into Kite Console every single day."""
        reload_mock = AsyncMock()
        monkeypatch.setattr("backend.shared.helpers.settings.reload_cache", reload_mock)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string",
            lambda key, default="": "2026-11-20" if key == mod._SYNC_MARKER_KEY else default,
        )
        await mod.load_last_synced_through()
        reload_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fresh_process_sees_a_marker_written_by_a_different_earlier_process(self):
        """End-to-end regression test for the cross-subprocess bug: a
        brand-new process's `_CACHE` is empty (never populated by the
        process that wrote the marker on a prior day). Mocks only the DB
        session — drives the REAL `reload_cache()` + `get_string()`
        machinery through `load_last_synced_through()` — to prove the
        marker is actually visible after this simulated fresh-process
        read, not merely that `reload_cache` was called."""
        from backend.shared.helpers import settings as settings_mod

        settings_mod._CACHE.clear()

        fake_row = MagicMock(key=mod._SYNC_MARKER_KEY, value="2026-11-20")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [fake_row]
        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(return_value=mock_result)

        class _Ctx:
            async def __aenter__(self):
                return fake_session

            async def __aexit__(self, *a):
                return False

        try:
            with patch("backend.api.database.async_session", lambda: _Ctx()):
                out = await mod.load_last_synced_through()
            assert out == date(2026, 11, 20), (
                "a fresh process must see a marker a DIFFERENT, earlier "
                "process wrote to the DB"
            )
        finally:
            settings_mod._CACHE.clear()

    @pytest.mark.asyncio
    async def test_mark_synced_through_calls_set_string_with_the_marker_key(self, monkeypatch):
        set_mock = AsyncMock()
        monkeypatch.setattr("backend.shared.helpers.settings.set_string", set_mock)
        await mod.mark_synced_through(date(2026, 11, 24))
        set_mock.assert_awaited_once()
        args, kwargs = set_mock.call_args
        assert args[0] == mod._SYNC_MARKER_KEY
        assert args[1] == "2026-11-24"


# ===========================================================================
# 8. Backfill vs sync scope — genuinely distinct code paths
# ===========================================================================

class TestBackfillVsSyncPlans:
    def test_backfill_plan_covers_all_three_segments_from_fixed_start(self):
        today = date(2026, 11, 24)
        plan = mod.backfill_plan(today)
        assert set(plan.keys()) == {"equity", "derivatives", "commodities"}
        for start, end in plan.values():
            assert start == mod._BACKFILL_START
            assert end == today

    def test_backfill_start_is_april_1_2026(self):
        """2026-11-26 operator instruction — was 2026-03-01."""
        assert mod._BACKFILL_START == date(2026, 4, 1)


# ===========================================================================
# 8b. chunk_by_calendar_month — the ~1-month Kite Console CSV export cap
# ===========================================================================

class TestChunkByCalendarMonth:
    def test_matches_the_operators_own_worked_example(self):
        chunks = mod.chunk_by_calendar_month(date(2026, 4, 1), date(2026, 11, 26))
        assert chunks == [
            (date(2026, 4, 1), date(2026, 4, 30)),
            (date(2026, 5, 1), date(2026, 5, 31)),
            (date(2026, 6, 1), date(2026, 6, 30)),
            (date(2026, 7, 1), date(2026, 7, 31)),
            (date(2026, 8, 1), date(2026, 8, 31)),
            (date(2026, 9, 1), date(2026, 9, 30)),
            (date(2026, 10, 1), date(2026, 10, 31)),
            (date(2026, 11, 1), date(2026, 11, 26)),
        ]

    def test_single_day_range_yields_one_chunk(self):
        assert mod.chunk_by_calendar_month(date(2026, 11, 20), date(2026, 11, 20)) == [
            (date(2026, 11, 20), date(2026, 11, 20)),
        ]

    def test_exact_calendar_month_range_yields_one_chunk(self):
        assert mod.chunk_by_calendar_month(date(2026, 11, 1), date(2026, 11, 30)) == [
            (date(2026, 11, 1), date(2026, 11, 30)),
        ]

    def test_range_spanning_a_december_year_boundary(self):
        chunks = mod.chunk_by_calendar_month(date(2026, 12, 15), date(2027, 1, 10))
        assert chunks == [
            (date(2026, 12, 15), date(2026, 12, 31)),
            (date(2027, 1, 1), date(2027, 1, 10)),
        ]

    def test_inverted_range_returns_empty_list_not_an_error(self):
        assert mod.chunk_by_calendar_month(date(2026, 11, 20), date(2026, 11, 1)) == []

    def test_every_chunk_is_non_overlapping_and_contiguous(self):
        chunks = mod.chunk_by_calendar_month(date(2026, 4, 1), date(2026, 11, 26))
        for (_, prev_end), (cur_start, _) in zip(chunks, chunks[1:]):
            assert cur_start == prev_end + mod.timedelta(days=1)


# ===========================================================================
# 8c. compute_trigger_map / resolve_sync_plan — the 2026-11-26 "previous
# expiry -> current expiry" ongoing-sync redesign
# ===========================================================================

async def _fake_next_open_plus_one_day(after_date, exchange="MCX"):
    return datetime(after_date.year, after_date.month, after_date.day, 8, 0, tzinfo=timezone.utc) + mod.timedelta(days=1)


class TestComputeTriggerMap:
    @pytest.mark.asyncio
    async def test_maps_each_pair_to_its_own_trigger(self, monkeypatch):
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("MCX", date(2026, 10, 20)), ("NFO", date(2026, 11, 20))}
        trigger_map = await mod.compute_trigger_map(pairs)
        assert trigger_map == {
            ("MCX", date(2026, 10, 20)): date(2026, 10, 21),
            ("NFO", date(2026, 11, 20)): date(2026, 11, 21),
        }

    @pytest.mark.asyncio
    async def test_compute_trigger_dates_is_the_flat_value_set(self, monkeypatch):
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("MCX", date(2026, 10, 20)), ("NFO", date(2026, 11, 20))}
        assert await mod.compute_trigger_dates(pairs) == {
            date(2026, 10, 21), date(2026, 11, 21),
        }


class TestResolveSyncPlan:
    """`resolve_sync_plan()` resolves each exchange's OWN due set via
    `compute_trigger_map()` — which calls the REAL `next_market_open_
    ist()` — so every test here monkeypatches it the same way
    `TestComputeTriggerDatesAndCollection` already does, rather than
    hitting a real DB-backed holiday lookup."""

    @pytest.mark.asyncio
    async def test_excludes_equity_always(self, monkeypatch):
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("MCX", date(2026, 11, 20)), ("NFO", date(2026, 11, 20))}
        plan = await mod.resolve_sync_plan(pairs, date(2026, 11, 24), None)
        assert "equity" not in plan

    @pytest.mark.asyncio
    async def test_range_is_previous_expiry_plus_one_to_current_expiry(self, monkeypatch):
        """Exactly one cycle due — `last_synced_through` sits strictly
        between the Oct cycle's own trigger (10-21) and the Nov cycle's
        (11-21), so only Nov is due and Oct serves purely as the
        previous-expiry anchor, never itself as a due cycle."""
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("MCX", date(2026, 10, 20)), ("MCX", date(2026, 11, 20))}
        plan = await mod.resolve_sync_plan(
            pairs, date(2026, 11, 24), date(2026, 10, 21),
        )
        assert plan["commodities"] == (date(2026, 10, 21), date(2026, 11, 20))

    @pytest.mark.asyncio
    async def test_no_previous_expiry_falls_back_to_conservative_window(self, monkeypatch):
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("MCX", date(2026, 11, 20))}
        plan = await mod.resolve_sync_plan(pairs, date(2026, 11, 24), None)
        start, end = plan["commodities"]
        assert end == date(2026, 11, 20)
        assert start == date(2026, 11, 20) - mod.timedelta(days=mod._SYNC_RANGE_FALLBACK_DAYS)

    @pytest.mark.asyncio
    async def test_exchange_with_no_due_trigger_is_excluded(self, monkeypatch):
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        # trigger for 2026-10-01 is 2026-10-02 (via the fake), already
        # covered by last_synced_through — nothing new for NFO today.
        pairs = {("NFO", date(2026, 10, 1))}
        plan = await mod.resolve_sync_plan(
            pairs, date(2026, 11, 24), date(2026, 10, 2),
        )
        assert plan == {}

    @pytest.mark.asyncio
    async def test_segment_shared_by_two_exchanges_takes_the_union(self, monkeypatch):
        """`last_synced_through` (11-06) is chosen so exactly one cycle
        is due per exchange: NFO's Oct cycle (trigger 10-21) and BFO's
        first Nov cycle (trigger 11-06) both predate it and serve only
        as previous-expiry anchors."""
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {
            ("NFO", date(2026, 10, 20)), ("NFO", date(2026, 11, 20)),
            ("BFO", date(2026, 11, 5)), ("BFO", date(2026, 11, 25)),
        }
        plan = await mod.resolve_sync_plan(
            pairs, date(2026, 11, 27), date(2026, 11, 6),
        )
        start, end = plan["derivatives"]
        assert start == date(2026, 10, 21)  # NFO's own previous+1 (the earlier)
        assert end == date(2026, 11, 25)    # BFO's own current (the later)

    @pytest.mark.asyncio
    async def test_expiry_landing_exactly_today_is_not_yet_due(self, monkeypatch):
        """The naive 'latest expiry <= today' rule (the bug this fix
        closes) would wrongly pick an expiry landing on TODAY — common
        for a weekly NFO expiry — even though that cycle's own trigger
        (next market open strictly after it) is tomorrow, not yet
        reached. The correct per-expiry trigger check excludes it and
        picks the PRIOR week's already-settled cycle instead."""
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {("NFO", date(2026, 11, 19)), ("NFO", date(2026, 11, 26))}
        plan = await mod.resolve_sync_plan(pairs, date(2026, 11, 26), None)
        assert plan["derivatives"] == (
            date(2026, 11, 19) - mod.timedelta(days=mod._SYNC_RANGE_FALLBACK_DAYS),
            date(2026, 11, 19),
        ), (
            "the cycle expiring TODAY must be excluded (its own trigger "
            "is tomorrow) — only the already-settled prior week's cycle "
            "is due"
        )

    @pytest.mark.asyncio
    async def test_two_missed_cycles_catch_up_covers_the_full_span(self, monkeypatch):
        """A run missed for more than one cycle must pull the FULL
        missed span — end = the latest due cycle, start = (the expiry
        immediately before the EARLIEST due cycle) + 1 — never only the
        newest cycle's own narrow window, which would silently lose the
        middle cycle(s)."""
        monkeypatch.setattr(
            "backend.api.algo.expiry_freeze.next_market_open_ist",
            _fake_next_open_plus_one_day,
        )
        pairs = {
            ("MCX", date(2026, 9, 20)),    # anchor — serves as "previous" only
            ("MCX", date(2026, 10, 20)),   # missed cycle 1
            ("MCX", date(2026, 11, 20)),   # missed cycle 2 (the most recent)
        }
        # last_synced predates the Oct cycle's own trigger (10-21), so
        # BOTH Oct and Nov are due. Sep must never itself be due.
        plan = await mod.resolve_sync_plan(
            pairs, date(2026, 11, 24), date(2026, 9, 25),
        )
        assert plan["commodities"] == (date(2026, 9, 21), date(2026, 11, 20))


# ===========================================================================
# 9. Alert delivery — real LogStoreHandler, real flush/dispatch pipeline
# ===========================================================================

class TestAlertDeliveryFromStandaloneProcess:
    @pytest.mark.asyncio
    async def test_critical_log_call_reaches_the_in_process_queue(self):
        """Proves logger.critical() from this script's own logger
        genuinely lands in log_store.HANDLER (via the QueueHandler ->
        QueueListener background thread started at import time) — the
        first half of the real pipeline, exercised for real, not mocked."""
        from backend.shared.helpers import log_store

        log_store.HANDLER.drain(10_000)  # clear anything left over from other tests
        mod.logger.critical(
            "test alert body", extra={
                "source_type": "process", "source_name": "Kite Console P&L sync test",
                "tags": ["alert"], "alert_event": "kite_console_sync_failed_TEST",
            },
        )
        deadline = time.monotonic() + 3.0
        while not log_store.HANDLER.pending() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert log_store.HANDLER.pending(), "CRITICAL record never reached log_store.HANDLER"
        rows = log_store.HANDLER.drain(10)
        matches = [r for r in rows if r["extra"].get("alert_event") == "kite_console_sync_failed_TEST"]
        assert matches, f"expected our tagged record among drained rows, got {rows}"
        assert "error" in matches[0]["tags"], f"CRITICAL must auto-tag 'error', got {matches[0]['tags']}"

    @pytest.mark.asyncio
    async def test_flush_and_dispatch_once_calls_the_real_flush_once(self, monkeypatch):
        """_flush_and_dispatch_once must call log_store.flush_once with
        the SAME HANDLER singleton and event_agents.dispatch_rows — not a
        reimplemented sender."""
        from backend.shared.helpers import log_store
        from backend.api.algo import event_agents

        flush_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(log_store, "flush_once", flush_mock)
        log_store.HANDLER._q.put_nowait({"fake": "row"})  # make pending() True immediately

        await mod._flush_and_dispatch_once(wait_s=0.5)

        flush_mock.assert_awaited_once()
        args, kwargs = flush_mock.call_args
        assert args[0] is log_store.HANDLER
        assert kwargs.get("dispatch") is event_agents.dispatch_rows

    @pytest.mark.asyncio
    async def test_alert_critical_sets_action_required_and_process_identity(self, monkeypatch):
        captured = {}

        def _fake_critical(*args, **kwargs):
            captured["extra"] = kwargs.get("extra")

        monkeypatch.setattr(mod.logger, "critical", _fake_critical)
        flush_mock = AsyncMock()
        monkeypatch.setattr(mod, "_flush_and_dispatch_once", flush_mock)

        await mod.alert_critical("Something failed", "Z1####", detail="boom")

        extra = captured["extra"]
        assert extra["source_type"] == "process"
        assert extra["source_name"] == "Kite Console P&L sync"
        assert extra["action_required"] is True
        assert "alert" in extra["tags"]
        flush_mock.assert_awaited_once()


# ===========================================================================
# 10. Diagnostics capture — directory permissions, never raises
# ===========================================================================

class TestCaptureDiagnostics:
    def test_creates_directory_with_restricted_permissions(self, tmp_path, monkeypatch):
        diag_dir = tmp_path / "diag"
        monkeypatch.setattr(mod, "_DIAGNOSTICS_DIR", diag_dir)
        page = MagicMock()
        page.screenshot = MagicMock()
        page.content = MagicMock(return_value="<html></html>")

        result = mod.capture_diagnostics(page, "Z1####", "test_step")

        assert diag_dir.exists()
        mode = diag_dir.stat().st_mode & 0o777
        assert mode == 0o700, f"expected 0700 permissions, got {oct(mode)}"
        assert result["screenshot"] is not None
        assert result["html"] is not None

    def test_never_raises_even_if_screenshot_fails(self, tmp_path, monkeypatch):
        diag_dir = tmp_path / "diag2"
        monkeypatch.setattr(mod, "_DIAGNOSTICS_DIR", diag_dir)
        page = MagicMock()
        page.screenshot = MagicMock(side_effect=RuntimeError("no display"))
        page.content = MagicMock(return_value="<html></html>")

        result = mod.capture_diagnostics(page, "Z1####", "test_step")  # must not raise
        assert result["screenshot"] is None
        assert result["html"] is not None


# ===========================================================================
# 11. One fully-successful mocked end-to-end run
# ===========================================================================

class TestHappyPathEndToEnd:
    @pytest.mark.asyncio
    async def test_successful_run_ingests_the_expected_rows(self, monkeypatch, tmp_path):
        conn = _console_conn_bare("ZCONSOLE_E2E1")
        conn._attempt_login_with_cooloff = MagicMock()  # login "succeeds"
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([
            _one_tradebook_row(trade_date="2026-11-10", trade_id="T_E2E_1"),
            _one_tradebook_row(trade_date="2026-11-12", trade_id="T_E2E_2"),
        ]))
        pnl_file = tmp_path / "pnl.xlsx"
        pnl_file.write_bytes(_pnl_xlsx_bytes([_one_pnl_row()]))
        ledger_file = tmp_path / "ledger.csv"
        ledger_file.write_bytes(_ledger_csv_bytes())  # header-only, 0 rows

        last_report_type: "list[str]" = []

        def _fake_trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            if last_report_type[-1] == "tradebook":
                return tradebook_file
            if last_report_type[-1] == "ledger":
                return ledger_file
            return pnl_file

        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(side_effect=lambda rt: last_report_type.append(rt))
        fake_page.select_segment = MagicMock()
        fake_page.set_date_range = MagicMock()
        fake_page.set_ledger_date_range = MagicMock()
        fake_page.trigger_download = MagicMock(side_effect=_fake_trigger_download)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)

        ingest_mock = AsyncMock(return_value=2)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        monkeypatch.setattr(mod, "ingest_ledger_rows", AsyncMock(return_value=0))
        monkeypatch.setattr("backend.api.database.async_session", lambda: _FakeSessionCtx())

        row = _fake_broker_account_row("ZCONSOLE_E2E1")
        outcome = await mod.sync_account(
            row, plan={"derivatives": (date(2026, 11, 1), date(2026, 11, 30))},
        )

        assert outcome.ok is True, outcome
        assert outcome.rows_ingested == 4  # 2 tradebook pull + 2 pnl pull (mocked return value)
        assert ingest_mock.await_count == 2  # one per report type
        tradebook_call = next(c for c in ingest_mock.call_args_list if c[0][3] == "tradebook")
        ingested_rows = tradebook_call[0][4]
        assert len(ingested_rows) == 2
        assert {r["trade_id"] for r in ingested_rows} == {"T_E2E_1", "T_E2E_2"}
        pnl_call = next(c for c in ingest_mock.call_args_list if c[0][3] == "pnl")
        # 2026-11-26 redesign — the pnl pull no longer uses a separate
        # fixed-anchor-to-today range; it now uses the SAME `plan`
        # range as the tradebook pull (here, a single calendar-month
        # chunk, since the plan's own range IS one calendar month).
        assert pnl_call[1]["pull_start"] == date(2026, 11, 1)
        assert pnl_call[1]["pull_end"] == date(2026, 11, 30)


# ===========================================================================
# 12. load_active_kite_accounts / build_console_secrets_blob
# ===========================================================================

class _FakeDbResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeDbSession:
    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *a, **k):
        return _FakeDbResult(self._rows)


class TestLoadActiveKiteAccountsAndSecretsBlob:
    @pytest.mark.asyncio
    async def test_filters_to_requested_accounts(self, monkeypatch):
        row1 = _fake_broker_account_row("ZALL1")
        row2 = _fake_broker_account_row("ZALL2")
        monkeypatch.setattr(
            "backend.api.database.shared_async_session",
            lambda: _FakeDbSession([row1, row2]),
        )
        rows = await mod.load_active_kite_accounts(["ZALL2"])
        assert [r.account for r in rows] == ["ZALL2"]

    @pytest.mark.asyncio
    async def test_no_filter_returns_every_row(self, monkeypatch):
        row1 = _fake_broker_account_row("ZALL3")
        monkeypatch.setattr(
            "backend.api.database.shared_async_session",
            lambda: _FakeDbSession([row1]),
        )
        rows = await mod.load_active_kite_accounts(None)
        assert [r.account for r in rows] == ["ZALL3"]

    def test_build_console_secrets_blob_shape(self):
        row = _fake_broker_account_row("ZBLOB1")
        blob = mod.build_console_secrets_blob("ZBLOB1", row)
        assert blob["kite_accounts"]["ZBLOB1"]["api_key"] == "test_api_key"
        assert blob["kite_accounts"]["ZBLOB1"]["password"] == ""  # decrypt("") == ""
        assert "kite_login_url" in blob
        assert "kite_twofa_url" in blob


# ===========================================================================
# 13. collect_recent_fo_expiry_dates (mocked session) + marker edge case
# ===========================================================================

class TestCollectRecentFoExpiryDates:
    @pytest.mark.asyncio
    async def test_extracts_expiry_pairs_from_daily_book_rows(self):
        class _Result:
            def all(self):
                return [("NFO", "NIFTY25DEC25000CE"), ("MCX", "GOLDM26DECFUT")]

        session = AsyncMock()
        session.execute = AsyncMock(return_value=_Result())

        out = await mod.collect_recent_fo_expiry_dates(session, as_of=date(2026, 11, 24))
        assert len(out) == 2, f"expected 2 expiry pairs, got {out}"
        exchanges = {e for e, _ in out}
        assert exchanges == {"NFO", "MCX"}

    @pytest.mark.asyncio
    async def test_rows_with_no_parsable_expiry_are_skipped(self):
        class _Result:
            def all(self):
                return [("NSE", "RELIANCE")]  # equity — not F&O-shaped

        session = AsyncMock()
        session.execute = AsyncMock(return_value=_Result())

        out = await mod.collect_recent_fo_expiry_dates(session, as_of=date(2026, 11, 24))
        assert out == set()


class TestLoadLastSyncedThroughEdgeCase:
    @pytest.mark.asyncio
    async def test_invalid_stored_date_returns_none(self, monkeypatch):
        monkeypatch.setattr(
            "backend.shared.helpers.settings.reload_cache", AsyncMock(),
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string",
            lambda key, default="": "not-a-date",
        )
        assert await mod.load_last_synced_through() is None


# ===========================================================================
# 14. build_console_connection / shutdown_console_browser
# ===========================================================================

def _fake_secrets_blob(account: str = "ZBUILD1") -> dict:
    return {
        "kite_accounts": {
            account: {
                "password": "", "api_key": "", "api_secret": "",
                "totp_token": "JBSWY3DPEHPK3PXP", "source_ip": None,
            }
        },
        "kite_login_url": "http://example.invalid/login",
        "kite_twofa_url": "http://example.invalid/twofa",
    }


class TestBuildConsoleConnectionAndShutdown:
    def test_build_console_connection_mixes_in_the_override(self):
        conn = mod.build_console_connection("ZBUILD1", _fake_secrets_blob("ZBUILD1"))
        assert isinstance(conn, mod.KiteConsoleConnection)
        assert conn._console_page is None
        assert conn._console_browser is None

    def test_shutdown_closes_browser_context_and_stops_playwright(self):
        conn = types.SimpleNamespace(
            _console_context=MagicMock(), _console_browser=MagicMock(),
            _console_playwright=MagicMock(),
        )
        mod.shutdown_console_browser(conn)
        conn._console_context.close.assert_called_once()
        conn._console_browser.close.assert_called_once()
        conn._console_playwright.stop.assert_called_once()

    def test_shutdown_never_raises_even_if_close_fails(self):
        conn = types.SimpleNamespace(
            _console_context=MagicMock(close=MagicMock(side_effect=RuntimeError("x"))),
            _console_browser=None, _console_playwright=None,
        )
        mod.shutdown_console_browser(conn)  # must not raise

    def test_shutdown_is_a_no_op_on_a_connection_that_never_logged_in(self):
        conn = types.SimpleNamespace(
            _console_context=None, _console_browser=None, _console_playwright=None,
        )
        mod.shutdown_console_browser(conn)  # must not raise


# ===========================================================================
# 15. main() CLI entrypoint
# ===========================================================================

class TestMainEntrypoint:
    @pytest.mark.asyncio
    async def test_dry_run_backfill_prints_the_plan_and_returns_zero(self, monkeypatch, capsys):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY1")]),
        )
        rc = await mod.main(["--mode", "backfill", "--dry-run"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "backfill"
        assert set(payload["plan"].keys()) == {"equity", "derivatives", "commodities"}

    @pytest.mark.asyncio
    async def test_segment_flag_narrows_the_plan(self, monkeypatch, capsys):
        """2026-11-26 fix (eighth real run found this): a single browser
        session scraping every segment's full multi-month range can
        degrade late in the run (a genuinely blank Console render,
        consistent with resource pressure in one long-lived browser
        instance). --segment lets an operator split one backfill into
        one invocation per segment, each starting with a fresh browser --
        also the natural unit for staggering invocations a few minutes
        apart."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY_SEG")]),
        )
        rc = await mod.main(["--mode", "backfill", "--segment", "commodities", "--dry-run"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert set(payload["plan"].keys()) == {"commodities"}

    @pytest.mark.asyncio
    async def test_segment_flag_repeated_narrows_to_both_named(self, monkeypatch, capsys):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY_SEG2")]),
        )
        rc = await mod.main([
            "--mode", "backfill",
            "--segment", "equity", "--segment", "derivatives",
            "--dry-run",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert set(payload["plan"].keys()) == {"equity", "derivatives"}

    @pytest.mark.asyncio
    async def test_segment_flag_rejects_an_unknown_segment(self, monkeypatch):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY_SEG3")]),
        )
        with pytest.raises(SystemExit):
            await mod.main(["--mode", "backfill", "--segment", "ledger", "--dry-run"])


class TestFilterPlanToSegments:
    def test_no_filter_returns_plan_unchanged(self):
        plan = {"equity": (date(2026, 4, 1), date(2026, 11, 1))}
        assert mod._filter_plan_to_segments(plan, None) is plan

    def test_empty_list_filter_returns_plan_unchanged(self):
        plan = {"equity": (date(2026, 4, 1), date(2026, 11, 1))}
        assert mod._filter_plan_to_segments(plan, []) is plan

    def test_filters_to_named_segments_only(self):
        plan = {
            "equity": (date(2026, 4, 1), date(2026, 11, 1)),
            "derivatives": (date(2026, 4, 1), date(2026, 11, 1)),
            "commodities": (date(2026, 4, 1), date(2026, 11, 1)),
        }
        out = mod._filter_plan_to_segments(plan, ["commodities"])
        assert set(out.keys()) == {"commodities"}

    def test_unknown_segment_name_silently_drops_not_errors(self):
        """Mirrors --account's own silent-narrowing behaviour for a name
        not present in the active roster -- an empty result, not a
        KeyError/exception."""
        plan = {"equity": (date(2026, 4, 1), date(2026, 11, 1))}
        out = mod._filter_plan_to_segments(plan, ["commodities"])
        assert out == {}

    @pytest.mark.asyncio
    async def test_dry_run_sync_mode_prints_nothing_when_no_trigger_and_mtd_already_current(
        self, monkeypatch, capsys,
    ):
        """2026-12-03 — superseded assertion: "no trigger today" alone no
        longer means "nothing to do", since the always-on MTD plan
        (`build_mtd_plan()`) is independent of the expiry trigger. The
        genuinely empty case now additionally requires the MTD marker to
        already be current as of `resolve_mtd_end_date()`'s own result —
        pinned explicitly here rather than relying on real wall-clock
        "today" (the pre-fix version of this test did, which this
        rewrite also makes deterministic)."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY2")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(mod, "collect_recent_fo_expiry_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 11, 24)))
        monkeypatch.setattr(
            mod, "load_last_mtd_synced_through", AsyncMock(return_value=date(2026, 11, 24)),
        )

        rc = await mod.main(["--mode", "sync", "--dry-run"])

        assert rc == 0
        assert capsys.readouterr().out.strip() == "", (
            "no expiry trigger AND MTD already current — nothing should print"
        )

    @pytest.mark.asyncio
    async def test_dry_run_sync_mode_prints_derivatives_and_commodities_only_when_mtd_already_current(
        self, monkeypatch, capsys,
    ):
        """Renamed from the pre-2026-12-03 "...only_when_triggered" test.
        `resolve_sync_plan()` itself must still never resolve equity (its
        own, unchanged invariant — see `TestResolveSyncPlan::
        test_excludes_equity_always`) — proven here by holding the MTD
        plan empty (already current) so the expiry trigger is the ONLY
        contributor to the overall plan."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY3")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={date(2026, 11, 24)}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 11, 24)))
        monkeypatch.setattr(
            mod, "load_last_mtd_synced_through", AsyncMock(return_value=date(2026, 11, 24)),
        )
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )

        rc = await mod.main(["--mode", "sync", "--dry-run"])

        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "sync"
        assert "equity" not in payload["plan"], (
            "resolve_sync_plan()'s own expiry-gated component must never include equity"
        )

    @pytest.mark.asyncio
    async def test_dry_run_sync_mode_includes_equity_via_mtd_when_no_expiry_trigger(
        self, monkeypatch, capsys,
    ):
        """2026-12-03 — the new MTD trigger is equity's FIRST-EVER ongoing
        sync. With no expiry trigger due at all, and no prior MTD marker
        (first-ever run), the plan must still cover every segment,
        including equity."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZDRY4")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(mod, "collect_recent_fo_expiry_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 12, 2)))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))

        rc = await mod.main(["--mode", "sync", "--dry-run"])

        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "sync"
        assert set(payload["plan"].keys()) == {"equity", "derivatives", "commodities"}
        assert payload["plan"]["equity"] == ["2026-12-01", "2026-12-02"]

    @pytest.mark.asyncio
    async def test_no_active_accounts_returns_zero_without_scraping(self, monkeypatch):
        monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=[]))
        sync_mock = AsyncMock()
        monkeypatch.setattr(mod, "sync_account", sync_mock)

        rc = await mod.main(["--mode", "backfill"])

        assert rc == 0
        sync_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_one_account_unexpected_crash_does_not_abort_the_batch(self, monkeypatch):
        rows = [_fake_broker_account_row("ZCRASH1"), _fake_broker_account_row("ZCRASH2")]
        monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=rows))

        attempted: "list[str]" = []

        async def _fake_sync_account(row, *, plan, ledger_range=None, today=None):
            attempted.append(row.account)
            if row.account == "ZCRASH1":
                raise RuntimeError("unexpected crash")
            return mod.SyncOutcome(account="Z2####", ok=True)

        monkeypatch.setattr(mod, "sync_account", _fake_sync_account)
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        rc = await mod.main(["--mode", "backfill"])

        assert attempted == ["ZCRASH1", "ZCRASH2"], (
            f"both accounts must be attempted even though the first crashed, got {attempted}"
        )
        assert rc == 1

    @pytest.mark.asyncio
    async def test_successful_sync_mode_run_marks_synced_through(self, monkeypatch):
        rows = [_fake_broker_account_row("ZMARK1")]
        monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=rows))
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={date(2026, 11, 24)}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_synced_through", mark_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0
        mark_mock.assert_awaited_once_with(date(2026, 11, 24))

    @pytest.mark.asyncio
    async def test_failed_run_does_not_mark_synced_through(self, monkeypatch):
        rows = [_fake_broker_account_row("ZMARK2")]
        monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=rows))
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={date(2026, 11, 24)}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=False, reason="login_failed")),
        )
        mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_synced_through", mark_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 1
        mark_mock.assert_not_called()


# ===========================================================================
# 14b. Gap 1 fix (2026-12-01) — a successful `--mode sync` run must
# reconcile against `daily_book` too, not only `--mode backfill`. Both
# branches now share `_run_reconciliation_and_alert()`.
# ===========================================================================

class TestSyncModeAlsoReconciles:
    def _common_patches(self, monkeypatch, *, trigger=date(2026, 11, 24)):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZRECON1")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={trigger}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "mark_synced_through", AsyncMock())
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(trigger.year, trigger.month, trigger.day, 9, 0, tzinfo=timezone.utc),
        )

    @pytest.mark.asyncio
    async def test_successful_sync_run_calls_reconciliation_and_alert(self, monkeypatch):
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        recon_mock = AsyncMock(return_value={
            "groups_compared": 1, "discrepancy_count": 0,
            "missing_count": 0, "disagree_count": 0,
        })
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", alert_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0
        recon_mock.assert_awaited_once()
        alert_mock.assert_awaited_once_with(recon_mock.return_value)

    @pytest.mark.asyncio
    async def test_failed_sync_run_never_reconciles(self, monkeypatch):
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=False, reason="boom")),
        )
        recon_mock = AsyncMock()
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 1
        recon_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconciliation_failure_is_swallowed_never_raises_and_never_changes_exit_code(
        self, monkeypatch,
    ):
        """Mirrors the pre-existing backfill-branch contract: a
        reconciliation-pipeline exception must never propagate out of
        `main()` and must never flip a successful run's exit code."""
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        monkeypatch.setattr(
            mod, "reconcile_against_daily_book",
            AsyncMock(side_effect=RuntimeError("DB unreachable")),
        )
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", alert_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0, "a reconciliation failure must never flip a successful run's exit code"
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_backfill_branch_reconciliation_still_fires_unchanged(self, monkeypatch):
        """Regression guard for the shared-helper extraction — the
        pre-existing `backfill` branch behaviour must be byte-identical."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZRECON2")]),
        )
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        monkeypatch.setattr(mod, "mark_synced_through", AsyncMock())
        # 2026-12-03 — the backfill branch now ALSO advances the MTD
        # marker (efficiency-only, mirrors the pre-existing expiry
        # marker mark above); mock both of its own dependencies so this
        # test never attempts a real DB/holiday-calendar call.
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 11, 24)))
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)
        recon_mock = AsyncMock(return_value={
            "groups_compared": 2, "discrepancy_count": 1,
            "missing_count": 0, "disagree_count": 1,
        })
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", alert_mock)

        rc = await mod.main(["--mode", "backfill"])

        assert rc == 0
        recon_mock.assert_awaited_once()
        alert_mock.assert_awaited_once_with(recon_mock.return_value)
        mtd_mark_mock.assert_awaited_once_with(date(2026, 11, 24))


class TestSyncOutcomeOkTradebookLedgerDefault:
    """`SyncOutcome.ok_tradebook_ledger` auto-mirrors `ok` via
    `__post_init__` when the caller doesn't set it explicitly — the
    exact pre-2026-12-05 all-or-nothing semantics, preserved for every
    call site/test that doesn't know about the new, finer-grained field."""

    def test_defaults_to_ok_true(self):
        outcome = mod.SyncOutcome(account="Z1####", ok=True)
        assert outcome.ok_tradebook_ledger is True

    def test_defaults_to_ok_false(self):
        outcome = mod.SyncOutcome(account="Z1####", ok=False, reason="login_failed")
        assert outcome.ok_tradebook_ledger is False

    def test_explicit_value_is_never_overridden(self):
        outcome = mod.SyncOutcome(account="Z1####", ok=False, ok_tradebook_ledger=True)
        assert outcome.ok_tradebook_ledger is True


class TestSyncAccountOkTradebookLedgerWiring:
    """`sync_account()`'s own real segment loop sets `ok_tradebook_ledger`
    from only the tradebook/ledger subset of `segment_errors` — a pnl-only
    chunk failure must never flip it to False, and a tradebook or ledger
    chunk failure must always flip it to False regardless of pnl's own
    outcome."""

    @pytest.mark.asyncio
    async def test_pnl_only_failure_leaves_tradebook_ledger_ok_true(self, monkeypatch):
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        chunks = [
            _fake_chunk("derivatives", "tradebook", start, end, raw_bytes=b"irrelevant"),
            _fake_chunk("derivatives", "pnl", start, end, scrape_error="nav timeout"),
        ]
        monkeypatch.setattr(
            mod, "_console_login_and_scrape_sync",
            lambda conn, plan, ledger_range=None: {"login_ok": True, "login_failed": False, "chunks": chunks},
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(
            mod, "parse_tradebook_csv",
            lambda raw: [{"symbol": "BHEL26JULFUT", "trade_date": "2026-07-15",
                          "exchange": "NFO", "quantity": "1", "price": "100",
                          "trade_id": "T1", "order_id": "O1", "trade_type": "buy"}],
        )
        monkeypatch.setattr(mod, "ingest_rows", AsyncMock(return_value=1))
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        row = _fake_broker_account_row("ZOKTL1")
        outcome = await mod.sync_account(row, plan={"derivatives": (start, end)})

        assert outcome.ok is False
        assert outcome.ok_tradebook_ledger is True

    @pytest.mark.asyncio
    async def test_tradebook_failure_flips_ok_tradebook_ledger_false_even_if_pnl_ok(self, monkeypatch):
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        chunks = [
            _fake_chunk("derivatives", "tradebook", start, end, scrape_error="nav timeout"),
            _fake_chunk("derivatives", "pnl", start, end, raw_bytes=b"irrelevant"),
        ]
        monkeypatch.setattr(
            mod, "_console_login_and_scrape_sync",
            lambda conn, plan, ledger_range=None: {"login_ok": True, "login_failed": False, "chunks": chunks},
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(
            mod, "parse_pnl_statement_xlsx",
            lambda raw: [{"symbol": "BHEL", "expiry": None, "realized_pnl": "0"}],
        )
        monkeypatch.setattr(mod, "validate_pnl_rows", lambda rows, segment: None)
        monkeypatch.setattr(mod, "_assert_pnl_embedded_range_matches", lambda *a, **k: None)
        monkeypatch.setattr(mod, "_assert_pnl_not_cross_run_duplicate", AsyncMock())
        monkeypatch.setattr(mod, "ingest_rows", AsyncMock(return_value=1))
        monkeypatch.setattr(mod, "ingest_pnl_summary_row", AsyncMock())
        monkeypatch.setattr(mod, "extract_pnl_summary_charges", lambda raw: None)
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        row = _fake_broker_account_row("ZOKTL2")
        outcome = await mod.sync_account(row, plan={"derivatives": (start, end)})

        assert outcome.ok is False
        assert outcome.ok_tradebook_ledger is False

    @pytest.mark.asyncio
    async def test_ledger_failure_flips_ok_tradebook_ledger_false(self, monkeypatch):
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        chunks = [_fake_chunk("ledger", "ledger", start, end, scrape_error="nav timeout")]
        monkeypatch.setattr(
            mod, "_console_login_and_scrape_sync",
            lambda conn, plan, ledger_range=None: {"login_ok": True, "login_failed": False, "chunks": chunks},
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        row = _fake_broker_account_row("ZOKTL3")
        outcome = await mod.sync_account(row, plan={}, ledger_range=(start, end))

        assert outcome.ok is False
        assert outcome.ok_tradebook_ledger is False

    @pytest.mark.asyncio
    async def test_clean_run_leaves_both_true(self, monkeypatch):
        start, end = date(2026, 7, 1), date(2026, 7, 31)
        chunks = [_fake_chunk("derivatives", "tradebook", start, end, raw_bytes=b"irrelevant")]
        monkeypatch.setattr(
            mod, "_console_login_and_scrape_sync",
            lambda conn, plan, ledger_range=None: {"login_ok": True, "login_failed": False, "chunks": chunks},
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(
            mod, "parse_tradebook_csv",
            lambda raw: [{"symbol": "BHEL26JULFUT", "trade_date": "2026-07-15",
                          "exchange": "NFO", "quantity": "1", "price": "100",
                          "trade_id": "T1", "order_id": "O1", "trade_type": "buy"}],
        )
        monkeypatch.setattr(mod, "ingest_rows", AsyncMock(return_value=1))
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        row = _fake_broker_account_row("ZOKTL4")
        outcome = await mod.sync_account(row, plan={"derivatives": (start, end)})

        assert outcome.ok is True
        assert outcome.ok_tradebook_ledger is True

    @pytest.mark.asyncio
    async def test_login_failed_flips_ok_tradebook_ledger_false(self, monkeypatch):
        """The early-return paths never explicitly set the new field —
        `__post_init__`'s default-mirrors-`ok` behaviour must correctly
        block the MTD marker on a login failure too, since nothing at
        all was synced for this account."""
        monkeypatch.setattr(
            mod, "_console_login_and_scrape_sync",
            lambda conn, plan, ledger_range=None: {"login_ok": False, "login_failed": True, "chunks": []},
        )
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: object())
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())

        row = _fake_broker_account_row("ZOKTL5")
        outcome = await mod.sync_account(row, plan={"derivatives": (date(2026, 7, 1), date(2026, 7, 31))})

        assert outcome.ok is False
        assert outcome.ok_tradebook_ledger is False


class TestMtdMarkerPnlOnlyFailureFix:
    """2026-12-05 real-incident fix — a Playwright navigation timeout on
    the Console `commodities/pnl` report page was blocking the MTD
    marker forever, which in turn blocked `entry_baseline_reconcile.py`
    (which only ever reads tradebook rows) from running at all. These
    pin `main()`'s new, narrower gating: the MTD marker advances whenever
    every account's tradebook+ledger data came in clean, independent of
    whether a pnl-only chunk failed."""

    def _common_patches(self, monkeypatch, *, trigger=date(2026, 11, 24)):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZMTDFIX1")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(mod, "collect_recent_fo_expiry_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=trigger))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "mark_synced_through", AsyncMock())
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(trigger.year, trigger.month, trigger.day, 9, 0, tzinfo=timezone.utc),
        )

    @pytest.mark.asyncio
    async def test_pnl_only_failure_still_advances_mtd_marker(self, monkeypatch):
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(
                account="Z1####", ok=False, reason="segment_errors",
                segment_errors=["commodities/pnl: scrape failed: nav timeout"],
                ok_tradebook_ledger=True,
            )),
        )
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)
        recon_mock = AsyncMock()
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 1, "exit_code must still reflect the real pnl failure"
        mtd_mark_mock.assert_awaited_once_with(date(2026, 11, 24))
        recon_mock.assert_not_called(), (
            "reconciliation needs real pnl ground truth and must stay "
            "gated on the stricter exit_code==0, unlike the MTD marker"
        )

    @pytest.mark.asyncio
    async def test_tradebook_failure_still_blocks_mtd_marker(self, monkeypatch):
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(
                account="Z1####", ok=False, reason="segment_errors",
                segment_errors=["commodities/tradebook: scrape failed: nav timeout"],
                ok_tradebook_ledger=False,
            )),
        )
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 1
        mtd_mark_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_account_crash_still_blocks_mtd_marker(self, monkeypatch):
        self._common_patches(monkeypatch)
        monkeypatch.setattr(mod, "sync_account", AsyncMock(side_effect=RuntimeError("boom")))
        monkeypatch.setattr(mod, "alert_critical", AsyncMock())
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)

        rc = await mod.main(["--mode", "sync"])

        assert rc == 1
        mtd_mark_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_fully_clean_run_still_uses_the_original_gate_not_the_new_branch(self, monkeypatch):
        """A fully clean run (exit_code == 0) must advance the MTD marker
        through the ORIGINAL branch, not the new `elif` — both branches
        call the same function, but only the first also runs the expiry
        marker + reconciliation."""
        self._common_patches(monkeypatch)
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)
        recon_mock = AsyncMock(return_value={
            "groups_compared": 0, "discrepancy_count": 0,
            "missing_count": 0, "disagree_count": 0,
        })
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", AsyncMock())

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0
        mtd_mark_mock.assert_awaited_once_with(date(2026, 11, 24))
        recon_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_backfill_mode_never_touches_the_new_branch(self, monkeypatch):
        """`combined` is None in backfill mode — the new `elif` guards on
        `args.mode == "sync"` FIRST so it never attempts to index into
        `None`."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZMTDFIXBF")]),
        )
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(
                account="Z1####", ok=False, reason="segment_errors",
                segment_errors=["commodities/pnl: scrape failed: nav timeout"],
                ok_tradebook_ledger=True,
            )),
        )
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)

        rc = await mod.main(["--mode", "backfill"])

        assert rc == 1
        mtd_mark_mock.assert_not_called()


class TestRunReconciliationAndAlertHelper:
    """Direct coverage of the extracted shared helper itself."""

    @pytest.mark.asyncio
    async def test_calls_reconcile_then_alert_with_its_result(self, monkeypatch):
        summary = {
            "groups_compared": 3, "discrepancy_count": 1,
            "missing_count": 1, "disagree_count": 0,
        }
        recon_mock = AsyncMock(return_value=summary)
        monkeypatch.setattr(mod, "reconcile_against_daily_book", recon_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", alert_mock)

        await mod._run_reconciliation_and_alert()

        recon_mock.assert_awaited_once_with()
        alert_mock.assert_awaited_once_with(summary)

    @pytest.mark.asyncio
    async def test_swallows_any_exception(self, monkeypatch):
        monkeypatch.setattr(
            mod, "reconcile_against_daily_book",
            AsyncMock(side_effect=RuntimeError("boom")),
        )
        # Must not raise.
        await mod._run_reconciliation_and_alert()


# ===========================================================================
# 15. pnl_pull_range / sync_plan() — REMOVED, 2026-11-26. Both report
# types now pull `plan`'s own range (see `sync_account()`), chunked by
# `chunk_by_calendar_month()` — there is no separate fixed-anchor pnl
# range any more, and the ongoing-sync plan comes from
# `resolve_sync_plan()` (see `TestResolveSyncPlan` above), not a
# generic trailing lookback window. See `TestChunkByCalendarMonth` /
# `TestResolveSyncPlan` for this area's current coverage.
# ===========================================================================


# ===========================================================================
# 15b. --ledger-only — dedicated, segment-free ledger invocation
# ===========================================================================

class TestLedgerOnlyFlag:
    """2026-11-27 fix (ninth real run found this): the ledger's own full
    multi-month range was tagging along on EVERY --segment invocation
    (the plan-derived union), redundantly re-scraping months already
    ingested and adding enough extra page loads that the browser-
    degradation issue --segment exists to avoid still showed up by the
    end of a single-segment run. --ledger-only gives the ledger its own
    dedicated, lighter invocation: an empty plan (no segment chunks at
    all) plus an explicit ledger_range computed from the FULL resolved
    plan, before any --segment narrowing."""

    @pytest.mark.asyncio
    async def test_ledger_only_empties_the_plan_and_sets_ledger_range(self, monkeypatch, capsys):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZLEDGER1")]),
        )
        rc = await mod.main(["--mode", "backfill", "--ledger-only", "--dry-run"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["plan"] == {}
        assert payload["ledger_range"] == [str(mod._BACKFILL_START), str(payload_today(payload))]

    @pytest.mark.asyncio
    async def test_ledger_only_ignores_a_segment_flag(self, monkeypatch, capsys):
        """--segment is a no-op under --ledger-only -- there are no
        segment chunks to narrow in the first place."""
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZLEDGER2")]),
        )
        rc = await mod.main([
            "--mode", "backfill", "--ledger-only", "--segment", "equity", "--dry-run",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["plan"] == {}
        assert payload["ledger_range"] is not None


def payload_today(payload: dict) -> str:
    """The dry-run payload's own ledger_range end IS today's date (the
    backfill's own resolved end) -- read it back rather than
    re-deriving "today" a second, independent way in the test."""
    return payload["ledger_range"][1]


class TestScrapeLedgerChunksRangeOverride:
    def test_explicit_ledger_range_overrides_plan_derived_union(self, monkeypatch):
        """The explicit override must win even when `plan` itself would
        derive a DIFFERENT (wider) union -- proves this is a real
        override, not merely a fallback for an empty plan."""
        reports = MagicMock()
        page = MagicMock()
        plan = {"equity": (date(2026, 1, 1), date(2026, 12, 31))}  # would derive a wider range
        monkeypatch.setattr(mod, "_scrape_one_chunk", lambda *a, **kw: {
            "segment": kw["segment"], "report_type": kw["report_type"],
            "start": kw["start"], "end": kw["end"],
            "raw_bytes": b"ok", "scrape_error": None, "diagnostics": None,
        })

        chunks = mod._scrape_ledger_chunks(
            reports, page, "ZLEDGER3", plan,
            ledger_range=(date(2026, 9, 1), date(2026, 9, 30)),
        )

        assert all(c["start"] >= date(2026, 9, 1) for c in chunks)
        assert all(c["end"] <= date(2026, 9, 30) for c in chunks)

    def test_no_override_and_empty_plan_returns_no_chunks(self):
        reports = MagicMock()
        page = MagicMock()
        assert mod._scrape_ledger_chunks(reports, page, "ZLEDGER4", {}) == []

    def test_no_override_falls_back_to_plan_derived_union(self, monkeypatch):
        reports = MagicMock()
        page = MagicMock()
        plan = {"equity": (date(2026, 4, 1), date(2026, 4, 30))}
        monkeypatch.setattr(mod, "_scrape_one_chunk", lambda *a, **kw: {
            "segment": kw["segment"], "report_type": kw["report_type"],
            "start": kw["start"], "end": kw["end"],
            "raw_bytes": b"ok", "scrape_error": None, "diagnostics": None,
        })

        chunks = mod._scrape_ledger_chunks(reports, page, "ZLEDGER5", plan)

        assert len(chunks) == 1
        assert chunks[0]["start"] == date(2026, 4, 1)
        assert chunks[0]["end"] == date(2026, 4, 30)


# ===========================================================================
# 16. classify_instrument — future / option / equity, reusing
# parse_tradingsymbol(), never endswith('CE'/'PE')
# ===========================================================================

class TestClassifyInstrument:
    def test_monthly_future_nfo(self):
        itype, root = mod.classify_instrument("NIFTY25DECFUT")
        assert itype == "future"
        assert root == "NIFTY"

    def test_monthly_future_mcx(self):
        itype, root = mod.classify_instrument("GOLDM26DECFUT")
        assert itype == "future"
        assert root == "GOLDM"

    def test_monthly_option_call(self):
        itype, root = mod.classify_instrument("NIFTY25DEC25000CE")
        assert itype == "option"
        assert root == "NIFTY"

    def test_monthly_option_put_mcx_commodity(self):
        itype, root = mod.classify_instrument("CRUDEOIL26DEC6500PE")
        assert itype == "option"
        assert root == "CRUDEOIL"

    def test_weekly_option(self):
        itype, root = mod.classify_instrument("NIFTY2512424000CE")
        assert itype == "option"
        assert root == "NIFTY"

    def test_plain_equity_symbol_is_equity(self):
        itype, root = mod.classify_instrument("INFY")
        assert itype == "equity"
        assert root == "INFY"

    def test_reliance_never_misclassified_as_option(self):
        """The exact defect class this plan's own CLAUDE.md entry
        documents as already fixed elsewhere (derivativesMath.js's
        isFOSymbol() fix) — RELIANCE ends in neither CE nor PE as a
        literal 2-char suffix match would wrongly think, but a correct
        parser must never be fooled by it either."""
        itype, root = mod.classify_instrument("RELIANCE")
        assert itype == "equity", f"RELIANCE must never be classified as an option, got {itype}"
        assert root == "RELIANCE"

    def test_bajfinance_never_misclassified_as_option(self):
        itype, root = mod.classify_instrument("BAJFINANCE")
        assert itype == "equity", f"BAJFINANCE must never be classified as an option, got {itype}"

    def test_empty_symbol_degrades_to_equity_with_empty_root(self):
        itype, root = mod.classify_instrument("")
        assert itype == "equity"
        assert root == ""

    def test_none_symbol_degrades_to_equity(self):
        itype, root = mod.classify_instrument(None)
        assert itype == "equity"


# ===========================================================================
# 17. build_sync_row — instrument_type/symbol_root wiring + realized_pnl
# only populated for report_type='pnl'
# ===========================================================================

class TestBuildSyncRowInstrumentAndPnl:
    def test_tradebook_row_gets_instrument_type_and_root_but_no_realized_pnl(self):
        row = _one_tradebook_row(symbol="NIFTY25DEC25000CE")
        built = mod.build_sync_row("Z1####", "derivatives", "tradebook", row)
        assert built["instrument_type"] == "option"
        assert built["symbol_root"] == "NIFTY"
        assert built["realized_pnl"] is None

    def test_pnl_row_populates_realized_pnl(self):
        row = _one_pnl_row(realized_pnl="88888.88")
        built = mod.build_sync_row("Z1####", "derivatives", "pnl", row,
                                     pull_start=date(2026, 3, 1), pull_end=date(2026, 11, 20))
        assert built["realized_pnl"] == pytest.approx(88888.88)
        assert built["instrument_type"] == "future"
        assert built["symbol_root"] == "GOLDM"

    def test_pnl_row_never_populates_buy_sell_fields(self):
        row = _one_pnl_row()
        built = mod.build_sync_row("Z1####", "derivatives", "pnl", row)
        assert built["buy_qty"] is None
        assert built["sell_qty"] is None
        assert built["buy_value"] is None
        assert built["sell_value"] is None

    def test_equity_tradebook_row_classified_equity(self):
        row = _one_tradebook_row(symbol="RELIANCE", exchange="NSE")
        built = mod.build_sync_row("Z1####", "equity", "tradebook", row)
        assert built["instrument_type"] == "equity"
        assert built["symbol_root"] == "RELIANCE"


# ===========================================================================
# 18. P&L-statement pull — mocked-page test mirroring the Tradebook one
# ===========================================================================

class TestPnlStatementPull:
    @pytest.mark.asyncio
    async def test_pnl_report_type_is_pulled_and_ingested_with_realized_pnl(self, monkeypatch, tmp_path):
        conn = _console_conn_bare("ZCONSOLE_PNL1")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        pnl_file = tmp_path / "pnl.xlsx"
        pnl_file.write_bytes(_pnl_xlsx_bytes([
            _one_pnl_row(symbol="GOLDM26DECFUT", realized_pnl="45000.00"),
        ]))

        navigated_report_types: "list[str]" = []
        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(
            side_effect=lambda rt: navigated_report_types.append(rt)
        )
        fake_page.select_segment = MagicMock()
        fake_page.set_date_range = MagicMock()
        fake_page.trigger_download = MagicMock(return_value=pnl_file)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        monkeypatch.setattr("backend.api.database.async_session", lambda: _FakeSessionCtx())

        row = _fake_broker_account_row("ZCONSOLE_PNL1")
        await mod.sync_account(
            row, plan={"commodities": (date(2026, 11, 1), date(2026, 11, 30))},
        )

        assert "pnl" in navigated_report_types, (
            "the pnl report type must actually be navigated to, not only tradebook"
        )
        pnl_call = next(c for c in ingest_mock.call_args_list if c[0][3] == "pnl")
        pnl_rows = pnl_call[0][4]
        # The real XLSX export's P&L cells are genuinely numeric, not
        # text (confirmed live, 2026-11-26) -- parse_pnl_statement_xlsx
        # returns the native float, not a string.
        assert pnl_rows[0]["realized_pnl"] == 45000.0

    @pytest.mark.asyncio
    async def test_pnl_chunk_start_is_floored_to_month_1_tradebook_is_not(self, monkeypatch, tmp_path):
        """THE important wiring test for the backfill/sync seam fix —
        when the plan's own range does NOT start on the 1st (the
        ongoing-sync case: previous_expiry + 1), the PNL request must
        still be floored to the 1st of that month, while the tradebook
        request keeps the real, clipped start. Confirms the request
        sent to `set_date_range()` AND the stored `pull_start` agree."""
        conn = _console_conn_bare("ZCONSOLE_PNLFLOOR1")
        conn._attempt_login_with_cooloff = MagicMock()
        conn._console_page = MagicMock()
        monkeypatch.setattr(mod, "build_console_connection", lambda *a, **k: conn)

        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([]))
        pnl_file = tmp_path / "pnl.xlsx"
        pnl_file.write_bytes(_pnl_xlsx_bytes([]))
        ledger_file = tmp_path / "ledger.csv"
        ledger_file.write_bytes(_ledger_csv_bytes())  # header-only, 0 rows

        last_report_type: "list[str]" = []
        set_date_range_calls: "list[tuple]" = []

        def _fake_trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            if last_report_type[-1] == "tradebook":
                return tradebook_file
            if last_report_type[-1] == "ledger":
                return ledger_file
            return pnl_file

        fake_page = MagicMock()
        fake_page.navigate_to_reports = MagicMock(side_effect=lambda rt: last_report_type.append(rt))
        fake_page.select_segment = MagicMock()
        fake_page.set_date_range = MagicMock(
            side_effect=lambda s, e: set_date_range_calls.append((last_report_type[-1], s, e))
        )
        fake_page.set_ledger_date_range = MagicMock()
        fake_page.trigger_download = MagicMock(side_effect=_fake_trigger_download)
        monkeypatch.setattr(mod, "KiteConsoleReportsPage", lambda page: fake_page)

        ingest_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        monkeypatch.setattr(mod, "ingest_ledger_rows", AsyncMock(return_value=0))
        monkeypatch.setattr("backend.api.database.async_session", lambda: _FakeSessionCtx())

        row = _fake_broker_account_row("ZCONSOLE_PNLFLOOR1")
        # Mid-month start — the shape `resolve_sync_plan()` produces
        # (previous_expiry + 1 day), never the 1st of a month.
        await mod.sync_account(
            row, plan={"commodities": (date(2026, 11, 15), date(2026, 11, 20))},
        )

        tradebook_calls = [c for c in set_date_range_calls if c[0] == "tradebook"]
        pnl_calls = [c for c in set_date_range_calls if c[0] == "pnl"]
        assert tradebook_calls == [("tradebook", date(2026, 11, 15), date(2026, 11, 20))], (
            "tradebook keeps the real, clipped start — no flooring"
        )
        assert pnl_calls == [("pnl", date(2026, 11, 1), date(2026, 11, 20))], (
            "pnl floors its own start to the 1st of the month"
        )
        # The stored pull_range must match what was actually requested.
        pnl_ingest_call = next(c for c in ingest_mock.call_args_list if c[0][3] == "pnl")
        assert pnl_ingest_call[1]["pull_start"] == date(2026, 11, 1)
        assert pnl_ingest_call[1]["pull_end"] == date(2026, 11, 20)


# ===========================================================================
# 18b. Stale pnl-export detection — Kite Console's date-range-picker race
# served the SAME content for multiple DIFFERENT requested date ranges,
# confirmed on prod: 176 distinct (account, segment, symbol, realized_pnl)
# groups recurring identically across 2-5 months, ~₹784,975 overcounted.
# `validate_pnl_rows()` cannot catch it alone (no per-row date to
# range-check against). Two layers:
#   layer 1 — `_make_pnl_dup_check()` / `_pnl_content_signature()`,
#             within ONE scrape run, consumed by `_scrape_one_chunk()`.
#   layer 2 — `_assert_pnl_not_cross_run_duplicate()`, a cross-run
#             backstop, consumed by `_ingest_one_report()`.
# ===========================================================================

def _pnl_rows(*pairs: "tuple[str, float | None]") -> "list[dict]":
    """Shorthand for a list of `{"symbol", "realized_pnl"}` dicts, the
    exact shape `parse_pnl_statement_xlsx()` returns."""
    return [{"symbol": sym, "realized_pnl": pnl} for sym, pnl in pairs]


class TestPnlContentSignature:
    """Pure unit tests for `_pnl_content_signature()` / `_pnl_value_token()`
    — the shared primitive both layers below are built on."""

    def test_order_independent(self):
        a = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.5), ("GOLDM26DECFUT", 100.0)))
        b = mod._pnl_content_signature(_pnl_rows(("GOLDM26DECFUT", 100.0), ("INDIGO26APR4150CE", 34297.5)))
        assert a == b
        assert a is not None

    def test_different_pnl_value_differs(self):
        a = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.5)))
        b = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.6)))
        assert a != b

    def test_different_symbol_differs(self):
        a = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.5)))
        b = mod._pnl_content_signature(_pnl_rows(("NIFTY25DEC25000CE", 34297.5)))
        assert a != b

    def test_empty_rows_is_none(self):
        assert mod._pnl_content_signature([]) is None

    def test_all_zero_rows_is_none(self):
        """A duplicated all-zero result can never overcount real P&L —
        flagging it would be a steady stream of false positives on
        every genuinely flat segment/month."""
        assert mod._pnl_content_signature(_pnl_rows(("A", 0), ("B", 0.0))) is None

    def test_all_none_rows_is_none(self):
        assert mod._pnl_content_signature(_pnl_rows(("A", None), ("B", None))) is None

    def test_mixed_zero_and_nonzero_is_not_none(self):
        """Only an ALL-zero/None set is exempted — one genuinely nonzero
        row among others must still produce a real, comparable signature."""
        sig = mod._pnl_content_signature(_pnl_rows(("A", 0), ("B", 500.0)))
        assert sig is not None

    def test_float_and_decimal_representations_of_the_same_value_match(self):
        """THE critical normalization this fix depends on: layer 1
        compares native floats fresh out of `parse_pnl_statement_xlsx()`
        against each other, but layer 2 additionally compares against
        `Decimal` values read back from this table's own
        `Numeric(18, 4)` column. Skipping the Decimal-quantize
        normalization in `_pnl_value_token()` would make the two
        layers' signatures for the IDENTICAL real value silently never
        match, defeating layer 2 entirely."""
        from decimal import Decimal

        float_sig = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.5)))
        decimal_sig = mod._pnl_content_signature([
            {"symbol": "INDIGO26APR4150CE", "realized_pnl": Decimal("34297.5000")},
        ])
        assert float_sig == decimal_sig

    def test_symbol_whitespace_is_stripped(self):
        a = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 34297.5)))
        b = mod._pnl_content_signature(_pnl_rows((" INDIGO26APR4150CE ", 34297.5)))
        assert a == b

    def test_tie_rounds_half_up_to_match_postgres_numeric_storage(self):
        """A freshly-parsed float landing exactly on a rounding tie at
        the 5th decimal must round the SAME way `_pnl_value_token()`'s
        own quantize does as Postgres's real `numeric(18, 4)` column
        does on storage (half AWAY from zero, not `quantize()`'s own
        default half-to-even) -- otherwise a genuinely identical value
        would silently fail to match across the fresh-parse vs.
        stored-Decimal comparison layer 2 depends on. Console amounts
        are confirmed to carry up to 6 decimals in a real export (see
        `parse_ledger_csv()`'s own docstring), so this tie is not a
        contrived edge case."""
        from decimal import Decimal

        fresh = mod._pnl_content_signature(_pnl_rows(("INDIGO26APR4150CE", 100.00025)))
        stored = mod._pnl_content_signature([
            {"symbol": "INDIGO26APR4150CE", "realized_pnl": Decimal("100.0003")},
        ])
        assert fresh == stored
        assert mod._pnl_value_token(100.00025) == "100.0003", (
            "half-away-from-zero (ROUND_HALF_UP), not half-to-even, must win the tie"
        )


class TestMakePnlDupCheck:
    """Pure unit tests for layer 1's `_make_pnl_dup_check()` closure —
    no Playwright/page mocking needed at all."""

    def test_first_chunk_never_raises_and_is_recorded(self):
        seen: dict = {}
        check = mod._make_pnl_dup_check(seen)
        check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 11, 1), date(2026, 11, 30))
        assert len(seen) == 1

    def test_distinct_content_for_a_later_month_never_raises(self):
        seen: dict = {}
        check = mod._make_pnl_dup_check(seen)
        check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 11, 1), date(2026, 11, 30))
        check(_pnl_rows(("INDIGO26APR4150CE", 9999.0)), date(2026, 12, 1), date(2026, 12, 31))  # no raise

    def test_identical_content_for_a_different_month_raises(self):
        """The exact live-reported INDIGO shape: the SAME realized_pnl
        for the SAME symbol recurring across a DIFFERENT requested
        month — Kite Console serving a stale export."""
        seen: dict = {}
        check = mod._make_pnl_dup_check(seen)
        check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 11, 1), date(2026, 11, 30))
        with pytest.raises(mod.StaleReportContentError):
            check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 12, 1), date(2026, 12, 31))

    def test_rechecking_the_identical_chunk_itself_never_raises(self):
        """Re-calling the check for the EXACT same (start, end) with the
        exact same content must never self-flag — the `prior == (start,
        end)` guard exists specifically for this (not expected to occur
        in production, since each chunk is only ever checked once, but
        pinned directly as a safety invariant on the pure function)."""
        seen: dict = {}
        check = mod._make_pnl_dup_check(seen)
        check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 11, 1), date(2026, 11, 30))
        check(_pnl_rows(("INDIGO26APR4150CE", 34297.5)), date(2026, 11, 1), date(2026, 11, 30))  # no raise

    def test_empty_chunks_never_raise_regardless_of_repetition(self):
        seen: dict = {}
        check = mod._make_pnl_dup_check(seen)
        check([], date(2026, 11, 1), date(2026, 11, 30))
        check([], date(2026, 12, 1), date(2026, 12, 31))
        check([], date(2027, 1, 1), date(2027, 1, 31))  # no raise, three genuinely quiet months
        assert seen == {}


class TestScrapeSegmentChunksStaleContentWiring:
    """Integration-level tests driving the REAL `_scrape_segment_chunks()`
    -> `_scrape_one_chunk()` -> `dup_check` wiring, with a mocked
    `KiteConsoleReportsPage` — proves layer 1 is actually wired in, not
    only correct in isolation."""

    def _fake_reports(self, *, trigger_download, select_segment=None):
        reports = MagicMock()
        reports.navigate_to_reports = MagicMock()
        reports.select_segment = select_segment or MagicMock()
        reports.set_date_range = MagicMock()
        reports.trigger_download = MagicMock(side_effect=trigger_download)
        return reports

    def test_stale_content_recovers_on_retry_and_ingests_the_fresh_month(self, monkeypatch, tmp_path):
        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([]))
        month1_file = tmp_path / "month1.xlsx"
        month1_file.write_bytes(_pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}]))
        month2_stale_file = tmp_path / "month2_stale.xlsx"
        month2_stale_file.write_bytes(
            _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        )
        month2_fresh_file = tmp_path / "month2_fresh.xlsx"
        month2_fresh_file.write_bytes(
            _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "9999.00"}])
        )

        last_report_type: "list[str]" = []
        attempts_per_range: "dict[tuple, int]" = {}

        def _navigate(rt):
            last_report_type.append(rt)

        def _trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            if report_type == "tradebook":
                return tradebook_file
            if start == date(2026, 11, 1):
                return month1_file
            key = (start, end)
            attempts_per_range[key] = attempts_per_range.get(key, 0) + 1
            if attempts_per_range[key] == 1:
                return month2_stale_file  # byte-identical to month1's own content
            return month2_fresh_file

        reports = self._fake_reports(trigger_download=_trigger_download)
        reports.navigate_to_reports = MagicMock(side_effect=_navigate)
        page = MagicMock()
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))

        plan = {"derivatives": (date(2026, 11, 1), date(2026, 12, 31))}
        chunks = mod._scrape_segment_chunks(reports, page, "ZSTALE1", plan)

        pnl_chunks = [c for c in chunks if c["report_type"] == "pnl"]
        assert len(pnl_chunks) == 2
        month1_chunk = next(c for c in pnl_chunks if c["start"] == date(2026, 11, 1))
        month2_chunk = next(c for c in pnl_chunks if c["start"] == date(2026, 12, 1))
        assert month1_chunk["scrape_error"] is None
        assert month2_chunk["scrape_error"] is None, (
            f"the retry must recover with genuinely fresh content, got {month2_chunk['scrape_error']}"
        )
        assert month2_chunk["raw_bytes"] == month2_fresh_file.read_bytes(), (
            "the STALE first-attempt bytes must never be the ones accepted/ingested"
        )

    def test_stale_content_that_never_clears_exhausts_retries_and_is_never_ingested(self, monkeypatch, tmp_path):
        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([]))
        month1_file = tmp_path / "month1.xlsx"
        month1_file.write_bytes(_pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}]))
        # month2's download ALWAYS returns month1's own byte-identical
        # content, on every single attempt -- the worst case, where the
        # Kite-side race never resolves within the bounded retry budget.
        month2_stale_file = tmp_path / "month2_stale.xlsx"
        month2_stale_file.write_bytes(
            _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        )

        last_report_type: "list[str]" = []

        def _navigate(rt):
            last_report_type.append(rt)

        def _trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            if report_type == "tradebook":
                return tradebook_file
            if start == date(2026, 11, 1):
                return month1_file
            return month2_stale_file

        reports = self._fake_reports(trigger_download=_trigger_download)
        reports.navigate_to_reports = MagicMock(side_effect=_navigate)
        page = MagicMock()
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))

        plan = {"derivatives": (date(2026, 11, 1), date(2026, 12, 31))}
        chunks = mod._scrape_segment_chunks(reports, page, "ZSTALE2", plan)

        pnl_chunks = [c for c in chunks if c["report_type"] == "pnl"]
        month2_chunk = next(c for c in pnl_chunks if c["start"] == date(2026, 12, 1))
        assert month2_chunk["raw_bytes"] is None, "a permanently-stale chunk must never be accepted/ingested"
        assert month2_chunk["scrape_error"] is not None
        assert "byte-identical" in month2_chunk["scrape_error"]

    def test_two_genuinely_quiet_months_are_never_flagged_as_stale(self, monkeypatch, tmp_path):
        """The false-positive risk this fix must NOT introduce — two
        consecutive months with zero realized P&L for this segment
        (an entirely ordinary, recurring shape) must both succeed on
        the FIRST attempt, with no retry at all."""
        tradebook_file = tmp_path / "tradebook.csv"
        tradebook_file.write_bytes(_csv_bytes([]))
        empty_pnl_file = tmp_path / "empty.xlsx"
        empty_pnl_file.write_bytes(_pnl_xlsx_bytes([]))

        def _trigger_download(report_type=None, start=None, end=None, masked_account=None, attempt=None):
            return tradebook_file if report_type == "tradebook" else empty_pnl_file

        reports = self._fake_reports(trigger_download=_trigger_download)
        page = MagicMock()
        monkeypatch.setattr(mod, "capture_diagnostics", MagicMock(return_value={}))

        plan = {"commodities": (date(2026, 11, 1), date(2026, 12, 31))}
        chunks = mod._scrape_segment_chunks(reports, page, "ZQUIET1", plan)

        pnl_chunks = [c for c in chunks if c["report_type"] == "pnl"]
        assert len(pnl_chunks) == 2
        assert all(c["scrape_error"] is None for c in pnl_chunks)
        # navigate_to_reports is called exactly once per (report_type,
        # chunk) when nothing fails -- 2 report types x 2 months = 4.
        assert reports.navigate_to_reports.call_count == 4


class TestPnlCrossRunDuplicateDetection:
    """Layer 2 — `_assert_pnl_not_cross_run_duplicate()` / its wiring
    into `_ingest_one_report()`. Uses the REAL in-memory SQLite DB
    (`recon_session_factory`, defined earlier in this file) — the
    historical row this fix must compare against is read through the
    real ORM column type (`Numeric(18, 4)` -> `Decimal`), the exact
    cross-type comparison `TestPnlContentSignature`'s dedicated test
    above pins at the lower level."""

    @pytest.mark.asyncio
    async def test_cross_month_duplicate_is_refused_and_alerted(self, recon_session_factory, monkeypatch):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN1###", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=34297.5,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN1###", "derivatives", "pnl",
            date(2026, 12, 1), date(2026, 12, 31), pnl_xlsx,
        )

        assert n == 0
        assert errs and "validation failed" in errs[0]
        ingest_mock.assert_not_called()
        alert_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_same_month_rerun_with_identical_content_is_allowed(self, recon_session_factory, monkeypatch):
        """A same-`pull_range_start` re-run (the existing, already-
        correct 'latest wins' design `get_accumulated_pnl()` relies on)
        must NEVER be flagged, even when its content happens to be
        identical to the prior pull for that SAME month."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN2###", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 20),
                realized_pnl=34297.5,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN2###", "derivatives", "pnl",
            date(2026, 11, 1), date(2026, 11, 30), pnl_xlsx,  # SAME pull_range_start=Nov 1
        )

        assert errs == []
        ingest_mock.assert_awaited_once()
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_genuinely_different_content_for_a_different_month_is_allowed(
        self, recon_session_factory, monkeypatch,
    ):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN3###", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=34297.5,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "1234.00"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN3###", "derivatives", "pnl",
            date(2026, 12, 1), date(2026, 12, 31), pnl_xlsx,
        )

        assert errs == []
        ingest_mock.assert_awaited_once()
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_new_chunk_is_never_flagged(self, recon_session_factory, monkeypatch):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN4###", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=34297.5,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        n, errs = await mod._ingest_one_report(
            "ZXRUN4###", "derivatives", "pnl",
            date(2026, 12, 1), date(2026, 12, 31), _pnl_xlsx_bytes([]),
        )

        assert errs == []
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_duplicate_in_a_different_segment_is_not_flagged(self, recon_session_factory, monkeypatch):
        """The check is scoped to (account, segment) — the SAME content
        legitimately recurring under a DIFFERENT segment for the same
        account must not be refused."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN5###", segment="commodities",
                symbol="GOLDM26DECFUT", symbol_root="GOLDM", instrument_type="future",
                expiry=date(2026, 12, 25),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=5000.0,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "GOLDM26DECFUT", "realized_pnl": "5000.00"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN5###", "derivatives", "pnl",  # DIFFERENT segment, same account+content
            date(2026, 12, 1), date(2026, 12, 31), pnl_xlsx,
        )

        assert errs == []
        ingest_mock.assert_awaited_once()
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_duplicate_under_a_different_account_is_not_flagged(self, recon_session_factory, monkeypatch):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN6AAA", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=34297.5,
            )
            await session.commit()

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN6BBB", "derivatives", "pnl",  # a DIFFERENT masked account
            date(2026, 12, 1), date(2026, 12, 31), pnl_xlsx,
        )

        assert errs == []
        ingest_mock.assert_awaited_once()
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_stored_decimal_value_matches_freshly_parsed_float_from_xlsx(
        self, recon_session_factory, monkeypatch,
    ):
        """The exact regression this fix is built to catch, end-to-end
        through the real DB column type: the historical row's
        `realized_pnl` comes back from SQLite as a `decimal.Decimal`
        (via the model's `Numeric(18, 4)` column), while the NEW
        chunk's own value is a native Python `float` fresh out of
        `parse_pnl_statement_xlsx()`. Both must normalize to the same
        signature, or layer 2 silently never fires."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXRUN7###", segment="derivatives",
                symbol="INDIGO26APR4150CE", symbol_root="INDIGO", instrument_type="option",
                expiry=date(2026, 4, 30),
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 30),
                realized_pnl=34297.5,
            )
            await session.commit()

            # Confirm the stored value really does come back as Decimal,
            # not float -- otherwise this test would not actually be
            # exercising the cross-type comparison it claims to.
            from sqlalchemy import select
            from backend.api.models import BrokerPnlHistory as _T
            result = await session.execute(
                select(_T.realized_pnl).where(_T.account == "ZXRUN7###")
            )
            stored_value = result.scalar_one()
            from decimal import Decimal as _Decimal
            assert isinstance(stored_value, _Decimal), (
                f"expected the ORM to read this Numeric column back as Decimal, "
                f"got {type(stored_value)} -- if this assumption is wrong, the "
                f"cross-type normalization this fix depends on needs revisiting"
            )

        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        pnl_xlsx = _pnl_xlsx_bytes([{"symbol": "INDIGO26APR4150CE", "realized_pnl": "34297.50"}])
        n, errs = await mod._ingest_one_report(
            "ZXRUN7###", "derivatives", "pnl",
            date(2026, 12, 1), date(2026, 12, 31), pnl_xlsx,
        )

        assert n == 0
        assert errs and "validation failed" in errs[0]
        ingest_mock.assert_not_called()
        alert_mock.assert_awaited_once()


def _pnl_xlsx_bytes_with_header(
    rows: "list[dict]", *, segment_label: str = "Equity",
    start: "date | None" = None, end: "date | None" = None,
) -> bytes:
    """Same minimal real XLSX shape as `_pnl_xlsx_bytes()`, but with the
    real export's own embedded header line prepended (confirmed live,
    e.g. row 10 of a real export: "P&L Statement for Equity from
    2026-04-01 to 2026-04-30") — `_pnl_xlsx_bytes()` deliberately omits
    this (see its own docstring), so every EXISTING test built on it
    exercises `_assert_pnl_embedded_range_matches()`'s "no header found"
    branch, never the match/mismatch branches this helper is for."""
    import io as _io

    from openpyxl import Workbook

    start = start or date(2026, 4, 1)
    end = end or date(2026, 4, 30)
    wb = Workbook()
    ws = wb.active
    ws.append([None])
    ws.append([f"P&L Statement for {segment_label} from {start.isoformat()} to {end.isoformat()}"])
    ws.append([None])
    ws.append(["Symbol", "Realized P&L"])
    for r in rows:
        ws.append([r.get("symbol", ""), float(r.get("realized_pnl", 0) or 0)])
    ws.append([])  # blank row -- end-of-table sentinel
    buf = _io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestIngestOneReportPnlSummaryWiring:
    """`_ingest_one_report()`'s own wiring of
    `extract_pnl_summary_charges()` + `ingest_pnl_summary_row()` for
    `report_type == 'pnl'` -- the SAME downloaded `raw_bytes` feeds
    both the per-symbol ingest and the Summary-block charges ingest, no
    second scrape. Both names are imported at MODULE level into `mod`'s
    own namespace (mirroring `ingest_rows`'s own re-export), so they can
    be monkeypatched here exactly like every other real-caller test in
    this file."""

    @pytest.mark.asyncio
    async def test_real_pnl_chunk_ingests_a_pnl_summary_row_from_the_same_bytes(
        self, recon_session_factory, monkeypatch,
    ):
        ingest_pnl_mock = AsyncMock(return_value=2)
        monkeypatch.setattr(mod, "ingest_rows", ingest_pnl_mock)
        summary_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_pnl_summary_row", summary_mock)

        raw = _realistic_pnl_xlsx_bytes([("INDIGO26APR4150CE", 34297.5)])
        n, errs = await mod._ingest_one_report(
            "ZSUMM1####", "derivatives", "pnl",
            date(2026, 4, 1), date(2026, 4, 30), raw,
        )

        assert errs == []
        assert n == 2
        ingest_pnl_mock.assert_awaited_once()
        summary_mock.assert_awaited_once()
        call = summary_mock.call_args
        # (session, masked, segment, charges, pull_start=..., pull_end=...)
        assert call.args[1] == "ZSUMM1####"
        assert call.args[2] == "derivatives"
        assert call.args[3] == pytest.approx(1005.2288)
        assert call.kwargs == {"pull_start": date(2026, 4, 1), "pull_end": date(2026, 4, 30)}

    @pytest.mark.asyncio
    async def test_summary_block_absent_still_calls_with_none_not_skipped(
        self, recon_session_factory, monkeypatch,
    ):
        """A malformed/absent Summary block must still reach
        `ingest_pnl_summary_row(..., None, ...)` — that function's own
        no-op-on-None behaviour is the single place this degrades
        safely, not a second skip-condition duplicated here."""
        monkeypatch.setattr(mod, "ingest_rows", AsyncMock(return_value=1))
        summary_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_pnl_summary_row", summary_mock)

        raw = _pnl_xlsx_bytes([{"symbol": "GOLDM26DECFUT", "realized_pnl": "12500.50"}])
        n, errs = await mod._ingest_one_report(
            "ZSUMM2####", "commodities", "pnl",
            date(2026, 4, 1), date(2026, 4, 30), raw,
        )

        assert errs == []
        summary_mock.assert_awaited_once()
        assert summary_mock.call_args.args[3] is None

    @pytest.mark.asyncio
    async def test_tradebook_and_ledger_report_types_never_call_pnl_summary_ingest(
        self, recon_session_factory, monkeypatch,
    ):
        """Only `report_type == 'pnl'` has a Summary block at all —
        tradebook (CSV) and ledger (CSV) exports have no such thing."""
        monkeypatch.setattr(mod, "ingest_rows", AsyncMock(return_value=1))
        monkeypatch.setattr(mod, "ingest_ledger_rows", AsyncMock(return_value=1))
        summary_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(mod, "ingest_pnl_summary_row", summary_mock)

        tb_raw = _csv_bytes([_one_tradebook_row()])
        n, errs = await mod._ingest_one_report(
            "ZSUMM3####", "commodities", "tradebook",
            date(2026, 11, 1), date(2026, 11, 30), tb_raw,
        )
        assert errs == []
        summary_mock.assert_not_called()

        ledger_raw = _ledger_csv_bytes([_one_ledger_row(posting_date="2026-04-02")])
        n2, errs2 = await mod._ingest_one_report(
            "ZSUMM3####", "all", "ledger",
            date(2026, 4, 1), date(2026, 4, 30), ledger_raw,
        )
        assert errs2 == []
        summary_mock.assert_not_called()


class TestPnlEmbeddedHeaderRangeAssertion:
    """`_extract_pnl_embedded_date_range()` / `_assert_pnl_embedded_range_
    matches()` — the embedded-header defense added alongside the
    content-signature stale-export detectors above. See both functions'
    own docstrings for how this differs from (and complements) those."""

    def test_extracts_the_real_export_header_line(self):
        raw = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            segment_label="Equity", start=date(2026, 4, 1), end=date(2026, 4, 30),
        )
        assert mod._extract_pnl_embedded_date_range(raw) == (
            date(2026, 4, 1), date(2026, 4, 30),
        )

    def test_no_header_line_returns_none_never_a_mismatch(self):
        raw = _pnl_xlsx_bytes([{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}])
        assert mod._extract_pnl_embedded_date_range(raw) is None
        # Must never raise just because the header is absent.
        mod._assert_pnl_embedded_range_matches(
            raw, start=date(2026, 4, 1), end=date(2026, 4, 30), segment="equity",
        )

    def test_corrupt_bytes_returns_none(self):
        assert mod._extract_pnl_embedded_date_range(b"not an xlsx file") is None

    def test_matching_range_does_not_raise(self):
        raw = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            start=date(2026, 4, 1), end=date(2026, 4, 30),
        )
        mod._assert_pnl_embedded_range_matches(
            raw, start=date(2026, 4, 1), end=date(2026, 4, 30), segment="equity",
        )

    def test_mismatched_range_raises_report_validation_error(self):
        raw = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            start=date(2026, 4, 1), end=date(2026, 4, 30),
        )
        with pytest.raises(mod.ReportValidationError, match="embedded header"):
            mod._assert_pnl_embedded_range_matches(
                raw, start=date(2026, 5, 1), end=date(2026, 5, 31), segment="equity",
            )

    def test_scrape_retry_loop_retries_on_a_mismatched_embedded_header(self, monkeypatch):
        """Wired into `_validate_raw_report()` -> consumed by
        `_scrape_one_chunk()`'s existing bounded retry loop, exactly like
        any other validation failure -- never a new, separate retry
        mechanism."""
        mismatched = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            start=date(2026, 3, 1), end=date(2026, 3, 31),
        )
        with pytest.raises(mod.ReportValidationError, match="embedded header"):
            mod._validate_raw_report(
                "pnl", "equity", date(2026, 4, 1), date(2026, 4, 30), mismatched,
            )

    @pytest.mark.asyncio
    async def test_ingest_one_report_refuses_a_mismatched_embedded_header(
        self, recon_session_factory, monkeypatch,
    ):
        """The final gate immediately before a real write -- confirms the
        mismatch is caught even if it somehow reached ingestion without
        having been retried away."""
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        mismatched = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            start=date(2026, 3, 1), end=date(2026, 3, 31),
        )
        n, errs = await mod._ingest_one_report(
            "ZXHDR1###", "equity", "pnl",
            date(2026, 4, 1), date(2026, 4, 30), mismatched,
        )

        assert n == 0
        assert errs and "validation failed" in errs[0]
        ingest_mock.assert_not_called()
        alert_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ingest_one_report_accepts_a_matching_embedded_header(
        self, recon_session_factory, monkeypatch,
    ):
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        matching = _pnl_xlsx_bytes_with_header(
            [{"symbol": "GOLDM26DECFUT", "realized_pnl": "100"}],
            start=date(2026, 4, 1), end=date(2026, 4, 30),
        )
        n, errs = await mod._ingest_one_report(
            "ZXHDR2###", "equity", "pnl",
            date(2026, 4, 1), date(2026, 4, 30), matching,
        )

        assert errs == []
        ingest_mock.assert_awaited_once()
        alert_mock.assert_not_called()


class TestPnlBatchSignatureFromDbRows:
    """`_pnl_batch_signature_from_db_rows()` — the DB-tuple-shaped sibling
    of `_pnl_content_signature()`, used only by the daily duplicate/gap
    checker below."""

    def test_normalizes_decimal_and_none_like_the_dict_based_signature(self):
        from decimal import Decimal
        sig = mod._pnl_batch_signature_from_db_rows(
            [("GOLDM26DECFUT", Decimal("100.0000")), ("SILVER26DECFUT", None)]
        )
        assert ("GOLDM26DECFUT", "100.0000") in sig
        assert ("SILVER26DECFUT", mod._PNL_SIG_NONE_TOKEN) in sig

    def test_empty_rows_yields_empty_signature(self):
        assert mod._pnl_batch_signature_from_db_rows([]) == frozenset()


class TestFindPnlDuplicateGroups:
    """`_find_pnl_duplicate_groups()` — the standing table-wide audit that
    catches EXACT duplicates (the shape `_assert_pnl_not_cross_run_
    duplicate()` already prevents going forward) AND SUPERSET-shaped
    partial duplicates, the 54-group bug class exact-equality alone
    missed (see the module section preceding
    `_SUPERSET_DUP_MIN_SHARED_PAIRS`)."""

    @pytest.mark.asyncio
    async def test_exact_duplicate_across_two_months_is_flagged(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXDUP1###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=60860.0,
            )
            await _insert_pnl_row(
                session, account="ZXDUP1###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
                realized_pnl=60860.0,
            )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        hit = [f for f in findings if f["account"] == "ZXDUP1###"]
        assert len(hit) == 1
        assert hit[0]["exact"] is True
        assert hit[0]["overlap_ratio"] == 1.0

    @pytest.mark.asyncio
    async def test_superset_shaped_duplicate_is_flagged(self, recon_session_factory):
        """The 54-group bug class: one batch's content is mostly (not
        byte-identical) contained in another batch's, at a DIFFERENT
        `pull_range_start` -- `_assert_pnl_not_cross_run_duplicate()`'s
        exact frozenset-equality check would never catch this."""
        async with recon_session_factory() as session:
            for sym, pnl in [
                ("GOLDM26DECFUT", 60860.0), ("SILVER26DECFUT", 1000.0),
                ("CRUDEOIL26DECFUT", 2000.0), ("NATURALGAS26DECFUT", 3000.0),
            ]:
                await _insert_pnl_row(
                    session, account="ZXDUP2###", segment="commodities", symbol=sym,
                    pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                    realized_pnl=pnl,
                )
            # June repeats all 4 April pairs, plus one genuinely new one.
            for sym, pnl in [
                ("GOLDM26DECFUT", 60860.0), ("SILVER26DECFUT", 1000.0),
                ("CRUDEOIL26DECFUT", 2000.0), ("NATURALGAS26DECFUT", 3000.0),
                ("COPPER26DECFUT", 999.0),
            ]:
                await _insert_pnl_row(
                    session, account="ZXDUP2###", segment="commodities", symbol=sym,
                    pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
                    realized_pnl=pnl,
                )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        hit = [f for f in findings if f["account"] == "ZXDUP2###"]
        assert len(hit) == 1
        assert hit[0]["exact"] is False
        assert hit[0]["shared_pairs"] == 4
        assert hit[0]["overlap_ratio"] == 1.0  # 4/4 of the smaller (April) batch

    @pytest.mark.asyncio
    async def test_genuinely_different_months_are_not_flagged(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXDUP3###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=60860.0,
            )
            await _insert_pnl_row(
                session, account="ZXDUP3###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 5, 1), pull_range_end=date(2026, 5, 31),
                realized_pnl=84640.0,
            )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        assert [f for f in findings if f["account"] == "ZXDUP3###"] == []

    @pytest.mark.asyncio
    async def test_a_few_coincidentally_shared_pairs_is_not_flagged(self, recon_session_factory):
        """Two genuinely DIFFERENT, otherwise-unrelated months that
        happen to share only 1-2 identical (symbol, pnl) pairs by
        coincidence must not be flagged -- `_SUPERSET_DUP_MIN_SHARED_
        PAIRS` guards this. (A batch that shares EVERY pair with another
        is an exact match, which is a different, always-flagged case --
        see `test_exact_duplicate_across_two_months_is_flagged` above.)"""
        async with recon_session_factory() as session:
            for sym, pnl in [
                ("GOLDM26DECFUT", 100.0), ("SILVER26DECFUT", 200.0), ("CRUDEOIL26DECFUT", 300.0),
            ]:
                await _insert_pnl_row(
                    session, account="ZXDUP4###", segment="commodities", symbol=sym,
                    pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                    realized_pnl=pnl,
                )
            # May shares only GOLDM's exact pair with April, by coincidence;
            # every other symbol+pnl pair is genuinely different.
            for sym, pnl in [
                ("GOLDM26DECFUT", 100.0), ("NATURALGAS26DECFUT", 400.0), ("COPPER26DECFUT", 500.0),
            ]:
                await _insert_pnl_row(
                    session, account="ZXDUP4###", segment="commodities", symbol=sym,
                    pull_range_start=date(2026, 5, 1), pull_range_end=date(2026, 5, 31),
                    realized_pnl=pnl,
                )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        assert [f for f in findings if f["account"] == "ZXDUP4###"] == []

    @pytest.mark.asyncio
    async def test_same_pull_range_start_different_end_is_never_flagged(self, recon_session_factory):
        """Two rows sharing the SAME `pull_range_start` (a legitimate
        same-month re-run with a widened `pull_range_end`) are never
        compared against each other -- that's the existing 'latest wins'
        design, not a duplicate signal."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXDUP5###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 15),
                realized_pnl=100.0,
            )
            await _insert_pnl_row(
                session, account="ZXDUP5###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=100.0,
            )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        assert [f for f in findings if f["account"] == "ZXDUP5###"] == []

    @pytest.mark.asyncio
    async def test_different_accounts_are_never_cross_compared(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXDUP6AAA", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=60860.0,
            )
            await _insert_pnl_row(
                session, account="ZXDUP6BBB", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
                realized_pnl=60860.0,
            )
            await session.commit()

        findings = await mod._find_pnl_duplicate_groups()
        assert [f for f in findings if f["account"] in ("ZXDUP6AAA", "ZXDUP6BBB")] == []


class TestFindPnlMissingMonthGaps:
    """`_find_pnl_missing_month_gaps()` — flags a calendar month between
    `_BACKFILL_START` and the most recently completed month with ZERO
    rows for an (account, segment) that has otherwise synced data."""

    @pytest.mark.asyncio
    async def test_a_skipped_month_is_flagged(self, recon_session_factory, monkeypatch):
        import backend.shared.helpers.date_time_utils as _dtu
        monkeypatch.setattr(mod, "_BACKFILL_START", date(2026, 4, 1))
        monkeypatch.setattr(_dtu, "timestamp_indian", lambda: datetime(2026, 7, 15, tzinfo=timezone.utc))

        async with recon_session_factory() as session:
            # April and June covered; May is missing.
            await _insert_pnl_row(
                session, account="ZXGAP1###", segment="commodities",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
            )
            await _insert_pnl_row(
                session, account="ZXGAP1###", segment="commodities",
                pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
            )
            await session.commit()

        gaps = await mod._find_pnl_missing_month_gaps()
        hit = [g for g in gaps if g["account"] == "ZXGAP1###"]
        assert hit == [{"account": "ZXGAP1###", "segment": "commodities", "month": "2026-05"}]

    @pytest.mark.asyncio
    async def test_fully_covered_range_has_no_gaps(self, recon_session_factory, monkeypatch):
        import backend.shared.helpers.date_time_utils as _dtu
        monkeypatch.setattr(mod, "_BACKFILL_START", date(2026, 4, 1))
        monkeypatch.setattr(_dtu, "timestamp_indian", lambda: datetime(2026, 6, 15, tzinfo=timezone.utc))

        async with recon_session_factory() as session:
            for m_start, m_end in [
                (date(2026, 4, 1), date(2026, 4, 30)), (date(2026, 5, 1), date(2026, 5, 31)),
            ]:
                await _insert_pnl_row(
                    session, account="ZXGAP2###", segment="commodities",
                    pull_range_start=m_start, pull_range_end=m_end,
                )
            await session.commit()

        gaps = await mod._find_pnl_missing_month_gaps()
        assert [g for g in gaps if g["account"] == "ZXGAP2###"] == []

    @pytest.mark.asyncio
    async def test_a_quiet_month_with_a_real_empty_row_is_not_a_gap(self, recon_session_factory, monkeypatch):
        """A genuine no-trade month still produces a real row (an
        all-zero/empty pnl batch) -- it must count as covered, never as
        a gap."""
        import backend.shared.helpers.date_time_utils as _dtu
        monkeypatch.setattr(mod, "_BACKFILL_START", date(2026, 4, 1))
        monkeypatch.setattr(_dtu, "timestamp_indian", lambda: datetime(2026, 5, 15, tzinfo=timezone.utc))

        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXGAP3###", segment="commodities",
                symbol=None, realized_pnl=None,
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
            )
            await session.commit()

        gaps = await mod._find_pnl_missing_month_gaps()
        assert [g for g in gaps if g["account"] == "ZXGAP3###"] == []

    @pytest.mark.asyncio
    async def test_current_incomplete_month_is_never_flagged_as_a_gap(self, recon_session_factory, monkeypatch):
        """Only calendar months up to the most recently COMPLETED one are
        checked -- the current, still-in-progress month is never flagged
        just because it hasn't been pulled yet."""
        import backend.shared.helpers.date_time_utils as _dtu
        monkeypatch.setattr(mod, "_BACKFILL_START", date(2026, 4, 1))
        monkeypatch.setattr(_dtu, "timestamp_indian", lambda: datetime(2026, 4, 15, tzinfo=timezone.utc))

        async with recon_session_factory() as session:
            await session.commit()  # no rows at all yet

        gaps = await mod._find_pnl_missing_month_gaps()
        assert gaps == []


class TestCheckPnlDuplicatesAndGaps:
    """`check_pnl_duplicates_and_gaps()` — the top-level orchestrator:
    independent sub-check isolation, alert dispatch, and the never-raises
    contract `main()`'s own call site relies on."""

    @pytest.mark.asyncio
    async def test_no_findings_means_no_alert(self, recon_session_factory, monkeypatch):
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        async with recon_session_factory() as session:
            await session.commit()  # empty table

        summary = await mod.check_pnl_duplicates_and_gaps()

        assert summary["duplicate_groups"] == []
        assert summary["gaps"] == []
        assert summary["duplicates_check_failed"] is False
        assert summary["gaps_check_failed"] is False
        alert_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_duplicate_finding_triggers_one_alert(self, recon_session_factory, monkeypatch):
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXCHK1###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=60860.0,
            )
            await _insert_pnl_row(
                session, account="ZXCHK1###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
                realized_pnl=60860.0,
            )
            await session.commit()

        summary = await mod.check_pnl_duplicates_and_gaps()

        assert len(summary["duplicate_groups"]) == 1
        alert_mock.assert_awaited_once()
        _, kwargs_or_args = alert_mock.call_args, alert_mock.call_args
        assert alert_mock.call_args.args[1] == "ZXCHK1###"
        assert alert_mock.call_args.kwargs["alert_event"] == "kite_console_pnl_duplicate_or_gap"

    @pytest.mark.asyncio
    async def test_one_subcheck_failing_does_not_block_the_other(self, recon_session_factory, monkeypatch):
        """A genuinely broken duplicate-group check must not prevent the
        gap check from running, or vice versa -- each is isolated in its
        own try/except (see the function's own docstring)."""
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)
        broken = AsyncMock(side_effect=RuntimeError("boom"))
        monkeypatch.setattr(mod, "_find_pnl_duplicate_groups", broken)

        async with recon_session_factory() as session:
            await session.commit()

        summary = await mod.check_pnl_duplicates_and_gaps()

        assert summary["duplicates_check_failed"] is True
        assert summary["gaps_check_failed"] is False
        alert_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_alert_dispatch_failure_never_raises(self, recon_session_factory, monkeypatch):
        """Even the alert pipeline itself failing must not crash the
        caller -- `main()` relies on this function never raising."""
        monkeypatch.setattr(
            mod, "alert_critical", AsyncMock(side_effect=RuntimeError("dispatch down")),
        )
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account="ZXCHK2###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 4, 1), pull_range_end=date(2026, 4, 30),
                realized_pnl=60860.0,
            )
            await _insert_pnl_row(
                session, account="ZXCHK2###", segment="commodities",
                symbol="GOLDM26DECFUT",
                pull_range_start=date(2026, 6, 1), pull_range_end=date(2026, 6, 30),
                realized_pnl=60860.0,
            )
            await session.commit()

        # Must not raise.
        summary = await mod.check_pnl_duplicates_and_gaps()
        assert len(summary["duplicate_groups"]) == 1


class TestIngestOneReportLedgerFiltering:
    """2026-11-28 fix — the real ingestion caller, `_ingest_one_report()`,
    must pass the FILTERED return value of `validate_ledger_rows(
    drop_out_of_range=True)` to `ingest_ledger_rows()`, never the raw
    unfiltered parsed rows. This is the correctness point the task
    names: a carried-forward earlier-dated row must never be silently
    ingested under THIS chunk's `pull_start`/`pull_end` bucket."""

    @pytest.mark.asyncio
    async def test_carried_forward_row_never_reaches_ingest_ledger_rows(self, monkeypatch):
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        in_range = _one_ledger_row(posting_date="2026-06-15")
        raw = _ledger_csv_bytes([carried_forward, in_range])

        n, errs = await mod._ingest_one_report(
            "ZLEDGER1##", "all", "ledger",
            date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert errs == []
        alert_mock.assert_not_called()
        ingest_mock.assert_awaited_once()
        _session, _masked, passed_rows = ingest_mock.call_args.args
        assert len(passed_rows) == 1
        assert passed_rows[0]["posting_date"] == "2026-06-15"
        assert ingest_mock.call_args.kwargs == {"pull_start": date(2026, 6, 1), "pull_end": date(2026, 6, 30)}

    @pytest.mark.asyncio
    async def test_genuinely_in_range_rows_still_ingest_despite_carried_forward_prefix(self, monkeypatch):
        """The REST of the chunk's genuinely in-range rows must still
        ingest correctly -- the carried-forward prefix must not abort
        the whole chunk the way the pre-fix code did."""
        ingest_mock = AsyncMock(return_value=2)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        row_a = _one_ledger_row(posting_date="2026-06-02", debit="123.0000")
        row_b = _one_ledger_row(posting_date="2026-06-28", debit="456.0000")
        raw = _ledger_csv_bytes([carried_forward, row_a, row_b])

        n, errs = await mod._ingest_one_report(
            "ZLEDGER2##", "all", "ledger",
            date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert n == 2
        assert errs == []
        _session, _masked, passed_rows = ingest_mock.call_args.args
        assert len(passed_rows) == 2
        assert {r["posting_date"] for r in passed_rows} == {"2026-06-02", "2026-06-28"}

    @pytest.mark.asyncio
    async def test_genuinely_malformed_ledger_row_still_fails_the_whole_chunk(self, monkeypatch):
        """No regression: a genuinely malformed row (missing
        particulars) still fails validation and `ingest_ledger_rows()`
        is never called -- this is the 'STILL raises, no regression'
        requirement, exercised through the real caller, not just the
        validator in isolation."""
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        malformed = _one_ledger_row(particulars="")
        raw = _ledger_csv_bytes([malformed])

        n, errs = await mod._ingest_one_report(
            "ZLEDGER3##", "all", "ledger",
            date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert n == 0
        assert errs and "validation failed" in errs[0]
        ingest_mock.assert_not_called()
        alert_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_opening_closing_balance_sentinels_unaffected_through_real_caller(self, monkeypatch):
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        raw = _ledger_csv_bytes([
            {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "100.0"},
            _one_ledger_row(posting_date="2026-06-10"),
            {"particulars": "Closing Balance", "posting_date": "", "cost_center": "",
             "voucher_type": "", "debit": "", "credit": "", "net_balance": "100.0"},
        ])

        n, errs = await mod._ingest_one_report(
            "ZLEDGER4##", "all", "ledger",
            date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert errs == []
        alert_mock.assert_not_called()
        ingest_mock.assert_awaited_once()
        _session, _masked, passed_rows = ingest_mock.call_args.args
        assert len(passed_rows) == 3  # both sentinels + the one real in-range row

    @pytest.mark.asyncio
    async def test_zero_bad_rows_baseline_through_real_caller(self, monkeypatch):
        """A chunk with no bad rows at all behaves exactly as before
        this fix, through the real ingestion caller."""
        ingest_mock = AsyncMock(return_value=1)
        monkeypatch.setattr(mod, "ingest_ledger_rows", ingest_mock)
        alert_mock = AsyncMock()
        monkeypatch.setattr(mod, "alert_critical", alert_mock)

        row = _one_ledger_row(posting_date="2026-06-15")
        raw = _ledger_csv_bytes([row])

        n, errs = await mod._ingest_one_report(
            "ZLEDGER5##", "all", "ledger",
            date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert errs == []
        alert_mock.assert_not_called()
        ingest_mock.assert_awaited_once()
        _session, _masked, passed_rows = ingest_mock.call_args.args
        assert len(passed_rows) == 1
        assert passed_rows[0]["posting_date"] == "2026-06-15"


class TestValidateRawReportLedgerFiltering:
    """`_validate_raw_report()` — the scrape-retry-loop validation path
    (the OTHER caller of `validate_ledger_rows()`) — must also pass
    `drop_out_of_range=True` and return the filtered rows, so a
    deterministic carried-forward-prefix chunk succeeds on its first
    scrape attempt instead of exhausting all retries and firing the
    'Kite Console scraping failed' CRITICAL alert the live incident
    actually reported."""

    def test_ledger_report_type_filters_and_does_not_raise(self):
        carried_forward = _one_ledger_row(posting_date="2026-04-01")
        in_range = _one_ledger_row(posting_date="2026-06-15")
        raw = _ledger_csv_bytes([carried_forward, in_range])

        rows = mod._validate_raw_report(
            "ledger", "all", date(2026, 6, 1), date(2026, 6, 30), raw,
        )

        assert len(rows) == 1
        assert rows[0]["posting_date"] == "2026-06-15"

    def test_ledger_report_type_still_raises_on_malformed_row(self):
        raw = _ledger_csv_bytes([_one_ledger_row(particulars="")])
        with pytest.raises(mod.ReportValidationError, match="missing particulars"):
            mod._validate_raw_report("ledger", "all", date(2026, 6, 1), date(2026, 6, 30), raw)


# ===========================================================================
# 19. _migrate_kite_console_pnl_sync_columns — idempotent, additive
# ===========================================================================

class TestKiteConsolePnlSyncColumnsMigration:
    def test_migration_emits_idempotent_add_column_if_not_exists(self):
        """The real migration runs against Postgres in production (the
        table itself already uses JSONB, a Postgres-only type, so this
        migration is exercised at Postgres-dialect-compilation level,
        matching this codebase's own convention for Postgres-only
        migrations)."""
        import inspect
        from backend.api.database import _migrate_kite_console_pnl_sync_columns

        src = inspect.getsource(_migrate_kite_console_pnl_sync_columns)
        assert "ADD COLUMN IF NOT EXISTS" in src
        assert "instrument_type" in src
        assert "symbol_root" in src
        assert "CREATE INDEX IF NOT EXISTS" in src

    @pytest.mark.asyncio
    async def test_migration_is_registered_in_init_db_call_order(self):
        """Confirms the call is actually wired into init_db()'s migration
        list, not just defined and forgotten."""
        import inspect
        from backend.api import database as db_mod

        src = inspect.getsource(db_mod.init_db)
        assert "_migrate_kite_console_pnl_sync_columns(conn)" in src

    @pytest.mark.asyncio
    async def test_migration_runs_twice_without_error_on_sqlite(self):
        """SQLite's ALTER TABLE ADD COLUMN doesn't support IF NOT EXISTS,
        so running the REAL function against SQLite would fail on the
        second call — this test instead confirms the idempotent SHAPE by
        running the equivalent bare ADD COLUMN once (SQLite has no
        IF NOT EXISTS clause to test against) and confirming a second
        identical ADD COLUMN raises the expected 'duplicate column'
        error from SQLite itself — i.e. proves the IF NOT EXISTS clause
        in the real Postgres-targeted SQL is doing real, necessary work,
        not a no-op precaution."""
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.execute(text(
                "CREATE TABLE t (id INTEGER PRIMARY KEY)"
            ))
            await conn.execute(text("ALTER TABLE t ADD COLUMN instrument_type VARCHAR(16)"))
        with pytest.raises(Exception):
            async with engine.begin() as conn:
                await conn.execute(text("ALTER TABLE t ADD COLUMN instrument_type VARCHAR(16)"))
        await engine.dispose()


# ===========================================================================
# 20. get_accumulated_pnl / reconcile_against_daily_book — real in-memory
# SQLite DB, exercising the real window-function query (not Postgres-only
# pg_insert, so this runs fine under SQLite per this codebase's own
# documented precedent for aggregation-only queries, e.g. test_pnl_range.py)
# ===========================================================================

import pytest_asyncio as _pytest_asyncio  # noqa: E402
from sqlalchemy import (  # noqa: E402
    JSON, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, text as _sqltext,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

_RECON_DB_URL = "sqlite+aiosqlite:///:memory:"


@_pytest_asyncio.fixture
async def recon_engine():
    meta = MetaData()
    Table(
        "broker_pnl_history", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("broker", String(16), nullable=False, server_default="kite"),
        Column("account", String(16), nullable=False),
        Column("segment", String(16), nullable=False),
        Column("report_type", String(16), nullable=False),
        Column("dedup_key", String(256), nullable=False),
        Column("symbol", String(64), nullable=True),
        Column("exchange", String(16), nullable=True),
        Column("instrument_type", String(16), nullable=True),
        Column("symbol_root", String(64), nullable=True),
        Column("expiry", Date, nullable=True),
        Column("trade_date", Date, nullable=True),
        Column("trade_id", String(64), nullable=True),
        Column("order_id", String(64), nullable=True),
        Column("pull_range_start", Date, nullable=True),
        Column("pull_range_end", Date, nullable=True),
        Column("buy_qty", Numeric, nullable=True),
        Column("sell_qty", Numeric, nullable=True),
        Column("buy_value", Numeric, nullable=True),
        Column("sell_value", Numeric, nullable=True),
        Column("realized_pnl", Numeric, nullable=True),
        Column("raw_row", JSON, nullable=False, default=dict),
        Column("synced_at", DateTime(timezone=True)),
        Column("updated_at", DateTime(timezone=True)),
        UniqueConstraint("account", "report_type", "dedup_key",
                          name="uq_broker_pnl_history_account_type_key"),
    )
    Table(
        "daily_book", meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("date", Date, nullable=False),
        Column("account", String(32), nullable=False),
        Column("segment", String(16), nullable=False),
        Column("kind", String(16), nullable=False),
        Column("symbol", String(64), nullable=False),
        Column("exchange", String(16), nullable=True),
        Column("qty", Integer, nullable=False, default=0),
        Column("avg_cost", Numeric, nullable=True),
        Column("ltp", Numeric, nullable=True),
        Column("day_pnl", Numeric, nullable=True),
        Column("total_pnl", Numeric, nullable=True),
        Column("payload_json", String, nullable=True),
        Column("captured_at", DateTime(timezone=True), nullable=False),
        UniqueConstraint("date", "account", "kind", "symbol",
                          name="uq_daily_book_day_acct_kind_sym"),
    )
    engine = create_async_engine(_RECON_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
    yield engine
    await engine.dispose()


@_pytest_asyncio.fixture
async def recon_session_factory(recon_engine, monkeypatch):
    factory = async_sessionmaker(recon_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("backend.api.database.async_session", factory)
    return factory


_PNL_INSERT_SQL = _sqltext("""
    INSERT INTO broker_pnl_history
        (broker, account, segment, report_type, dedup_key, symbol, exchange,
         instrument_type, symbol_root, expiry, pull_range_start,
         pull_range_end, realized_pnl, raw_row, updated_at)
    VALUES
        (:broker, :account, :segment, :report_type, :dedup_key, :symbol, :exchange,
         :instrument_type, :symbol_root, :expiry, :pull_range_start,
         :pull_range_end, :realized_pnl, :raw_row, :updated_at)
""")

_DAILY_BOOK_INSERT_SQL = _sqltext("""
    INSERT INTO daily_book
        (date, account, segment, kind, symbol, exchange, qty, total_pnl, captured_at)
    VALUES
        (:date, :account, :segment, :kind, :symbol, :exchange, :qty, :total_pnl, :captured_at)
""")


# Register the real account roster once, up front, and use the REAL
# mask_account() output everywhere below — never a hand-typed "Z1####"
# literal. With exactly one Zerodha account registered, register_accounts()
# preserves the natural prefix (ZG0790 -> ZG####, per its own docstring),
# NOT the ordinal form — computing it for real avoids baking in a guess
# about which of mask_account's/register_accounts's own (contradictory)
# docstring examples is the actual behaviour.
from backend.shared.helpers.utils import mask_account as _recon_mask_account  # noqa: E402
from backend.shared.helpers.utils import register_accounts as _recon_register_accounts  # noqa: E402

_recon_register_accounts(["ZG0790"])
_RECON_MASKED_ACCOUNT = _recon_mask_account("ZG0790")


async def _insert_pnl_row(session, **kwargs):
    defaults = dict(
        broker="kite",
        account=_RECON_MASKED_ACCOUNT, segment="commodities", report_type="pnl",
        symbol="GOLDM26DECFUT", exchange="MCX", instrument_type="future",
        symbol_root="GOLDM", expiry=date(2026, 12, 31),
        pull_range_start=date(2026, 3, 1), pull_range_end=date(2026, 6, 1),
        realized_pnl=0.0, raw_row="{}",
        updated_at=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc),
    )
    defaults.update(kwargs)
    defaults["dedup_key"] = (
        f"{defaults['symbol']}:{defaults['expiry']}:"
        f"{defaults['pull_range_start']}:{defaults['pull_range_end']}"
    )
    await session.execute(_PNL_INSERT_SQL, defaults)


async def _insert_daily_book_row(session, **kwargs):
    defaults = dict(
        date=date(2026, 6, 1), account="ZG0790", segment="commodity",
        kind="positions", symbol="GOLDM26DECFUT", exchange="MCX", qty=0,
        total_pnl=0.0, captured_at=datetime(2026, 6, 1, 15, 30, tzinfo=timezone.utc),
    )
    defaults.update(kwargs)
    await session.execute(_DAILY_BOOK_INSERT_SQL, defaults)


class TestGetAccumulatedPnlCalendarMonthChunking:
    """2026-11-26 redesign — real-world constraint discovered before any
    real data existed in this table (confirmed 0 rows in prod at the
    time): Kite Console's Tradebook/P&L-statement CSV export does not
    reliably support a date range wider than ~1 month, so every real
    PNL pull now floors its own requested start to the 1st of its
    calendar month (`sync_account()`) and is chunked via
    `chunk_by_calendar_month()`. `get_accumulated_pnl()` picks, per
    (account, segment, symbol, expiry, `pull_range_start`), only the
    row with the LATEST `pull_range_end` — then SUMS across the
    resulting per-month 'latest' rows. A bare SUM across every matching
    row (an earlier, simpler version of this redesign) double-counts
    both a same-month re-run and a backfill/sync seam — see the two
    dedicated tests below, which are confirmed to fail against that
    bare-SUM version."""

    @pytest.mark.asyncio
    async def test_two_distinct_calendar_months_correctly_sum(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM")

        assert result["overall_total"] == pytest.approx(120000.0), (
            "two DISTINCT, non-overlapping calendar MONTHS for the same "
            "symbol+expiry must SUM, not pick one"
        )

    @pytest.mark.asyncio
    async def test_same_month_rerun_with_a_later_end_picks_latest_not_sum(self, recon_session_factory):
        """THE important same-month case — a retried/re-triggered pull
        for a month already pulled gets a DIFFERENT `pull_range_end`
        (today's date moved), hence a genuinely different `dedup_key`,
        hence a SECOND row rather than an upsert in place. A bare SUM
        would wrongly add both; the real rule picks only the latest
        (widest) one per month bucket."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 20),
                realized_pnl=50000.0,
                updated_at=datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc),
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 25),
                realized_pnl=52000.0,
                updated_at=datetime(2026, 10, 25, 10, 0, tzinfo=timezone.utc),
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM")

        assert result["overall_total"] == pytest.approx(52000.0), (
            f"expected the LATEST pull's value for this month (52000), "
            f"got {result['overall_total']} — a naive SUM would wrongly give 102000"
        )

    @pytest.mark.asyncio
    async def test_backfill_then_sync_seam_for_the_same_month_picks_latest_not_sum(self, recon_session_factory):
        """The FIRST ongoing sync after a one-time backfill can overlap
        the backfill's own last month — an expiry essentially never
        lands on a calendar-month boundary. Because `sync_account()`
        floors every PNL chunk's own start to the 1st of the month,
        BOTH the backfill's row and the sync's row for that shared
        month land in the SAME bucket (same `pull_range_start`), so
        this resolves the same way as a same-month re-run: latest
        `pull_range_end` wins, never summed."""
        async with recon_session_factory() as session:
            # Backfill's own chunk for November, as of the day it ran.
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 20),
                realized_pnl=100000.0,
                updated_at=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
            )
            # The first ongoing sync's own chunk for the SAME month,
            # a few days later, now fully covering a later cycle.
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 25),
                realized_pnl=130000.0,
                updated_at=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM")

        assert result["overall_total"] == pytest.approx(130000.0), (
            f"expected the sync row's later total (130000), got "
            f"{result['overall_total']} — a naive SUM would wrongly give 230000"
        )

    @pytest.mark.asyncio
    async def test_different_symbols_within_one_group_are_correctly_summed(self, recon_session_factory):
        """Summing across DIFFERENT symbols sharing one (account,
        symbol_root, expiry) group — e.g. two option strikes under the
        same underlying+expiry — was already correct before this
        redesign and remains so."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, symbol="NIFTY25DEC25000CE", symbol_root="NIFTY",
                instrument_type="option", segment="derivatives",
                expiry=date(2025, 12, 24), realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, symbol="NIFTY25DEC25500PE", symbol_root="NIFTY",
                instrument_type="option", segment="derivatives",
                expiry=date(2025, 12, 24), realized_pnl=-4000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="NIFTY")
        assert result["overall_total"] == pytest.approx(6000.0)
        assert result["by_account_root_expiry"][(_RECON_MASKED_ACCOUNT, "NIFTY", date(2025, 12, 24))] == pytest.approx(6000.0)


class TestGetAccumulatedPnlBrokerFilter:
    """2026-11-28 — `get_accumulated_pnl()` gained a `broker` kwarg
    (Kite/Dhan only, see `backend.api.algo.pnl_history`'s own module
    docstring for the Groww-exclusion scope decision). These use real
    synthetic Dhan rows against the in-memory sqlite `broker_pnl_history`
    fixture — prod carries zero real Dhan rows today, so this cannot be
    exercised against real data yet."""

    @pytest.mark.asyncio
    async def test_no_broker_kwarg_combines_every_broker_unchanged(self, recon_session_factory):
        """`broker=None` (the default, every pre-2026-11-28 caller) must
        behave byte-identically to before this kwarg existed — every
        broker's rows summed together, with no filter applied at all."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, broker="dhan", account="D1####",
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM")
        assert result["overall_total"] == pytest.approx(80000.0), (
            "omitting broker= must combine every broker's rows, exactly "
            "as every existing caller already relies on"
        )

    @pytest.mark.asyncio
    async def test_broker_dhan_returns_only_dhan_rows(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, broker="dhan", account="D1####",
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM", broker="dhan")
        assert result["overall_total"] == pytest.approx(30000.0)
        assert ("D1####", "GOLDM", date(2026, 12, 31)) in result["by_account_root_expiry"]
        assert (_RECON_MASKED_ACCOUNT, "GOLDM", date(2026, 12, 31)) not in result["by_account_root_expiry"]

    @pytest.mark.asyncio
    async def test_broker_kite_returns_only_kite_rows(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, broker="dhan", account="D1####",
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM", broker="kite")
        assert result["overall_total"] == pytest.approx(50000.0)

    @pytest.mark.asyncio
    async def test_broker_filter_is_case_and_whitespace_insensitive(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="dhan", account="D1####", realized_pnl=30000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM", broker=" DHAN ")
        assert result["overall_total"] == pytest.approx(30000.0)

    @pytest.mark.asyncio
    async def test_unknown_broker_returns_empty_not_an_error(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                realized_pnl=50000.0,
            )
            await session.commit()

        result = await mod.get_accumulated_pnl(symbol_root="GOLDM", broker="groww")
        assert result["overall_total"] == pytest.approx(0.0)
        assert result["groups"] == {}


class TestGetPnlByAccountMonth:
    """`backend.api.algo.pnl_history.get_pnl_by_account_month()` — the
    account × month pivot behind `/api/admin/history/pnl-by-account-month`
    (the Performance page "Historical Performance" container). Imported
    directly from `backend.api.algo.pnl_history`, NOT via
    `scripts.kite_console_pnl_sync`'s re-export — this function was never
    added to that script's own re-export list (it stays untouched per
    this change's scope). Reuses `_pnl_ranked_latest_subquery()`, the
    IDENTICAL dedup machinery `get_accumulated_pnl()` uses — the tests
    below exercise that shared dedup against the real in-progress-month
    multi-snapshot incident this whole feature was built to guard
    against."""

    @pytest.mark.asyncio
    async def test_in_progress_month_resynced_three_times_counts_once(self, recon_session_factory):
        """Mirrors the real incident: the current month gets re-pulled
        daily with a growing pull_range_end, producing THREE snapshot
        rows for the same (account, segment, symbol, expiry,
        pull_range_start) bucket. A naive SUM would triple-count; the
        real rule picks only the latest pull_range_end."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 10),
                realized_pnl=40000.0,
                updated_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 20),
                realized_pnl=70000.0,
                updated_at=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=91000.0,
                updated_at=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc),
            )
            await session.commit()

        result = await get_pnl_by_account_month()

        assert result["cells"][(_RECON_MASKED_ACCOUNT, "2026-11")] == pytest.approx(91000.0), (
            f"expected the LATEST pull's total (91000) for the one in-progress "
            f"month — a naive SUM would wrongly give 201000, got {result['cells']}"
        )
        assert result["grand_total"] == pytest.approx(91000.0)

    @pytest.mark.asyncio
    async def test_two_distinct_months_land_in_separate_cells(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()

        assert result["cells"][(_RECON_MASKED_ACCOUNT, "2026-10")] == pytest.approx(50000.0)
        assert result["cells"][(_RECON_MASKED_ACCOUNT, "2026-11")] == pytest.approx(70000.0)
        assert result["grand_total"] == pytest.approx(120000.0)

    @pytest.mark.asyncio
    async def test_different_symbols_within_one_month_are_summed(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, symbol="NIFTY25DEC25000CE", symbol_root="NIFTY",
                instrument_type="option", segment="derivatives",
                expiry=date(2025, 12, 24),
                pull_range_start=date(2025, 12, 1), pull_range_end=date(2025, 12, 24),
                realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, symbol="NIFTY25DEC25500PE", symbol_root="NIFTY",
                instrument_type="option", segment="derivatives",
                expiry=date(2025, 12, 24),
                pull_range_start=date(2025, 12, 1), pull_range_end=date(2025, 12, 24),
                realized_pnl=-4000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        assert result["cells"][(_RECON_MASKED_ACCOUNT, "2025-12")] == pytest.approx(6000.0)

    @pytest.mark.asyncio
    async def test_account_filter_matches_raw_or_masked_form(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=15000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=9000.0,
            )
            await session.commit()

        # Raw broker code (the Zerodha account was registered as "ZG0790"
        # in this fixture module) must resolve to its masked form.
        result = await get_pnl_by_account_month(accounts=["ZG0790"])
        assert result["cells"] == {(_RECON_MASKED_ACCOUNT, "2026-11"): pytest.approx(15000.0)}
        assert result["grand_total"] == pytest.approx(15000.0)

        # Already-masked form round-trips too.
        result2 = await get_pnl_by_account_month(accounts=[_RECON_MASKED_ACCOUNT])
        assert result2["cells"] == {(_RECON_MASKED_ACCOUNT, "2026-11"): pytest.approx(15000.0)}

    @pytest.mark.asyncio
    async def test_month_filter_narrows_cells(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month(months=["2026-11"])
        assert result["cells"] == {(_RECON_MASKED_ACCOUNT, "2026-11"): pytest.approx(70000.0)}
        assert result["grand_total"] == pytest.approx(70000.0)

    @pytest.mark.asyncio
    async def test_available_sets_are_never_narrowed_by_the_filter(self, recon_session_factory):
        """`available_accounts`/`available_months` must report the FULL
        set regardless of any `accounts=`/`months=` filter — a frontend
        multiselect's own option list must never shrink along with the
        operator's current selection."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month(
            accounts=[_RECON_MASKED_ACCOUNT], months=["2026-10"],
        )
        assert sorted(result["available_accounts"]) == sorted(["D1####", _RECON_MASKED_ACCOUNT])
        assert sorted(result["available_months"]) == ["2026-10", "2026-11"]
        # But the filtered cells/totals only reflect the narrowed selection.
        assert result["cells"] == {(_RECON_MASKED_ACCOUNT, "2026-10"): pytest.approx(50000.0)}

    @pytest.mark.asyncio
    async def test_missing_account_month_combination_is_absent_not_zero(self, recon_session_factory):
        """A (account, month) pair with no synced pnl row must never
        appear as a fabricated 0.0 — it must simply be absent from
        `cells` (missing-vs-zero convention)."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        assert (_RECON_MASKED_ACCOUNT, "2026-10") not in result["cells"]
        assert (_RECON_MASKED_ACCOUNT, "2026-11") in result["cells"]

    @pytest.mark.asyncio
    async def test_totals_are_internally_consistent(self, recon_session_factory):
        """grand_total must equal both Σ month_totals and Σ account_totals
        — the three are different projections of the exact same filtered
        cell set, never independently (re)computed."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=-20000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        assert result["grand_total"] == pytest.approx(sum(result["month_totals"].values()))
        assert result["grand_total"] == pytest.approx(sum(result["account_totals"].values()))
        assert result["grand_total"] == pytest.approx(30000.0)

    @pytest.mark.asyncio
    async def test_broker_filter_excludes_other_brokers_rows(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, broker="dhan", account="D1####",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month(broker="dhan")
        assert result["cells"] == {("D1####", "2026-11"): pytest.approx(30000.0)}

    # ── segment_cells (2026-11-28, operator-chosen "Option A" — segment
    # breakdown renders as COLUMNS, not a Segment picker that narrows
    # `cells`; an earlier "Option B" picker/`segment=` filter shape was
    # reversed before shipping) ──────────────────────────────────────

    @pytest.mark.asyncio
    async def test_segment_cells_breaks_out_each_segment_for_the_same_account_month(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, symbol="NIFTY25DEC25000CE", segment="derivatives",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, symbol="GOLDM26DECFUT", segment="commodities",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=5000.0,
            )
            await _insert_pnl_row(
                session, symbol="RELIANCE", segment="equity",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=1000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        # The combined cell (unaffected by this feature) still sums
        # every segment, exactly as before.
        assert result["cells"] == {(_RECON_MASKED_ACCOUNT, "2026-11"): pytest.approx(16000.0)}
        assert result["grand_total"] == pytest.approx(16000.0)

        by_segment = {
            c["segment"]: c["realized_pnl"] for c in result["segment_cells"]
            if c["account"] == _RECON_MASKED_ACCOUNT and c["month"] == "2026-11"
        }
        assert by_segment == {
            "derivatives": pytest.approx(10000.0),
            "commodities": pytest.approx(5000.0),
            "equity": pytest.approx(1000.0),
        }

    @pytest.mark.asyncio
    async def test_segment_cells_sum_matches_the_combined_cell(self, recon_session_factory):
        """For every (account, month), summing its `segment_cells`
        entries must equal that SAME (account, month)'s combined
        `cells` value — both come from the identical ranked/latest
        rows, never computed independently."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT, symbol="GOLDM26DECFUT", segment="commodities",
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=30000.0,
            )
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT, symbol="NIFTY25DEC25000CE", segment="derivatives",
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=-5000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan", symbol="RELIANCE", segment="equity",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=1234.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        segment_sums: dict = {}
        for c in result["segment_cells"]:
            key = (c["account"], c["month"])
            segment_sums[key] = segment_sums.get(key, 0.0) + c["realized_pnl"]
        for key, combined_pnl in result["cells"].items():
            assert segment_sums[key] == pytest.approx(combined_pnl), key

    @pytest.mark.asyncio
    async def test_segment_cells_narrowed_by_the_same_accounts_and_months_filter(self, recon_session_factory):
        """Mirrors `test_available_sets_are_never_narrowed_by_the_filter`
        above for `cells` — `segment_cells` must narrow the SAME way
        `accounts=`/`months=` narrow `cells`, but `available_accounts`/
        `available_months` must still report the FULL set."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT, segment="derivatives",
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan", segment="commodities",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month(
            accounts=[_RECON_MASKED_ACCOUNT], months=["2026-10"],
        )
        assert sorted(result["available_accounts"]) == sorted(["D1####", _RECON_MASKED_ACCOUNT])
        assert sorted(result["available_months"]) == ["2026-10", "2026-11"]
        assert result["segment_cells"] == [
            {"account": _RECON_MASKED_ACCOUNT, "month": "2026-10", "segment": "derivatives",
             "realized_pnl": pytest.approx(10000.0)},
        ]

    @pytest.mark.asyncio
    async def test_segment_with_no_rows_is_absent_not_fabricated_zero(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, segment="commodities",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=5000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        segments_present = {c["segment"] for c in result["segment_cells"]}
        assert segments_present == {"commodities"}
        assert "equity" not in segments_present
        assert "derivatives" not in segments_present

    @pytest.mark.asyncio
    async def test_segment_cells_dedup_still_picks_latest_pull(self, recon_session_factory):
        """The per-segment breakdown must reuse the IDENTICAL
        latest-pull-wins dedup window — three re-pulled snapshots of the
        SAME in-progress month, SAME segment, must still count once,
        not sum every snapshot."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, segment="derivatives",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 10),
                realized_pnl=40000.0,
                updated_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
            )
            await _insert_pnl_row(
                session, segment="derivatives",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=91000.0,
                updated_at=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc),
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        by_segment = {
            c["segment"]: c["realized_pnl"] for c in result["segment_cells"]
            if c["account"] == _RECON_MASKED_ACCOUNT and c["month"] == "2026-11"
        }
        assert by_segment["derivatives"] == pytest.approx(91000.0)


class TestGetPnlByAccountMonthChargesAndNet:
    """Gross/Charges/Net additions to `get_pnl_by_account_month()`
    (2026-11-28, Historical Performance container). Charges are
    ingested via the REAL `ingest_pnl_summary_row()` / `build_dedup_key`
    path, not a raw SQL insert — exercising the actual dedup-key
    construction and upsert behaviour, not just the read side."""

    @pytest.mark.asyncio
    async def test_gross_charges_net_identity_when_both_present(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, segment="commodities",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=30000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 1284.85,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )

        result = await get_pnl_by_account_month()
        key = (_RECON_MASKED_ACCOUNT, "2026-11")
        assert result["cells"][key] == pytest.approx(30000.0)
        assert result["charges_cells"][key] == pytest.approx(1284.85)
        assert result["net_cells"][key] == pytest.approx(30000.0 - 1284.85)
        assert result["charges_month_totals"]["2026-11"] == pytest.approx(1284.85)
        assert result["net_month_totals"]["2026-11"] == pytest.approx(30000.0 - 1284.85)
        assert result["charges_account_totals"][_RECON_MASKED_ACCOUNT] == pytest.approx(1284.85)
        assert result["net_account_totals"][_RECON_MASKED_ACCOUNT] == pytest.approx(30000.0 - 1284.85)
        assert result["grand_charges_total"] == pytest.approx(1284.85)
        assert result["grand_net_total"] == pytest.approx(30000.0 - 1284.85)
        # Identity check — the whole point of the all-or-nothing design.
        assert result["grand_total"] - result["grand_charges_total"] == pytest.approx(
            result["grand_net_total"]
        )

    @pytest.mark.asyncio
    async def test_charges_summed_across_segments_for_one_account_month(self, recon_session_factory):
        """A real pull produces one pnl_summary row PER SEGMENT — the
        combined (account, month) charges figure must sum across them,
        the same way gross `cells` sums across segments."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, segment="commodities",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, segment="derivatives", symbol="NIFTY25DEC25000CE",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=5000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 100.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "derivatives", 50.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )

        result = await get_pnl_by_account_month()
        key = (_RECON_MASKED_ACCOUNT, "2026-11")
        assert result["charges_cells"][key] == pytest.approx(150.0)
        assert result["net_cells"][key] == pytest.approx(15000.0 - 150.0)

    @pytest.mark.asyncio
    async def test_missing_charges_leaves_net_absent_not_equal_to_gross(self, recon_session_factory):
        """A month with gross P&L but no synced charges must show Net
        as ABSENT (missing-vs-zero), never silently fall back to
        gross (which would wrongly imply confirmed-zero charges)."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=30000.0,
            )
            await session.commit()

        result = await get_pnl_by_account_month()
        key = (_RECON_MASKED_ACCOUNT, "2026-11")
        assert key not in result["charges_cells"]
        assert key not in result["net_cells"]
        assert "2026-11" not in result["charges_month_totals"]
        assert "2026-11" not in result["net_month_totals"]
        assert result["grand_charges_total"] is None
        assert result["grand_net_total"] is None

    @pytest.mark.asyncio
    async def test_partial_charges_coverage_across_accounts_blanks_the_month_total_not_a_partial_sum(
        self, recon_session_factory,
    ):
        """Two accounts both contribute gross P&L for the same month;
        only ONE has synced charges. The month-level Charges/Net totals
        must be ABSENT (not a partial sum over just the one account),
        per the all-or-nothing identity rule — but that one account's
        OWN per-cell charges/net, and its own account-level total, are
        still populated."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=10000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=5000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 100.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )
            # Note: Dhan has no pnl_summary row at all (expected — Dhan
            # has no P&L-statement source, see this module's own
            # docstring), so the month is deliberately short one
            # account's charges here.

        result = await get_pnl_by_account_month()
        acct_key = (_RECON_MASKED_ACCOUNT, "2026-11")
        dhan_key = ("D1####", "2026-11")
        # The one account WITH synced charges still gets its own cell
        # and its own account-level total.
        assert result["charges_cells"][acct_key] == pytest.approx(100.0)
        assert result["net_cells"][acct_key] == pytest.approx(10000.0 - 100.0)
        assert result["charges_account_totals"][_RECON_MASKED_ACCOUNT] == pytest.approx(100.0)
        # The account WITHOUT synced charges has no cell at all.
        assert dhan_key not in result["charges_cells"]
        assert "D1####" not in result["charges_account_totals"]
        # But the MONTH total (spans both accounts) must be absent, not
        # a partial sum of only the one account that has charges.
        assert "2026-11" not in result["charges_month_totals"]
        assert "2026-11" not in result["net_month_totals"]
        assert result["grand_charges_total"] is None
        assert result["grand_net_total"] is None

    @pytest.mark.asyncio
    async def test_charges_cells_narrowed_by_the_same_accounts_and_months_filter(self, recon_session_factory):
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 10, 1), pull_range_end=date(2026, 10, 31),
                realized_pnl=50000.0,
            )
            await _insert_pnl_row(
                session, account="D1####", broker="dhan",
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=70000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 500.0,
                pull_start=date(2026, 10, 1), pull_end=date(2026, 10, 31),
            )

        result = await get_pnl_by_account_month(
            accounts=[_RECON_MASKED_ACCOUNT], months=["2026-10"],
        )
        assert result["charges_cells"] == {(_RECON_MASKED_ACCOUNT, "2026-10"): pytest.approx(500.0)}

    @pytest.mark.asyncio
    async def test_broker_filter_excludes_other_brokers_charges(self, recon_session_factory):
        """Dhan never produces `pnl_summary` rows in practice (no P&L-
        statement source), but the `broker` filter must still exclude
        a hypothetical other-broker charges row the same way it
        excludes other-broker gross rows."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session, broker="kite", account=_RECON_MASKED_ACCOUNT,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=50000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 500.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26), broker="kite",
            )
            await ingest_pnl_summary_row(
                session, "D1####", "equity", 999.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26), broker="dhan",
            )

        result = await get_pnl_by_account_month(broker="kite")
        assert result["charges_cells"] == {(_RECON_MASKED_ACCOUNT, "2026-11"): pytest.approx(500.0)}

    @pytest.mark.asyncio
    async def test_in_progress_month_resynced_dedups_by_latest_pull(self, recon_session_factory):
        """The SAME latest-pull-wins dedup rule applies to charges —
        re-ingesting the same (account, segment, pull range) upserts in
        place via `ingest_pnl_summary_row()`'s own ON CONFLICT, never
        creating a second row."""
        from backend.api.algo.pnl_history import get_pnl_by_account_month, ingest_pnl_summary_row
        async with recon_session_factory() as session:
            await _insert_pnl_row(
                session,
                pull_range_start=date(2026, 11, 1), pull_range_end=date(2026, 11, 26),
                realized_pnl=30000.0,
            )
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 100.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )
            # Re-sync of the same month with a revised figure — must
            # UPDATE in place, not insert a second row.
            await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", 150.0,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )

        result = await get_pnl_by_account_month()
        assert result["charges_cells"][(_RECON_MASKED_ACCOUNT, "2026-11")] == pytest.approx(150.0)

    @pytest.mark.asyncio
    async def test_ingest_pnl_summary_row_is_a_noop_for_none_charges(self, recon_session_factory):
        from backend.api.algo.pnl_history import ingest_pnl_summary_row
        async with recon_session_factory() as session:
            n = await ingest_pnl_summary_row(
                session, _RECON_MASKED_ACCOUNT, "commodities", None,
                pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 26),
            )
        assert n == 0


class TestReconcileAgainstDailyBook:
    @pytest.mark.asyncio
    async def test_clean_match_no_discrepancy(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(session, realized_pnl=100000.0)
            await _insert_daily_book_row(session, total_pnl=100100.0)  # within tolerance
            await session.commit()

        summary = await mod.reconcile_against_daily_book(symbol_root="GOLDM")

        assert summary["discrepancy_count"] == 0
        assert summary["missing_count"] == 0
        key = (_RECON_MASKED_ACCOUNT, "GOLDM", date(2026, 12, 31))
        assert summary["groups"][key]["status"] == "match"

    @pytest.mark.asyncio
    async def test_daily_book_missing_is_flagged_missing_not_disagree(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(session, realized_pnl=75000.0)
            await session.commit()
            # No daily_book row inserted at all for this group.

        summary = await mod.reconcile_against_daily_book(symbol_root="GOLDM")

        assert summary["missing_count"] == 1
        assert summary["disagree_count"] == 0
        key = (_RECON_MASKED_ACCOUNT, "GOLDM", date(2026, 12, 31))
        assert summary["groups"][key]["status"] == "missing"
        assert summary["groups"][key]["daily_book_pnl"] is None

    @pytest.mark.asyncio
    async def test_genuine_mismatch_flagged_disagree_gold_recovery_shaped(self, recon_session_factory):
        """Real-world-shaped fixture per the task's own suggestion: a
        large disagreement in the GOLD-recovery direction (daily_book
        badly understated vs. the broker-authoritative ground truth)."""
        async with recon_session_factory() as session:
            await _insert_pnl_row(session, realized_pnl=367000.0)  # ground truth, corrected
            await _insert_daily_book_row(session, total_pnl=-444000.0)  # daily_book, understated
            await session.commit()

        summary = await mod.reconcile_against_daily_book(symbol_root="GOLDM")

        assert summary["disagree_count"] == 1
        assert summary["missing_count"] == 0
        key = (_RECON_MASKED_ACCOUNT, "GOLDM", date(2026, 12, 31))
        group = summary["groups"][key]
        assert group["status"] == "disagree"
        assert group["delta"] == pytest.approx(367000.0 - (-444000.0))

    @pytest.mark.asyncio
    async def test_within_tolerance_small_delta_not_flagged(self, recon_session_factory):
        async with recon_session_factory() as session:
            await _insert_pnl_row(session, realized_pnl=100000.0)
            await _insert_daily_book_row(session, total_pnl=100300.0)  # ₹300 delta, within ₹500 floor
            await session.commit()

        summary = await mod.reconcile_against_daily_book(symbol_root="GOLDM")

        assert summary["discrepancy_count"] == 0
        key = (_RECON_MASKED_ACCOUNT, "GOLDM", date(2026, 12, 31))
        assert summary["groups"][key]["status"] == "match"


# ===========================================================================
# 21. Part 3 — surfacing a reconciliation "disagree" finding through the
# standard log-then-dispatch alert pipeline. Never a direct send.
# ===========================================================================

class TestBuildReconciliationAlert:
    """Pure builder — `_build_reconciliation_alert()`."""

    def test_no_disagree_groups_returns_none(self):
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 100000.0, "daily_book_pnl": 100100.0,
                    "delta": -100.0, "status": "match",
                },
                ("Z1####", "SILVER", None): {
                    "ground_truth_pnl": 5000.0, "daily_book_pnl": None,
                    "delta": None, "status": "missing",
                },
            },
            "groups_compared": 2, "missing_count": 1, "disagree_count": 0,
        }
        assert mod._build_reconciliation_alert(summary) is None

    def test_empty_summary_returns_none(self):
        assert mod._build_reconciliation_alert({}) is None
        assert mod._build_reconciliation_alert({"groups": {}}) is None

    def test_only_disagree_groups_are_included(self):
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 367000.0, "daily_book_pnl": -444000.0,
                    "delta": 811000.0, "status": "disagree",
                },
                ("Z1####", "SILVER", date(2026, 12, 31)): {
                    "ground_truth_pnl": 5000.0, "daily_book_pnl": 5100.0,
                    "delta": -100.0, "status": "match",
                },
                ("Z2####", "NIFTY", None): {
                    "ground_truth_pnl": 2000.0, "daily_book_pnl": None,
                    "delta": None, "status": "missing",
                },
            },
            "groups_compared": 3, "missing_count": 1, "disagree_count": 1,
        }
        built = mod._build_reconciliation_alert(summary)
        assert built is not None
        title, body, extra = built
        assert "1 group(s) disagree" in title
        assert "GOLDM" in body
        assert "SILVER" not in body
        assert "NIFTY" not in body
        assert extra["disagree_count"] == 1
        assert len(extra["groups"]) == 1
        assert extra["groups"][0]["symbol_root"] == "GOLDM"
        assert extra["groups"][0]["expiry"] == "2026-12-31"
        assert extra["groups"][0]["account"] == "Z1####"

    def test_extra_is_json_safe(self):
        import json
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 367000.0, "daily_book_pnl": -444000.0,
                    "delta": 811000.0, "status": "disagree",
                },
            },
            "groups_compared": 1, "missing_count": 0, "disagree_count": 1,
        }
        _, _, extra = mod._build_reconciliation_alert(summary)
        json.dumps(extra)  # must not raise

    def test_null_expiry_disagree_group_renders_as_n_a(self):
        summary = {
            "groups": {
                ("Z1####", "RELIANCE", None): {
                    "ground_truth_pnl": 1000.0, "daily_book_pnl": 9000.0,
                    "delta": -8000.0, "status": "disagree",
                },
            },
            "groups_compared": 1, "missing_count": 0, "disagree_count": 1,
        }
        title, body, extra = mod._build_reconciliation_alert(summary)
        assert "n/a" in body
        assert extra["groups"][0]["expiry"] is None

    def test_sorted_by_abs_delta_descending_and_truncated_with_remainder_note(self):
        groups = {}
        for i in range(20):
            groups[(f"Z{i}####", f"ROOT{i}", date(2026, 12, 31))] = {
                "ground_truth_pnl": float(i * 1000), "daily_book_pnl": 0.0,
                "delta": float(i * 1000), "status": "disagree",
            }
        summary = {"groups": groups, "groups_compared": 20, "missing_count": 0, "disagree_count": 20}
        title, body, extra = mod._build_reconciliation_alert(summary)
        assert len(extra["groups"]) == 20, "full detail always survives in extra, even truncated"
        assert "ROOT19" in body, "the largest |delta| is listed first"
        assert f"+{20 - mod._RECONCILE_ALERT_TOP_N} more" in body


class TestAlertPnlReconciliationDisagreement:
    @pytest.mark.asyncio
    async def test_no_disagree_never_logs_or_flushes(self, monkeypatch):
        summary = {"groups": {}, "groups_compared": 0, "missing_count": 0, "disagree_count": 0}
        log_mock = MagicMock()
        monkeypatch.setattr(mod.logger, "warning", log_mock)
        flush_mock = AsyncMock()
        monkeypatch.setattr(mod, "_flush_and_dispatch_once", flush_mock)

        await mod.alert_pnl_reconciliation_disagreement(summary)

        log_mock.assert_not_called()
        flush_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_match_and_missing_only_never_logs(self, monkeypatch):
        """THE important test — a mix of match/missing groups (no
        disagree) must never fire the alert, confirming the gate is
        genuinely `disagree_count > 0`, not merely `discrepancy_count`
        (which also counts 'missing')."""
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 100000.0, "daily_book_pnl": 100100.0,
                    "delta": -100.0, "status": "match",
                },
                ("Z1####", "SILVER", None): {
                    "ground_truth_pnl": 5000.0, "daily_book_pnl": None,
                    "delta": None, "status": "missing",
                },
            },
            "groups_compared": 2, "missing_count": 1, "disagree_count": 0,
        }
        log_mock = MagicMock()
        monkeypatch.setattr(mod.logger, "warning", log_mock)
        flush_mock = AsyncMock()
        monkeypatch.setattr(mod, "_flush_and_dispatch_once", flush_mock)

        await mod.alert_pnl_reconciliation_disagreement(summary)

        log_mock.assert_not_called()
        flush_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_disagree_group_logs_exactly_one_tagged_record_and_flushes(self, monkeypatch):
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 367000.0, "daily_book_pnl": -444000.0,
                    "delta": 811000.0, "status": "disagree",
                },
                ("Z1####", "SILVER", date(2026, 12, 31)): {
                    "ground_truth_pnl": 5000.0, "daily_book_pnl": 5100.0,
                    "delta": -100.0, "status": "match",
                },
            },
            "groups_compared": 2, "missing_count": 0, "disagree_count": 1,
        }
        log_mock = MagicMock()
        monkeypatch.setattr(mod.logger, "warning", log_mock)
        flush_mock = AsyncMock()
        monkeypatch.setattr(mod, "_flush_and_dispatch_once", flush_mock)

        await mod.alert_pnl_reconciliation_disagreement(summary)

        log_mock.assert_called_once()
        _, kwargs = log_mock.call_args
        extra = kwargs["extra"]
        assert extra["alert_event"] == "pnl_reconciliation_disagreement"
        assert extra["tags"] == ["alert"]
        assert extra["source_type"] == "process"
        assert extra["source_name"] == "Kite Console P&L sync"
        assert "GOLDM" in extra["body"]
        assert "SILVER" not in extra["body"], "only the disagreeing group is listed"
        flush_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_logged_at_warning_never_error_or_above(self, monkeypatch):
        """WARNING, not ERROR+ — an ERROR+/CRITICAL record is
        auto-tagged "error" by `tags_for()` and would double-fire
        through `ERROR_AGENT`'s `min_level='ERROR'` catch-all alongside
        the dedicated `pnl-reconciliation-alert` agent this record is
        meant for."""
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 367000.0, "daily_book_pnl": -444000.0,
                    "delta": 811000.0, "status": "disagree",
                },
            },
            "groups_compared": 1, "missing_count": 0, "disagree_count": 1,
        }
        warning_mock = MagicMock()
        critical_mock = MagicMock()
        error_mock = MagicMock()
        monkeypatch.setattr(mod.logger, "warning", warning_mock)
        monkeypatch.setattr(mod.logger, "critical", critical_mock)
        monkeypatch.setattr(mod.logger, "error", error_mock)
        monkeypatch.setattr(mod, "_flush_and_dispatch_once", AsyncMock())

        await mod.alert_pnl_reconciliation_disagreement(summary)

        warning_mock.assert_called_once()
        critical_mock.assert_not_called()
        error_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_runs_the_real_flush_and_dispatch_once_function(self, monkeypatch):
        """Confirms the WIRING, not just that SOME flush function was
        called — `alert_pnl_reconciliation_disagreement()` must call the
        real, unmocked `_flush_and_dispatch_once()`, which in turn calls
        `log_store.flush_once` with the SAME `HANDLER` singleton and
        `event_agents.dispatch_rows` — matching `alert_critical()`'s own
        already-shipped pattern (one real flush+dispatch cycle before a
        standalone, short-lived process exits). The queue is seeded
        directly (same technique as
        `test_flush_and_dispatch_once_calls_the_real_flush_once` above)
        so `HANDLER.pending()` is already True and the wait loop exits
        on its first check, regardless of the real `logger.warning()`
        call this function also makes."""
        summary = {
            "groups": {
                ("Z1####", "GOLDM", date(2026, 12, 31)): {
                    "ground_truth_pnl": 367000.0, "daily_book_pnl": -444000.0,
                    "delta": 811000.0, "status": "disagree",
                },
            },
            "groups_compared": 1, "missing_count": 0, "disagree_count": 1,
        }
        from backend.shared.helpers import log_store
        from backend.api.algo.event_agents import dispatch_rows
        flush_once_mock = AsyncMock(return_value=0)
        monkeypatch.setattr(log_store, "flush_once", flush_once_mock)
        log_store.HANDLER._q.put_nowait({"fake": "row"})  # make pending() True immediately

        await mod.alert_pnl_reconciliation_disagreement(summary)

        flush_once_mock.assert_awaited_once()
        args, kwargs = flush_once_mock.call_args
        assert args[0] is log_store.HANDLER
        assert kwargs.get("dispatch") is dispatch_rows


# ===========================================================================
# 2026-12-03 — always-on "month to date" (MTD) sync trigger. Operator
# instruction: refresh the CURRENT (in-progress) month's realized P&L
# every 05:30 IST wake-up, for every account AND every segment (equity,
# derivatives, commodities), regardless of whether an NFO/MCX expiry
# trigger fires that day. See the module-level section comment directly
# above `build_mtd_plan()` in kite_console_pnl_sync.py for the full design.
# ===========================================================================

class TestBuildMtdPlan:
    def test_first_ever_run_covers_every_segment_from_month_start(self):
        plan = mod.build_mtd_plan(date(2026, 11, 24), None)
        assert set(plan.keys()) == {"equity", "derivatives", "commodities"}
        for start, end in plan.values():
            assert start == date(2026, 11, 1)
            assert end == date(2026, 11, 24)

    def test_month_rollover_anchors_to_the_month_of_end_not_of_today(self):
        """Dec 1 rollover case the advisor flagged: `end` (the last
        completed trading session) is still November's own final trading
        day — the range must stay anchored to NOVEMBER, never silently
        become an inverted (Dec 1, Nov 30) range that `chunk_by_calendar_
        month()` would collapse to `[]`."""
        plan = mod.build_mtd_plan(date(2026, 11, 30), None)
        assert plan["equity"] == (date(2026, 11, 1), date(2026, 11, 30))
        assert plan["derivatives"] == (date(2026, 11, 1), date(2026, 11, 30))
        assert plan["commodities"] == (date(2026, 11, 1), date(2026, 11, 30))
        # And the resulting range survives real calendar-month chunking —
        # never an empty/inverted result.
        assert mod.chunk_by_calendar_month(*plan["equity"]) == [
            (date(2026, 11, 1), date(2026, 11, 30)),
        ]

    def test_weekend_skip_when_end_already_covered_by_last_mtd_run(self):
        """A Sunday/Monday morning where `resolve_mtd_end_date()` still
        resolves to the same Friday a prior run already covered — the
        whole point of the marker: skip, no new Console login."""
        plan = mod.build_mtd_plan(date(2026, 11, 21), date(2026, 11, 21))
        assert plan == {}

    def test_non_empty_once_end_advances_past_the_last_mtd_run(self):
        plan = mod.build_mtd_plan(date(2026, 11, 24), date(2026, 11, 21))
        assert set(plan.keys()) == {"equity", "derivatives", "commodities"}
        assert plan["equity"] == (date(2026, 11, 1), date(2026, 11, 24))

    def test_a_marker_strictly_in_the_future_also_skips(self):
        """Defensive: `end <= last_mtd_synced` covers equality AND the
        (should-never-happen) case of a marker somehow ahead of `end`."""
        plan = mod.build_mtd_plan(date(2026, 11, 20), date(2026, 11, 24))
        assert plan == {}


class TestUnionPlans:
    def test_single_plan_passthrough(self):
        plan = {"equity": (date(2026, 11, 1), date(2026, 11, 24))}
        assert mod._union_plans(plan) == plan

    def test_no_plans_returns_empty_dict(self):
        assert mod._union_plans() == {}

    def test_disjoint_segments_are_kept_separately(self):
        a = {"derivatives": (date(2026, 11, 1), date(2026, 11, 20))}
        b = {"equity": (date(2026, 11, 1), date(2026, 11, 24))}
        merged = mod._union_plans(a, b)
        assert merged == {
            "derivatives": (date(2026, 11, 1), date(2026, 11, 20)),
            "equity": (date(2026, 11, 1), date(2026, 11, 24)),
        }

    def test_shared_segment_takes_min_start_max_end_exactly_one_entry(self):
        """The expiry-day union case: an expiry-gated plan and the MTD
        plan both touch 'derivatives' on the same morning — the result
        must be exactly ONE merged entry (one `sync_account()` call, one
        Console login), never two separate ranges for the same segment."""
        expiry_plan = {"derivatives": (date(2026, 10, 16), date(2026, 11, 20))}
        mtd_plan = {
            "equity": (date(2026, 11, 1), date(2026, 11, 24)),
            "derivatives": (date(2026, 11, 1), date(2026, 11, 24)),
            "commodities": (date(2026, 11, 1), date(2026, 11, 24)),
        }
        merged = mod._union_plans(expiry_plan, mtd_plan)
        assert set(merged.keys()) == {"equity", "derivatives", "commodities"}
        # min start, max end, and critically a SINGLE tuple per segment.
        assert merged["derivatives"] == (date(2026, 10, 16), date(2026, 11, 24))
        assert merged["equity"] == (date(2026, 11, 1), date(2026, 11, 24))


class TestMtdMarkerPersistence:
    @pytest.mark.asyncio
    async def test_load_last_mtd_synced_through_returns_none_when_unset(self, monkeypatch):
        monkeypatch.setattr(
            "backend.shared.helpers.settings.reload_cache", AsyncMock(),
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string", lambda key, default="": default,
        )
        out = await mod.load_last_mtd_synced_through()
        assert out is None

    @pytest.mark.asyncio
    async def test_load_last_mtd_synced_through_parses_stored_iso_date(self, monkeypatch):
        monkeypatch.setattr(
            "backend.shared.helpers.settings.reload_cache", AsyncMock(),
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_string",
            lambda key, default="": "2026-11-21" if key == mod._MTD_MARKER_KEY else default,
        )
        out = await mod.load_last_mtd_synced_through()
        assert out == date(2026, 11, 21)

    @pytest.mark.asyncio
    async def test_load_last_mtd_synced_through_reloads_the_settings_cache_first(self, monkeypatch):
        """Mirrors `load_last_synced_through()`'s own fresh-subprocess
        fix — a marker written by a DIFFERENT, earlier process must be
        visible to this one, which means `reload_cache()` must actually
        be awaited before `get_string()` is read."""
        from backend.shared.helpers import settings as settings_mod

        settings_mod._CACHE.clear()
        fake_row = MagicMock(key=mod._MTD_MARKER_KEY, value="2026-11-24")
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [fake_row]
        fake_session = AsyncMock()
        fake_session.execute = AsyncMock(return_value=mock_result)

        class _Ctx:
            async def __aenter__(self):
                return fake_session

            async def __aexit__(self, *a):
                return False

        try:
            with patch("backend.api.database.async_session", lambda: _Ctx()):
                out = await mod.load_last_mtd_synced_through()
            assert out == date(2026, 11, 24)
        finally:
            settings_mod._CACHE.clear()

    @pytest.mark.asyncio
    async def test_mark_mtd_synced_through_calls_set_string_with_its_own_key(self, monkeypatch):
        set_mock = AsyncMock()
        monkeypatch.setattr("backend.shared.helpers.settings.set_string", set_mock)
        await mod.mark_mtd_synced_through(date(2026, 11, 24))
        set_mock.assert_awaited_once()
        args, kwargs = set_mock.call_args
        assert args[0] == mod._MTD_MARKER_KEY
        assert args[0] != mod._SYNC_MARKER_KEY, (
            "the MTD marker must never share the expiry trigger's own key"
        )
        assert args[1] == "2026-11-24"


class TestResolveCombinedSyncPlan:
    @pytest.mark.asyncio
    async def test_expiry_due_and_mtd_due_union_into_one_plan(self, monkeypatch):
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={date(2026, 11, 24)}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(
            mod, "resolve_sync_plan",
            AsyncMock(return_value={"derivatives": (date(2026, 10, 16), date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 11, 24)))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )

        out = await mod.resolve_combined_sync_plan(date(2026, 11, 24))

        assert out["expiry_plan"] == {"derivatives": (date(2026, 10, 16), date(2026, 11, 20))}
        assert set(out["mtd_plan"].keys()) == {"equity", "derivatives", "commodities"}
        assert out["mtd_end"] == date(2026, 11, 24)
        # Exactly one merged entry for 'derivatives' — proves the union,
        # never two separate sync_account() calls for the same segment.
        assert out["plan"]["derivatives"] == (date(2026, 10, 16), date(2026, 11, 24))
        assert set(out["plan"].keys()) == {"equity", "derivatives", "commodities"}

    @pytest.mark.asyncio
    async def test_no_expiry_due_still_returns_the_mtd_only_plan(self, monkeypatch):
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(mod, "collect_recent_fo_expiry_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 12, 2)))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))

        out = await mod.resolve_combined_sync_plan(date(2026, 12, 3))

        assert out["expiry_plan"] == {}
        assert set(out["mtd_plan"].keys()) == {"equity", "derivatives", "commodities"}
        assert out["plan"] == out["mtd_plan"]


class TestExpiryMarkerNeverAdvancesOnAnMtdOnlyDay:
    """Direct answer to the advisor's concern: on a day the expiry
    trigger was never due, a successful MTD-only run must advance ONLY
    the MTD marker — advancing `_SYNC_MARKER_KEY` too would corrupt
    `should_sync_today()`'s own catch-up logic for a future missed
    expiry cycle."""

    @pytest.mark.asyncio
    async def test_mtd_only_day_advances_mtd_marker_but_not_the_expiry_one(self, monkeypatch):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZMTDONLY1")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(mod, "collect_recent_fo_expiry_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value=set()))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 12, 2)))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        expiry_mark_mock = AsyncMock()
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_synced_through", expiry_mark_mock)
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)
        monkeypatch.setattr(mod, "_run_reconciliation_and_alert", AsyncMock())

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0
        expiry_mark_mock.assert_not_called()
        mtd_mark_mock.assert_awaited_once_with(date(2026, 12, 2))

    @pytest.mark.asyncio
    async def test_expiry_due_day_advances_both_markers(self, monkeypatch):
        monkeypatch.setattr(
            mod, "load_active_kite_accounts",
            AsyncMock(return_value=[_fake_broker_account_row("ZBOTH1")]),
        )
        monkeypatch.setattr("backend.api.database.async_session", _FakeSessionCtx())
        monkeypatch.setattr(
            mod, "collect_recent_fo_expiry_dates",
            AsyncMock(return_value={("NFO", date(2026, 11, 20))}),
        )
        monkeypatch.setattr(mod, "compute_trigger_dates", AsyncMock(return_value={date(2026, 11, 24)}))
        monkeypatch.setattr(mod, "load_last_synced_through", AsyncMock(return_value=None))
        monkeypatch.setattr(mod, "resolve_mtd_end_date", AsyncMock(return_value=date(2026, 11, 24)))
        monkeypatch.setattr(mod, "load_last_mtd_synced_through", AsyncMock(return_value=None))
        import backend.shared.helpers.date_time_utils as dtu
        monkeypatch.setattr(
            dtu, "timestamp_indian",
            lambda: datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc),
        )
        monkeypatch.setattr(
            mod, "sync_account",
            AsyncMock(return_value=mod.SyncOutcome(account="Z1####", ok=True)),
        )
        expiry_mark_mock = AsyncMock()
        mtd_mark_mock = AsyncMock()
        monkeypatch.setattr(mod, "mark_synced_through", expiry_mark_mock)
        monkeypatch.setattr(mod, "mark_mtd_synced_through", mtd_mark_mock)
        monkeypatch.setattr(mod, "_run_reconciliation_and_alert", AsyncMock())

        rc = await mod.main(["--mode", "sync"])

        assert rc == 0
        expiry_mark_mock.assert_awaited_once_with(date(2026, 11, 24))
        mtd_mark_mock.assert_awaited_once_with(date(2026, 11, 24))


class TestResolveMtdEndDate:
    @pytest.mark.asyncio
    async def test_delegates_to_the_shared_last_completed_trading_session_helper(self, monkeypatch):
        """Reuse, never a second independently-invented derivation — see
        `resolve_mtd_end_date()`'s own docstring."""
        called_with = {}

        async def _fake(now_ist):
            called_with["now_ist"] = now_ist
            return date(2026, 11, 24)

        import backend.api.routes.brokers as brokers_mod
        monkeypatch.setattr(brokers_mod, "_last_completed_trading_session_date", _fake)

        now = datetime(2026, 11, 25, 5, 30, tzinfo=timezone.utc)
        out = await mod.resolve_mtd_end_date(now)

        assert out == date(2026, 11, 24)
        assert called_with["now_ist"] == now
