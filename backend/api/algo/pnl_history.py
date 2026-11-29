"""Broker-agnostic P&L/trade history row shaping + accumulation.

Extracted (2026-11-28) out of `scripts/kite_console_pnl_sync.py` so that
`scripts/dhan_pnl_sync.py` no longer has to import its shared row-building
and accumulation functions from the Kite-specific scraper script. This
module has NO Playwright, NO browser automation, and NO Kite-Console-page
scraping logic — it is pure row-shaping (`build_sync_row`/`build_dedup_key`)
plus the async DB upsert (`ingest_rows`) and the read-side accumulation
query (`get_accumulated_pnl`), all operating on the `BrokerPnlHistory`
table (renamed from `KiteConsolePnlSync`/`kite_console_pnl_sync` in the
same change — see that model's own docstring in `backend/api/models.py`
for the full table/row-shape design).

`scripts/kite_console_pnl_sync.py` imports every function below and
re-exports them under its own module namespace (`from
backend.api.algo.pnl_history import ...`), so every existing
`from scripts.kite_console_pnl_sync import build_sync_row` /
`ingest_rows` / `build_dedup_key` / `get_accumulated_pnl` call site, and
every existing `patch("scripts.kite_console_pnl_sync.<name>", ...)` test
mock, keeps working unchanged — Python binds a `from X import Y` name
into the IMPORTING module's own namespace, so a function living inside
`scripts/kite_console_pnl_sync.py`'s namespace (e.g. `build_ledger_sync_row`,
which stays there — it is ledger-specific and not part of this extraction)
can still call `build_sync_row`/`build_dedup_key` through a plain global
lookup exactly as before, because those names ARE present in that
module's globals too, just bound via import instead of `def`.

`scripts/dhan_pnl_sync.py` imports `ingest_rows` directly from THIS module
(not from `scripts.kite_console_pnl_sync`) — the one piece the audit that
led to this change called out specifically ("Dhan importing from Kite's
script"). It still imports the genuinely Kite-Console-scraper-specific
helpers (`alert_critical`, `alert_pnl_reconciliation_disagreement`,
`build_ledger_sync_row`, `chunk_by_calendar_month`, `ingest_ledger_rows`,
`validate_ledger_rows`, `ReportValidationError`) from
`scripts.kite_console_pnl_sync` — those were not named by the task that
produced this change and are not required for correctness here; moving
them is a separate, independent decision.

SCOPE NOTE (2026-11-28): this table/model rename, and the `broker` kwarg
on `get_accumulated_pnl()` below, cover Kite and Dhan only, per explicit
operator scope confirmation. Groww is deliberately excluded — do not add
Groww-specific filtering/logic here. `broker` is left as a plain string
rather than a `Literal["kite", "dhan"]` so a future Groww addition needs
no second migration/signature change, but no Groww value is validated or
special-cased today.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import-cycle-free type hints only
    pass


# ---------------------------------------------------------------------------
# Instrument classification (pure, no I/O) — reuses derivatives.py's
# existing F&O symbol parser, never a bespoke regex.
# ---------------------------------------------------------------------------

def classify_instrument(symbol: "str | None") -> "tuple[str, str]":
    """Returns `(instrument_type, symbol_root)` for a Console-reported
    tradingsymbol. `instrument_type` is 'future' | 'option' | 'equity'.

    Reuses `derivatives.parse_tradingsymbol()` — the SAME parser
    `build_sync_row()`'s own expiry derivation already uses — rather than
    a second, independent classification rule. Deliberately NEVER uses
    `symbol.endswith('CE'/'PE')`: that would misclassify an equity
    ticker like RELIANCE or BAJFINANCE as an option (the exact defect
    class this codebase has already fixed elsewhere — see
    derivativesMath.js's `isFOSymbol()`/`rollupByUnderlying` fix in
    CLAUDE.md). A symbol that fails to parse as F&O (equity, or an
    unparseable F&O-looking string) is classified 'equity', with its
    root defaulting to the symbol itself."""
    sym = (symbol or "").strip().upper()
    if not sym:
        return "equity", ""
    try:
        from backend.api.algo.derivatives import parse_tradingsymbol
        parsed = parse_tradingsymbol(sym)
    except Exception:
        parsed = None
    if parsed:
        kind = parsed.get("kind")
        root = parsed.get("root") or sym
        if kind == "fut":
            return "future", root
        if kind == "opt":
            return "option", root
    return "equity", sym


def _derive_expiry_from_symbol(symbol: "str | None") -> "date | None":
    """Pure — wraps `parse_tradingsymbol()` with the same best-effort
    try/except `build_sync_row()` always used, extracted so that
    function's own branching stays under the complexity gate."""
    try:
        from backend.api.algo.derivatives import parse_tradingsymbol
        parsed = parse_tradingsymbol(symbol or "")
    except Exception:
        parsed = None
    return parsed.get("expiry") if parsed else None


def _parse_date_cell(value) -> "date | None":
    if not value:
        return None
    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _parse_float_cell(value) -> "float | None":
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _fill_fields_for_row(report_type: str, row: dict, qty: "float | None",
                          price: "float | None", trade_type: str) -> dict:
    """Returns the report-type-dependent fields
    (`buy_qty`/`sell_qty`/`buy_value`/`sell_value`/`realized_pnl`) for one
    row. Extracted out of `build_sync_row()` to keep that function's own
    branching under the complexity gate (`radon cc ... -s -n D`).

    buy/sell qty/value are Tradebook-only fields — a P&L-statement row is
    a symbol-level aggregate, not a per-trade BUY/SELL row, so these
    deliberately stay null for report_type='pnl' even if a future,
    verified export happens to carry similarly-named columns."""
    if report_type == "pnl":
        return {
            "buy_qty": None, "sell_qty": None,
            "buy_value": None, "sell_value": None,
            "realized_pnl": _parse_float_cell(row.get("realized_pnl")),
        }
    has_qty_price = qty is not None and price is not None
    return {
        "buy_qty": qty if trade_type == "BUY" else None,
        "sell_qty": qty if trade_type == "SELL" else None,
        "buy_value": (qty * price) if (trade_type == "BUY" and has_qty_price) else None,
        "sell_value": (qty * price) if (trade_type == "SELL" and has_qty_price) else None,
        "realized_pnl": None,
    }


# ---------------------------------------------------------------------------
# Ingestion (pure dedup-key/row-building + the async upsert)
# ---------------------------------------------------------------------------

def build_dedup_key(report_type: str, *, row: dict,
                     pull_start: "date | None" = None,
                     pull_end: "date | None" = None,
                     seq: "int | None" = None) -> str:
    """Stable idempotency key per report_type — see
    `BrokerPnlHistory`'s own docstring (backend/api/models.py) for the
    full reasoning behind why tradebook and pnl need DIFFERENT key
    shapes.

    `seq` is ledger-only: a ledger entry carries no natural stable
    identifier (no trade_id/order_id, and `net_balance` is a RUNNING
    total that shifts on re-pull whenever the broker posts a back-dated
    voucher — see `ingest_ledger_rows()`'s own docstring for why that
    rules out a content-addressed key). `seq` is the row's 0-based
    position within THIS pull's own parsed list, which only needs to
    be unique WITHIN one ingest call — `ingest_ledger_rows()` always
    deletes the whole (account, chunk) bucket before inserting, so
    this key's stability ACROSS pulls is irrelevant, only its
    uniqueness WITHIN one."""
    if report_type == "tradebook":
        trade_id = (row.get("trade_id") or "").strip()
        order_id = (row.get("order_id") or "").strip()
        exchange = (row.get("exchange") or "").strip().upper()
        if trade_id:
            return f"{exchange}:{order_id}:{trade_id}"
        # No trade_id at all — degrade to a composite of every field that
        # identifies a single fill rather than silently dropping the row.
        return (
            f"{exchange}:{order_id}:{row.get('symbol')}:{row.get('trade_date')}:"
            f"{row.get('quantity')}:{row.get('price')}"
        )
    if report_type == "pnl":
        return f"{row.get('symbol')}:{row.get('expiry')}:{pull_start}:{pull_end}"
    if report_type == "ledger":
        return f"{pull_start}:{pull_end}:{seq}"
    if report_type == "pnl_summary":
        # One row per (account, SEGMENT, pull range) — the unique index is
        # (account, report_type, dedup_key) with no segment column, so
        # `segment` must live INSIDE the key itself. Without it, an
        # account's Equity and Derivatives summary rows for the same
        # pull range would collide on this key and overwrite each other.
        return f"{row.get('segment')}:{pull_start}:{pull_end}"
    raise ValueError(f"unknown report_type: {report_type!r}")


def build_sync_row(masked_account: str, segment: str, report_type: str, row: dict, *,
                    pull_start: "date | None" = None,
                    pull_end: "date | None" = None,
                    broker: str = "kite") -> dict:
    """Builds one `broker_pnl_history` row payload from one parsed
    report row. Pure — no DB/session access.

    `broker` (added 2026-11-27, default `"kite"` so every pre-existing
    call site in `scripts/kite_console_pnl_sync.py` is byte-identical)
    — reused by `scripts/dhan_pnl_sync.py` to write `broker='dhan'` rows
    into the same table/row-shape, after mapping its own broker-specific
    response fields into this function's Kite-CSV-shaped `row` dict
    first (see that script's own field-mapping docstring)."""
    symbol = row.get("symbol")
    trade_date = _parse_date_cell(row.get("trade_date"))
    expiry = _derive_expiry_from_symbol(symbol)
    instrument_type, symbol_root = classify_instrument(symbol)
    trade_id = (row.get("trade_id") or "").strip() or None
    order_id = (row.get("order_id") or "").strip() or None
    exchange = (row.get("exchange") or "").strip().upper() or None
    qty = _parse_float_cell(row.get("quantity"))
    price = _parse_float_cell(row.get("price"))
    trade_type = (row.get("trade_type") or "").strip().upper()
    fill_fields = _fill_fields_for_row(report_type, row, qty, price, trade_type)
    return {
        "broker": broker,
        "account": masked_account,
        "segment": segment,
        "report_type": report_type,
        "dedup_key": build_dedup_key(report_type, row=row, pull_start=pull_start, pull_end=pull_end),
        "symbol": symbol,
        "exchange": exchange,
        "instrument_type": instrument_type,
        "symbol_root": symbol_root,
        "expiry": expiry,
        "trade_date": trade_date,
        "trade_id": trade_id,
        "order_id": order_id,
        "pull_range_start": pull_start,
        "pull_range_end": pull_end,
        **fill_fields,
        "raw_row": row,
        "updated_at": datetime.now(timezone.utc),
    }


async def ingest_rows(session, masked_account: str, segment: str, report_type: str,
                       rows: "list[dict]", *, pull_start: "date | None" = None,
                       pull_end: "date | None" = None,
                       broker: str = "kite") -> int:
    """Idempotent upsert of parsed report rows into `broker_pnl_history`
    — `ON CONFLICT (account, report_type, dedup_key) DO UPDATE`, mirroring
    this codebase's existing UPSERT-on-conflict convention (see
    `daily_snapshot.py`). Re-ingesting an overlapping pull never creates a
    duplicate row for the same real trade/aggregate.

    `broker` (added 2026-11-27, default `"kite"`) — see `build_sync_row()`'s
    own docstring. Deliberately NOT in `update_cols` below: `broker` can
    never legitimately change for an already-existing `(account,
    report_type, dedup_key)` row (the masked `account` form alone already
    disambiguates Kite from Dhan — different broker-letter mask prefix,
    see `BrokerPnlHistory.broker`'s own model-column comment), so there
    is nothing to update it TO on a conflict.

    Shared by `scripts/kite_console_pnl_sync.py` (Kite) and
    `scripts/dhan_pnl_sync.py` (Dhan, imports this function DIRECTLY
    from this module, not from the Kite script)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.models import BrokerPnlHistory

    if not rows:
        return 0
    payloads = [
        build_sync_row(masked_account, segment, report_type, r,
                        pull_start=pull_start, pull_end=pull_end, broker=broker)
        for r in rows
    ]
    stmt = pg_insert(BrokerPnlHistory).values(payloads)
    update_cols = {
        c: getattr(stmt.excluded, c) for c in (
            "symbol", "exchange", "instrument_type", "symbol_root",
            "expiry", "trade_date", "order_id",
            "buy_qty", "sell_qty", "buy_value", "sell_value",
            "realized_pnl", "raw_row", "updated_at",
        )
    }
    stmt = stmt.on_conflict_do_update(
        index_elements=["account", "report_type", "dedup_key"],
        set_=update_cols,
    )
    await session.execute(stmt)
    await session.commit()
    return len(payloads)


# ---------------------------------------------------------------------------
# P&L-statement Summary-block 'Charges' total — a GENUINELY SEPARATE
# report_type ('pnl_summary'), never a `report_type='pnl'` row with a
# sentinel symbol. A sentinel-symbol row would leak into every per-symbol
# consumer of 'pnl' rows (`get_accumulated_pnl()`, `/realized-pnl`,
# `/pnl-summary`, the daily_book reconcile, the duplicate/gap checker) —
# a real, separate report_type keeps all of those byte-identical, since
# none of them filter on anything but `report_type == "pnl"`.
#
# See `scripts/kite_console_pnl_sync.py:extract_pnl_summary_charges()`'s
# own docstring for why this is sourced from the P&L statement's own
# Summary block, never reconstructed from `report_type='ledger'` rows
# (confirmed against real ledger data: charges are netted together with
# the day's realized P&L inside "Net obligation"/"Net settlement" book-
# voucher lines there, with no isolable per-trade charge debit to sum).
# ---------------------------------------------------------------------------

def build_pnl_summary_sync_row(masked_account: str, segment: str, charges: "float | None", *,
                                pull_start: date, pull_end: date,
                                broker: str = "kite") -> "dict | None":
    """Builds one `broker_pnl_history` row payload carrying the P&L
    statement's own Summary-block 'Charges' total for one
    (account, segment, pull range) — Kite's own authoritative figure,
    not a ledger-derived estimate (see this module's own section
    docstring above).

    A SEPARATE function from `build_sync_row()`, not a third branch
    inside it — same precedent as `build_ledger_sync_row()`: this row
    shares almost none of the per-symbol 'pnl' row's shape (no
    symbol/exchange/expiry/trade_date at all), and is built from a bare
    scalar the caller already extracted, not from a parsed CSV/XLSX
    row dict.

    `realized_pnl` DELIBERATELY holds the charges value here, not a
    P&L figure — the same "column meaning is report_type-dependent"
    convention `_fill_fields_for_row()` already uses for 'pnl' vs
    'tradebook' rows. This lets `get_pnl_by_account_month()` reuse the
    EXACT same `_pnl_ranked_latest_subquery()` + `func.sum(...
    realized_pnl)` SQL shape for charges as it already uses for gross
    P&L, rather than a second, JSON-extracting query. `raw_row` ALSO
    carries `{"charges": charges}`, for audit/forward-compat, matching
    `BrokerPnlHistory`'s own "raw_row never loses data" convention.

    Returns `None` — never a row with a fabricated `0.0` — when
    `charges` itself is `None` (the Summary block was absent/malformed
    for this pull), mirroring `build_ledger_sync_row()`'s own
    `None`-on-sentinel-row convention. The caller
    (`ingest_pnl_summary_row()`) treats a `None` return as a no-op."""
    if charges is None:
        return None
    dedup_key = build_dedup_key(
        "pnl_summary", row={"segment": segment}, pull_start=pull_start, pull_end=pull_end,
    )
    return {
        "broker": broker,
        "account": masked_account,
        "segment": segment,
        "report_type": "pnl_summary",
        "dedup_key": dedup_key,
        "symbol": None,
        "exchange": None,
        "instrument_type": None,
        "symbol_root": None,
        "expiry": None,
        "trade_date": None,
        "trade_id": None,
        "order_id": None,
        "pull_range_start": pull_start,
        "pull_range_end": pull_end,
        "buy_qty": None, "sell_qty": None,
        "buy_value": None, "sell_value": None,
        "realized_pnl": float(charges),
        "raw_row": {"charges": float(charges)},
        "updated_at": datetime.now(timezone.utc),
    }


async def ingest_pnl_summary_row(session, masked_account: str, segment: str,
                                  charges: "float | None", *,
                                  pull_start: date, pull_end: date,
                                  broker: str = "kite") -> int:
    """Idempotent upsert of ONE `report_type='pnl_summary'` row — same
    `ON CONFLICT (account, report_type, dedup_key) DO UPDATE` shape as
    `ingest_rows()`, reused here rather than duplicated, since there is
    only ever one row per call (no list to batch).

    A no-op (returns 0, no DB write at all) when `charges` is `None` —
    see `build_pnl_summary_sync_row()`'s own docstring. This is
    deliberate: a failed/absent Summary-block extraction must never
    write a `0.0`-charges row that would later be misread as "confirmed
    zero charges this month" (missing-vs-zero convention)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.models import BrokerPnlHistory

    payload = build_pnl_summary_sync_row(
        masked_account, segment, charges,
        pull_start=pull_start, pull_end=pull_end, broker=broker,
    )
    if payload is None:
        return 0
    stmt = pg_insert(BrokerPnlHistory).values([payload])
    update_cols = {
        c: getattr(stmt.excluded, c) for c in ("realized_pnl", "raw_row", "updated_at")
    }
    stmt = stmt.on_conflict_do_update(
        index_elements=["account", "report_type", "dedup_key"],
        set_=update_cols,
    )
    await session.execute(stmt)
    await session.commit()
    return 1


# ---------------------------------------------------------------------------
# Accumulation — query-time aggregation over the deduped base rows, NEVER
# an incrementally-mutated running counter (that would double-count every
# time an overlapping range gets re-ingested). Correct by construction
# regardless of how many times a range is re-pulled, because
# `ingest_rows()` upserts each dedup_key in place, never duplicating it.
# ---------------------------------------------------------------------------

def _pnl_ranked_latest_subquery(filters: list):
    """Shared window-function subquery — the ONE place the "latest
    pull_range_end wins, per (account, segment, symbol, expiry,
    pull_range_start)" dedup rule is implemented. `get_accumulated_pnl()`
    and `get_pnl_by_account_month()` both build on this exact subquery,
    so the dedup rule can never silently diverge between the two.

    Deliberately NOT `date_trunc('month', ...)` anywhere — this table's
    `pull_range_start` is already floored to the 1st of its calendar
    month by `sync_account()` for every `report_type='pnl'` row (see
    this module's own docstring / `get_accumulated_pnl()`'s docstring),
    so no separate month-bucketing SQL is needed, and this stays
    portable to the SQLite fixture this module's own tests run against
    (SQLite has no `date_trunc`).

    `filters` is the caller's own WHERE-condition list (already includes
    `T.report_type == "pnl"` and any `account`/`broker`/etc. filter) —
    this function adds nothing to it, just builds the ranked/latest
    subquery over whatever rows those filters admit."""
    from sqlalchemy import select, func, and_
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    rn = func.row_number().over(
        partition_by=(T.account, T.segment, T.symbol, T.expiry, T.pull_range_start),
        order_by=(T.pull_range_end.desc(), T.updated_at.desc()),
    ).label("rn")

    ranked = (
        select(
            T.account, T.segment, T.instrument_type, T.symbol_root,
            T.symbol, T.expiry, T.pull_range_start, T.realized_pnl, rn,
        )
        .where(and_(*filters))
        .subquery()
    )
    return select(ranked).where(ranked.c.rn == 1).subquery()


async def get_accumulated_pnl(
    account: "str | None" = None,
    instrument_type: "str | None" = None,
    symbol_root: "str | None" = None,
    expiry: "date | None" = None,
    broker: "str | None" = None,
    use_local_session: bool = False,
) -> dict:
    """Accumulated realized P&L over `broker_pnl_history`
    (`report_type='pnl'` rows only), grouped by every requested dimension
    left ungrouped by the filters above.

    2026-11-26 redesign (see `BrokerPnlHistory`'s model docstring for
    the fuller reasoning) — real-world constraint discovered before any
    real data existed in this table (confirmed 0 rows in prod at the
    time): Kite Console's Tradebook/P&L-statement CSV export does not
    reliably support a requested date range wider than ~1 month, so
    every real pull is now forced through `chunk_by_calendar_month()`
    into non-overlapping calendar-month-aligned chunks.

    This is NOT a bare `SUM(realized_pnl)` across every matching row —
    an earlier version of this redesign was, and that double-counts on
    two realistic paths: (a) re-running the SAME month (a retried or
    re-triggered pull) produces a DIFFERENT `pull_range_end` (today's
    date moves), hence a DIFFERENT `dedup_key`, hence a SECOND row for
    the same month rather than an upsert in place; (b) the FIRST ongoing
    sync after a one-time backfill can genuinely overlap the backfill's
    own last month (an expiry essentially never lands exactly on a
    calendar-month boundary), again with a different `pull_range_end`
    for that shared month. A bare SUM would double-count both.

    The actual rule: per (account, segment, symbol, expiry,
    `pull_range_start`) — `sync_account()` floors every PNL chunk's own
    `pull_range_start` to the 1st of its calendar month, so this key is
    stable and shared by every pull that ever touched "this symbol, this
    expiry, this calendar month", regardless of which caller/trigger
    produced it — pick only the row with the LATEST `pull_range_end`
    (via a `ROW_NUMBER() OVER (PARTITION BY ... ORDER BY pull_range_end
    DESC, updated_at DESC)` window, `rn=1`). That is the single most
    complete picture of that one month. Summing is then correct, and
    happens, ACROSS the resulting per-month "latest" rows — both across
    DIFFERENT symbols within one requested grouping (e.g. multiple
    strikes under one underlying+expiry) and across DIFFERENT months for
    the same symbol+expiry (a position spanning more than one calendar
    month), since those are genuinely non-overlapping facts once each
    month's own latest-pull value has been picked.

    `broker` (added 2026-11-28) — optional exact-match filter against the
    stored, lowercase `broker` column ('kite' | 'dhan'). `None` (the
    default) preserves the exact pre-2026-11-28 behaviour: every broker's
    rows combined, with no filter applied at all — every existing caller
    (`history.py`'s `/realized-pnl`/`/pnl-summary` routes with no
    `broker` query param, `_reconcile_ground_truth_against_daily_book()`)
    is therefore unaffected by this parameter's addition. A caller that
    DOES pass `broker` gets ONLY that broker's rows in the returned
    `groups`/`by_account_root_expiry`/`overall_total` — there is
    deliberately no Groww value handled specially here; see this
    module's own docstring for the scope decision.

    Returns:
        {
          "groups": {(account, segment, instrument_type, symbol_root, expiry): pnl, ...},
          "by_account_root_expiry": {(account, symbol_root, expiry): pnl, ...},
          "overall_total": float,
        }

    `by_account_root_expiry` collapses `segment`/`instrument_type` out of
    the detailed `groups` key (summed in Python over the already-fetched
    rows — no second query) — this is the shape
    `reconcile_against_daily_book()` needs, since `daily_book` has
    no `instrument_type` column to join against.

    `account`, when given, is the RAW account code (matching every other
    function in this script) — masked internally before filtering, since
    `BrokerPnlHistory.account` stores the masked form by deliberate,
    already-tested design (see that model's own docstring). This is a
    flagged "worth a second look" item, not silently changed: the join
    is only as stable as whatever account roster `register_accounts()`
    was last called with in this process — the same precondition every
    other `mask_account()` consumer in this codebase already has.

    `use_local_session` (2026-11-29, dev→prod cross-DB read feature):
    forces this call onto the process's own local database, bypassing
    `resolve_pnl_history_session_factory()`'s dev-only cross-database
    gate entirely. `reconcile_against_daily_book()` MUST pass
    `use_local_session=True` — it compares this function's result
    against `daily_book`, which is always local to this process; mixing
    a cross-database P&L read with a local `daily_book` read would
    silently produce wrong reconciliation verdicts if ever run on a dev
    process with the cross-DB flag on. Every other caller (the HTTP
    route handlers) leaves this `False` and gets the normal resolved
    behaviour (local on prod always; local or cross-DB on dev depending
    on the three gates in `backend.api.database`).
    """
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory
    from backend.shared.helpers.utils import mask_account

    if use_local_session:
        from backend.api.database import async_session as _session_factory
    else:
        from backend.api.database import resolve_pnl_history_session_factory
        _session_factory = await resolve_pnl_history_session_factory()
        if _session_factory is None:
            # Gate disabled (prod, or dev with the flag off) — fall back
            # to this process's own local database. Re-imported fresh
            # here (not a module-level bound name) so a test's
            # `monkeypatch.setattr("backend.api.database.async_session",
            # ...)` is honoured.
            from backend.api.database import async_session as _session_factory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl"]
    if account:
        filters.append(T.account == mask_account(account))
    if instrument_type:
        filters.append(T.instrument_type == instrument_type)
    if symbol_root:
        filters.append(T.symbol_root == symbol_root)
    if expiry:
        filters.append(T.expiry == expiry)
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_per_month = _pnl_ranked_latest_subquery(filters)

    group_cols = (
        latest_per_month.c.account, latest_per_month.c.segment,
        latest_per_month.c.instrument_type, latest_per_month.c.symbol_root,
        latest_per_month.c.expiry,
    )
    stmt = (
        select(*group_cols, func.sum(latest_per_month.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )

    async with _session_factory() as session:
        result = await session.execute(stmt)
        rows = result.all()

    groups: dict = {}
    by_account_root_expiry: dict = {}
    overall_total = 0.0
    for acct, seg, itype, root, exp, total in rows:
        total_f = float(total) if total is not None else 0.0
        groups[(acct, seg, itype, root, exp)] = total_f
        collapsed_key = (acct, root, exp)
        by_account_root_expiry[collapsed_key] = (
            by_account_root_expiry.get(collapsed_key, 0.0) + total_f
        )
        overall_total += total_f

    return {
        "groups": groups,
        "by_account_root_expiry": by_account_root_expiry,
        "overall_total": overall_total,
    }


# ---------------------------------------------------------------------------
# Account × month pivot — built for the Performance page's "Historical
# Performance" container (2026-11-28). A SIBLING of get_accumulated_pnl(),
# not an overload of it: the two have different return shapes, and this
# one's `account`/`month` filtering happens in Python over the FULL
# unfiltered result (so `available_accounts`/`available_months` can report
# the complete set a multiselect needs for its OWN option list, independent
# of whatever the operator has currently narrowed to) rather than being
# pushed into the SQL WHERE clause. Reuses `_pnl_ranked_latest_subquery()`
# — the identical dedup rule `get_accumulated_pnl()` uses — never a second,
# independently-written window-function query.
# ---------------------------------------------------------------------------

async def get_pnl_by_account_month(
    accounts: "list[str] | None" = None,
    months: "list[str] | None" = None,
    broker: "str | None" = None,
) -> dict:
    """Realized P&L (`broker_pnl_history`, `report_type='pnl'`) grouped by
    (account, month), where `month` is the row's own `pull_range_start`
    — already floored to the 1st of its calendar month by
    `sync_account()` for every real PNL pull (see `get_accumulated_pnl()`'s
    own docstring for the full reasoning) — rendered as `'YYYY-MM'`.

    Dedup is the IDENTICAL "latest `pull_range_end` wins, per (account,
    segment, symbol, expiry, `pull_range_start`)" rule
    `get_accumulated_pnl()` uses, via the shared
    `_pnl_ranked_latest_subquery()` helper. An in-progress month that has
    been re-pulled several times (the exact incident this function's
    design guards against) contributes exactly ONE value for that
    (account, month) cell — the latest pull's total — never a sum of
    every snapshot.

    `accounts`, when given, is a list of RAW or already-masked broker
    account codes — matched double-mask-safe (both the literal value
    and its `mask_account()`-translated form are accepted, mirroring
    `history.py:_hist_realized_pnl_account_candidates()`), since
    `BrokerPnlHistory.account` stores only the masked form and
    `mask_account()` is not idempotent. `months`, when given, is a list
    of `'YYYY-MM'` strings, matched exactly (after `.strip()`).  Both
    `None` (the default) and an empty list mean "no filter" — every
    account / every month included.

    IMPORTANT: `accounts`/`months` narrow which CELLS are returned
    (`cells`, `month_totals`, `account_totals`, `grand_total`) — they do
    NOT narrow `available_accounts`/`available_months`, which always
    report the FULL set found in the table before any filter, so a
    frontend multiselect's own option list never shrinks along with an
    operator's current selection.

    Returns:
        {
          "cells": {(account, month): pnl, ...},     # already filtered
          "segment_cells": [{"account":, "month":, "segment":, "realized_pnl":}, ...],  # already filtered
          "segment_net_cells": [{"account":, "month":, "segment":, "realized_pnl": net}, ...],  # already filtered
          "available_accounts": [masked account codes, sorted],  # UNfiltered
          "available_months":   ['YYYY-MM', ...],                # UNfiltered, sorted
          "month_totals":   {month: pnl},             # sum across accounts, filtered set
          "account_totals": {account: pnl},           # sum across months, filtered set
          "grand_total": float,
        }

    A (account, month) combination with no synced `report_type='pnl'`
    row for it is simply ABSENT from `cells` — never a fabricated `0.0`
    (missing-vs-zero convention, same as every other margin/P&L surface
    in this codebase). This commonly means "not yet backfilled/synced
    for that month", not "confirmed flat".

    Dhan accounts never carry `report_type='pnl'` rows — Dhan's own
    backfill (`scripts/dhan_pnl_sync.py`) only ever writes `tradebook`/
    `ledger` rows, since Dhan's REST API has no P&L-statement endpoint
    (see that script's own module docstring). A Dhan account therefore
    never appears in `available_accounts` here — expected, not a defect.

    `segment_cells` (added 2026-11-28, operator-chosen "Option A" — a
    segment breakdown rendered as COLUMNS, not a Segment picker that
    narrows/replaces `cells`) — a flat list, one entry per (account,
    segment, month) that has at least one real `report_type='pnl'` row.
    Every real pnl row for every Kite account carries a non-null
    `segment` value ('equity' | 'derivatives' | 'commodities' — see
    this module's own `build_sync_row()`; confirmed via a live prod
    query before this was added). For a given (account, month), the sum
    of its `segment_cells` entries always equals `cells[(account,
    month)]` — both are built from the SAME ranked/latest rows (see
    `_pnl_ranked_latest_subquery()`'s own partition, which already
    includes `segment`), just grouped differently; neither is
    recomputed independently of the other. `accounts`/`months` narrow
    `segment_cells` the same way they narrow `cells` — a combination
    absent from `segment_cells` means "not yet synced for that
    segment", never a fabricated `0.0`.
    `charges_cells`/`net_cells`/`charges_month_totals`/`net_month_totals`/
    `charges_account_totals`/`net_account_totals`/`grand_charges_total`/
    `grand_net_total` (added 2026-11-28, for the "Historical
    Performance" container's Gross/Charges/Net columns) — Gross is
    unchanged (`cells`/`month_totals`/`account_totals`/`grand_total`
    above). Charges is sourced from `report_type='pnl_summary'` rows —
    the P&L statement's own Summary-block 'Charges' total, NOT a
    `report_type='ledger'`-derived estimate (see
    `build_pnl_summary_sync_row()`'s own module-section docstring for
    why the ledger was investigated and rejected as a charges source).

    `charges_cells` is a plain filtered dict, like `cells` — present
    for a (account, month) whenever a synced `pnl_summary` row exists
    for it, with NO requirement that a matching gross `cells` entry
    also exists (API-complete; a charges-synced-but-gross-not-yet-
    synced cell is a real, if currently rare, state).

    `net_cells[(account, month)]` is `cells[key] - charges_cells[key]`,
    computed ONLY when BOTH are present for that exact key — a month
    with gross P&L but no synced charges shows Net as absent ('—' on
    the frontend), never silently equal to Gross (that would imply
    "confirmed zero charges", which is not known).

    `segment_net_cells` (added 2026-11-29, for the Performance page's
    flat "Historical Performance" table — operator: "gross commodity,
    net commodity, gross f&o, net f&o, gross equity, net equity" per-
    account/month row columns) — a flat list, SAME (account, month,
    segment) shape as `segment_cells`, each entry's `realized_pnl`
    field holding that ONE segment's own Gross minus that SAME
    segment's own Charges (sourced from the identical `pnl_summary`
    rows `charges_cells` reads, at segment granularity instead of
    combined). Present ONLY when both a Gross and a Charges figure
    exist for that EXACT (account, segment, month) leaf — there is NO
    all-or-nothing rule here, unlike the combined `net_cells`/
    `net_month_totals`/etc. above: a leaf is already the finest grain,
    so one segment's missing Charges can only ever blank that one
    segment's own Net, never a sibling segment's or another month's.
    `accounts`/`months` narrow it the same way they narrow
    `segment_cells`.

    `charges_month_totals[month]` / `net_month_totals[month]` (and the
    `_account_totals`/`grand_*_total` siblings) use an ALL-OR-NOTHING
    rule, not a partial sum: a total is populated ONLY when EVERY
    account contributing to that month's (or account's, or the whole
    filtered set's) Gross total also has a Charges cell for it.
    Otherwise the whole total is absent. This is deliberate — unlike
    the funds/margin "include-not-exclude partial total" convention
    elsewhere in this codebase, a Gross/Charges/Net ROW here is the
    operator's own sanity check that Gross − Charges = Net; a partial
    sum (summing Charges over only SOME of the accounts behind Gross)
    would silently break that arithmetic identity on screen.
    """
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_per_month = _pnl_ranked_latest_subquery(filters)
    # Segment stays in the GROUP BY (never summed away here) — the
    # per-segment breakdown below is built from THESE rows, not a
    # second query, so it can never drift from the combined total.
    group_cols = (
        latest_per_month.c.account, latest_per_month.c.segment,
        latest_per_month.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_per_month.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )

    rows = await _pam_execute(stmt)
    all_cells, all_cells_by_segment, available_accounts, available_months = \
        _pam_aggregate_rows(rows)
    account_candidates, month_candidates = _pam_build_candidates(accounts, months)
    cells, month_totals, account_totals, grand_total = _pam_filter_combined(
        all_cells, account_candidates, month_candidates,
    )
    segment_cells = _pam_filter_segment_cells(
        all_cells_by_segment, account_candidates, month_candidates,
    )

    # Charges / Net (2026-11-28, "Historical Performance" Gross/Charges/
    # Net columns) — a SIBLING query against the SAME shared
    # `_pnl_ranked_latest_subquery()` dedup machinery, filtered to
    # `report_type == "pnl_summary"` instead of `"pnl"`. See
    # `build_pnl_summary_sync_row()`'s own docstring for why charges
    # live in `realized_pnl` on that report_type (lets this reuse the
    # exact same ranked/grouped/summed query shape as gross, never a
    # second, differently-written aggregation).
    charges_cells, charges_month_totals, charges_account_totals, \
        net_cells, net_month_totals, net_account_totals, \
        grand_charges_total, grand_net_total = await _pam_charges_and_net(
            cells, month_totals, account_totals, grand_total,
            account_candidates, month_candidates, broker=broker,
        )

    # Per-segment Net (2026-11-29, Performance page flat-table redesign —
    # the pivot's combined `net_cells` above has no per-segment
    # breakdown at all, and the new flat "Historical Performance" grid
    # needs one). A SIBLING, leaf-level computation — never built by
    # editing `_pam_charges_and_net()`/`_pam_fetch_charges_cells()`
    # above, which stay byte-identical: this re-fetches charges at
    # SEGMENT granularity via `_pam_fetch_charges_by_segment()` (one
    # extra, independent query — a known, accepted small duplication
    # against the combined-charges fetch above, kept this way so the
    # two Net computations can never silently share, and therefore
    # never silently corrupt, each other's state).
    #
    # `segment_net_cells[(account, segment, month)]` is that ONE
    # segment's own Gross minus that SAME segment's own Charges —
    # admitted only when BOTH exist for that exact leaf. Unlike the
    # combined Net above, there is no cross-segment all-or-nothing rule
    # here: a leaf is a single (account, segment, month) triple, so
    # there is nothing to partially sum — one segment's missing Charges
    # can only ever blank THAT segment's own Net, never a sibling
    # segment's.
    gross_by_segment = _pam_filter_segment_dict(
        all_cells_by_segment, account_candidates, month_candidates,
    )
    charge_by_segment = await _pam_fetch_charges_by_segment(
        account_candidates, month_candidates, broker,
    )
    segment_net_cells = _pam_build_segment_net_cells(gross_by_segment, charge_by_segment)

    return {
        "cells": cells,
        "segment_cells": segment_cells,
        "available_accounts": sorted(available_accounts),
        "available_months": sorted(available_months),
        "month_totals": month_totals,
        "account_totals": account_totals,
        "grand_total": grand_total,
        # Gross is `cells`/`month_totals`/`account_totals`/`grand_total`
        # above — unchanged, byte-identical name and meaning to every
        # pre-2026-11-28 caller. Charges/Net are additive.
        "charges_cells": charges_cells,
        "net_cells": net_cells,
        "charges_month_totals": charges_month_totals,
        "net_month_totals": net_month_totals,
        "charges_account_totals": charges_account_totals,
        "net_account_totals": net_account_totals,
        "grand_charges_total": grand_charges_total,
        "grand_net_total": grand_net_total,
        # Per-segment Net (2026-11-29) — additive; see the computation
        # above for why this is a sibling of, not a replacement for,
        # `net_cells`.
        "segment_net_cells": segment_net_cells,
    }


async def _pam_execute(stmt) -> list:
    """Runs `get_pnl_by_account_month()`'s own SELECT (and, via
    `_pam_fetch_charges_by_segment()`, the Charges/Net sibling query —
    this is the ONE place `get_pnl_by_account_month()`'s whole call tree
    opens a session, so there is exactly one swap point here). Extracted
    purely to keep that function's cyclomatic complexity under the
    project's radon D-grade gate.

    Routes through `resolve_pnl_history_session_factory()` — the same
    dev→prod cross-database gate `get_accumulated_pnl()` uses (see that
    function's `use_local_session` docstring). `get_pnl_by_account_month()`
    has no `reconcile_against_daily_book()`-style caller that would need
    a local-only escape hatch, so none is exposed here."""
    from backend.api.database import resolve_pnl_history_session_factory

    session_factory = await resolve_pnl_history_session_factory()
    if session_factory is None:
        from backend.api.database import async_session as session_factory
    async with session_factory() as session:
        result = await session.execute(stmt)
        return result.all()


def _pam_aggregate_rows(rows: list) -> "tuple[dict, dict, set, set]":
    """Builds the two combined/per-segment totals dicts from the raw
    `(account, segment, pull_range_start, total_pnl)` rows — pure, no
    DB access. Extracted from `get_pnl_by_account_month()` for the CC
    gate; the aggregation logic itself (and its "all_cells"/
    "all_cells_by_segment" docstring reasoning) is unchanged.

    Returns `(all_cells, all_cells_by_segment, available_accounts,
    available_months)`:
      - `all_cells`: `(account, month) -> every segment combined`. The
        pre-2026-11-28 shape, byte-identical — the default "Total" view
        reads straight from it, never recomputed differently.
      - `all_cells_by_segment`: `(account, segment, month) -> that one
        segment's own total`. Built from the exact same rows, so it can
        never disagree with `all_cells`' combined sum.
    """
    all_cells: dict = {}
    all_cells_by_segment: dict = {}
    available_accounts: set = set()
    available_months: set = set()
    for acct, seg, month_start, total in rows:
        if month_start is None:
            # A pnl row with no pull_range_start can't be bucketed into a
            # real calendar month — skip rather than fabricate a bucket.
            continue
        month_key = month_start.strftime("%Y-%m")
        total_f = float(total) if total is not None else 0.0
        key = (acct, month_key)
        all_cells[key] = all_cells.get(key, 0.0) + total_f
        if seg:
            seg_key = (acct, seg.strip().lower(), month_key)
            all_cells_by_segment[seg_key] = all_cells_by_segment.get(seg_key, 0.0) + total_f
        available_accounts.add(acct)
        available_months.add(month_key)
    return all_cells, all_cells_by_segment, available_accounts, available_months


def _pam_build_candidates(
    accounts: "list[str] | None", months: "list[str] | None",
) -> "tuple[set[str] | None, set[str] | None]":
    """Builds the account/month filter-candidate sets `cells` and
    `segment_cells` both narrow against. Pure, no DB access. Extracted
    from `get_pnl_by_account_month()` for the CC gate — unchanged
    double-mask-safe account matching (both the literal value and its
    `mask_account()`-translated form)."""
    from backend.shared.helpers.utils import mask_account

    account_candidates: "set[str] | None" = None
    if accounts:
        account_candidates = set()
        for a in accounts:
            if not a:
                continue
            account_candidates.add(a)
            try:
                account_candidates.add(mask_account(a))
            except Exception:
                pass

    month_candidates: "set[str] | None" = None
    if months:
        month_candidates = {m.strip() for m in months if m and m.strip()}

    return account_candidates, month_candidates


def _pam_filter_combined(
    all_cells: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> "tuple[dict, dict, dict, float]":
    """Narrows the combined `all_cells` dict to the requested
    accounts/months and derives `month_totals`/`account_totals`/
    `grand_total` from the SAME filtered set — never independently
    recomputed. Pure, no DB access. Extracted from
    `get_pnl_by_account_month()` for the CC gate."""
    cells: dict = {}
    month_totals: dict = {}
    account_totals: dict = {}
    grand_total = 0.0
    for (acct, month_key), pnl in all_cells.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        cells[(acct, month_key)] = pnl
        month_totals[month_key] = month_totals.get(month_key, 0.0) + pnl
        account_totals[acct] = account_totals.get(acct, 0.0) + pnl
        grand_total += pnl
    return cells, month_totals, account_totals, grand_total


def _pam_filter_segment_cells(
    all_cells_by_segment: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> list:
    """Narrows the per-segment breakdown to the SAME accounts/months
    filter `_pam_filter_combined()` applies to the combined total — a
    segment cell for an account/month the operator has filtered out
    must not leak through just because this is a separate dict. Pure,
    no DB access. Extracted from `get_pnl_by_account_month()` for the
    CC gate."""
    segment_cells = []
    for (acct, seg, month_key), pnl in all_cells_by_segment.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        segment_cells.append({
            "account": acct, "month": month_key, "segment": seg, "realized_pnl": pnl,
        })
    return segment_cells


def _pam_filter_segment_dict(
    all_cells_by_segment: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> dict:
    """Same filter `_pam_filter_segment_cells()` applies, but returns a
    dict keyed `(account, segment, month)` for O(1) lookup instead of a
    flat list — needed by the per-segment Net computation
    (`_pam_build_segment_net_cells()`), which has to look up one exact
    segment's own Gross and Charges side by side. Pure, no DB access."""
    out: dict = {}
    for (acct, seg, month_key), pnl in all_cells_by_segment.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        out[(acct, seg, month_key)] = pnl
    return out


async def _pam_fetch_charges_by_segment(
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
    broker: "str | None",
) -> dict:
    """Queries `report_type='pnl_summary'` rows via the SAME
    `_pnl_ranked_latest_subquery()` dedup machinery
    `get_pnl_by_account_month()`'s own gross-P&L query uses — same shape
    as `_pam_fetch_charges_cells()` above, but kept at SEGMENT
    granularity (never summed across segments) and filtered via
    `_pam_filter_segment_dict()` instead of `_pam_filter_combined()`.

    A SEPARATE query from `_pam_fetch_charges_cells()`, not a shared
    one — `get_pnl_by_account_month()`'s combined `charges_cells`/
    `net_cells` already have their own, independently correct
    all-or-nothing aggregation (`_pam_charges_and_net()`); this one
    exists purely to feed the per-segment `segment_net_cells` output,
    and is kept fully independent so neither computation can silently
    corrupt the other's state."""
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl_summary"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_charges = _pnl_ranked_latest_subquery(filters)
    group_cols = (
        latest_charges.c.account, latest_charges.c.segment,
        latest_charges.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_charges.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )
    rows = await _pam_execute(stmt)
    _combined, all_charge_by_segment, _accts, _months = _pam_aggregate_rows(rows)
    return _pam_filter_segment_dict(all_charge_by_segment, account_candidates, month_candidates)


def _pam_build_segment_net_cells(gross_by_segment: dict, charge_by_segment: dict) -> list:
    """Builds the flat `segment_net_cells` list — one entry per
    `(account, segment, month)` leaf that has BOTH a synced Gross figure
    (in `gross_by_segment`) AND a synced Charges figure (in
    `charge_by_segment`) for that exact leaf. Pure, no DB access.

    Deliberately leaf-level, never an all-or-nothing rule: a leaf here
    is already the finest grain (one segment, one account, one month),
    so there is nothing to partially sum the way the combined
    `net_month_totals`/`net_account_totals`/`grand_net_total` do across
    MULTIPLE accounts or months. A segment with Gross but no synced
    Charges simply has no entry here — the frontend renders that as
    '—', never a fabricated 0 and never a silent fallback to Gross."""
    segment_net_cells = []
    for (acct, seg, month_key), gross in gross_by_segment.items():
        charges = charge_by_segment.get((acct, seg, month_key))
        if charges is None:
            continue
        segment_net_cells.append({
            "account": acct, "month": month_key, "segment": seg,
            "realized_pnl": gross - charges,
        })
    return segment_net_cells


async def _pam_fetch_charges_cells(
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
    broker: "str | None",
) -> dict:
    """Queries `report_type='pnl_summary'` rows via the SAME
    `_pnl_ranked_latest_subquery()` dedup machinery
    `get_pnl_by_account_month()`'s own gross-P&L query uses, sums across
    segments per (account, month) via `_pam_aggregate_rows()` (reused,
    not duplicated), then applies the SAME account/month candidate
    filter `_pam_filter_combined()` applies to gross — via that exact
    function, so "which (account, month) keys survive the filter" can
    never silently diverge between gross and charges. Only this
    function's own `cells` return value is used; the straight-summed
    `month_totals`/`account_totals`/`grand_total` it also returns are
    NOT reused here — `get_pnl_by_account_month()` needs the stricter
    all-or-nothing rule (`_pam_charges_and_net()`), not a partial sum.

    Extracted into its own `async` helper (rather than inlined into
    `_pam_charges_and_net()`) purely to keep the CC gate clean — no
    behaviour split."""
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl_summary"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_charges = _pnl_ranked_latest_subquery(filters)
    group_cols = (
        latest_charges.c.account, latest_charges.c.segment,
        latest_charges.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_charges.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )
    rows = await _pam_execute(stmt)
    all_charge_cells, _by_segment, _accts, _months = _pam_aggregate_rows(rows)
    charges_cells, _mt, _at, _gt = _pam_filter_combined(
        all_charge_cells, account_candidates, month_candidates,
    )
    return charges_cells


def _pam_all_or_nothing_totals(
    numerator_keys_by_group: "dict[str, set[str]]",
    charge_keys_by_group: "dict[str, set[str]]",
    charges_cells: dict, gross_totals: dict, *, key_order: "tuple[int, int]",
) -> "tuple[dict, dict]":
    """Shared all-or-nothing reducer for BOTH the month-level and
    account-level Charges/Net totals — one copy of the rule, so the two
    tiers can never silently apply it differently. Pure, no DB access.

    `numerator_keys_by_group`: e.g. `{month: {accounts with gross for
    that month}}` (or the account-keyed mirror). A group's total is
    populated ONLY when its whole gross-contributor set is already a
    subset of its charges-contributor set (`charge_keys_by_group`) —
    see `get_pnl_by_account_month()`'s own docstring for why a partial
    sum is refused here.

    `key_order` is `(group_index, other_index)` into the `(account,
    month)` cell-key tuple — `(1, 0)` for a month-keyed group (group is
    the month, `other` is the account) or `(0, 1)` for an account-keyed
    group — so this one function builds both tiers' totals dicts
    without a second, hand-duplicated copy for the other axis."""
    gi, oi = key_order
    charges_totals: dict = {}
    net_totals: dict = {}
    for group, contributors in numerator_keys_by_group.items():
        if not contributors:
            continue
        if not contributors <= charge_keys_by_group.get(group, set()):
            continue
        total_charges = 0.0
        for other in contributors:
            cell_key = (other, group) if gi == 1 else (group, other)
            total_charges += charges_cells[cell_key]
        charges_totals[group] = total_charges
        net_totals[group] = gross_totals[group] - total_charges
    return charges_totals, net_totals


async def _pam_charges_and_net(
    cells: dict, month_totals: dict, account_totals: dict, grand_total: float,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None", *,
    broker: "str | None",
) -> "tuple[dict, dict, dict, dict, dict, dict, float | None, float | None]":
    """Builds every Charges/Net return value for
    `get_pnl_by_account_month()` — extracted purely to keep that
    function's own cyclomatic complexity under the CC gate; no
    behaviour split from what its docstring describes.

    Returns, in order: `charges_cells, charges_month_totals,
    charges_account_totals, net_cells, net_month_totals,
    net_account_totals, grand_charges_total, grand_net_total`."""
    charges_cells = await _pam_fetch_charges_cells(account_candidates, month_candidates, broker)

    net_cells: dict = {}
    for key, gross in cells.items():
        if key in charges_cells:
            net_cells[key] = gross - charges_cells[key]

    gross_accts_by_month: "dict[str, set]" = {}
    charge_accts_by_month: "dict[str, set]" = {}
    for (acct, month) in cells:
        gross_accts_by_month.setdefault(month, set()).add(acct)
    for (acct, month) in charges_cells:
        charge_accts_by_month.setdefault(month, set()).add(acct)
    charges_month_totals, net_month_totals = _pam_all_or_nothing_totals(
        gross_accts_by_month, charge_accts_by_month, charges_cells, month_totals,
        key_order=(1, 0),
    )

    gross_months_by_acct: "dict[str, set]" = {}
    charge_months_by_acct: "dict[str, set]" = {}
    for (acct, month) in cells:
        gross_months_by_acct.setdefault(acct, set()).add(month)
    for (acct, month) in charges_cells:
        charge_months_by_acct.setdefault(acct, set()).add(month)
    charges_account_totals, net_account_totals = _pam_all_or_nothing_totals(
        gross_months_by_acct, charge_months_by_acct, charges_cells, account_totals,
        key_order=(0, 1),
    )

    gross_keys = set(cells.keys())
    charge_keys = set(charges_cells.keys())
    if gross_keys and gross_keys <= charge_keys:
        grand_charges_total = sum(charges_cells[k] for k in gross_keys)
        grand_net_total = grand_total - grand_charges_total
    else:
        grand_charges_total = None
        grand_net_total = None

    return (
        charges_cells, charges_month_totals, charges_account_totals,
        net_cells, net_month_totals, net_account_totals,
        grand_charges_total, grand_net_total,
    )
