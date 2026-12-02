"""Dhan historical trade / ledger backfill into `broker_pnl_history`.

WHY THIS IS A SEPARATE, MUCH SIMPLER SCRIPT THAN
`scripts/kite_console_pnl_sync.py` — Zerodha's sanctioned Kite Connect API
has no historical P&L/trade report endpoint at all, so that script drives
Kite Console's web UI with Playwright. Dhan is different: the installed
`dhanhq` v2 SDK exposes real REST endpoints for both historical trades
(`Statement.get_trade_history(from_date, to_date, page_number)`, paginated)
and the funds ledger (`Statement.ledger_report(from_date, to_date)`) —
confirmed live via direct introspection of the installed SDK
(`dhanhq._statement.Statement`), 2026-11-27. No browser automation, no
Console-login cooloff machinery, no CSV/XLSX parsing is needed here.

TWO-PROCESS ARCHITECTURE — this script does NOT build its own
`DhanConnection`. Unlike Kite Console (a completely separate browser
session with its own cookies, independent of the live REST access token),
Dhan's historical trade/ledger endpoints use the SAME REST access token as
live trading. Building a second, independent `DhanConnection` in this
script's own process would risk invalidating conn_service's live token
(Dhan enforces one active token per source IP — see `DhanConnection`'s own
docstring in `backend/brokers/connections.py`, and the DH-906 rotation-loop
incident CLAUDE.md documents) and would arm the SHARED on-disk login-rate
-limit cooloff for the live trading account on a failed script login — the
exact coupling the Kite Console script's own "Cooloff INDEPENDENCE"
section explicitly rejected for a DIFFERENT (browser) mechanism, and which
would be strictly worse here because there IS only one Dhan login
mechanism, not two independent ones.

Instead, this script calls `Connections().rebuild_from_db()` once at
startup (the same bootstrap every long-lived process does) and then uses
`backend.brokers.registry.get_broker(account)` — the SAME accessor
`backend/api/routes/history.py:backfill_funds` already uses. Under the
prod/dev default (`RAMBOQ_USE_CONN_SERVICE=1`), `get_broker()` returns a
`RemoteBroker` that forwards every call to conn_service over UDS — no
broker session of any kind is ever held in THIS process. Under a
non-cutover (local/test) environment, `rebuild_from_db()` builds the real
`DhanConnection` the normal way (reusing the already-shipped, tested
credential-decrypt + token-cache + cross-process-lock code in
`connections.py` — never a second, independent reimplementation of it).

DEPLOY COUPLING — `DhanBroker.trade_history()` / `.ledger_entries_raw()`
(the two new adapter methods this script calls) live in
`backend/brokers/adapters/dhan.py`, and the conn_service RPC whitelist +
`RemoteBroker` forwarders live in `backend/brokers/service/routes.py` /
`backend/brokers/client/remote_broker.py`. Per this project's own
CLAUDE.md "Things to Avoid" note, `backend/brokers/` changes only take
effect in `ramboq_conn` after a PROD deploy that sets `CONN_TOUCHED` — a
dev-only push does NOT pick these up, because dev and prod share one
conn_service process. Running this script against a stale (pre-deploy)
conn_service will raise a clean `NotFoundException`-derived `BrokerError`
("has no method 'trade_history'") for every account, not a silent no-op.

MASKING — reuses the exact same `register_accounts()` / `mask_account()`
registry the live app uses (`backend/shared/helpers/utils.py`), but
registers the FULL active Dhan roster (never narrowed by `--account`)
before applying any account filter — see `_register_all_active_dhan_masks()`
below for why a filtered registration would silently compute the WRONG
ordinal-disambiguated mask (`D1####` vs `D2####`) for an account whose
first-2-character prefix collides with another active Dhan account's.

Dhan's raw API responses carry the account's own numeric `client_id`
inside each trade/ledger entry (e.g. a `dhanClientId` field — exact key
name UNVERIFIED against a live response, so several plausible spellings
are stripped defensively; see `_dhan_scrub_client_id()`). That raw numeric
id is never allowed into this table's `raw_row` JSONB column unmasked —
same invariant as every other log/alert/storage surface in this codebase
(see CLAUDE.md's account-masking campaign entry).

REPORT TYPES — only `tradebook` and `ledger` are populated here. Dhan has
no endpoint analogous to Kite Console's separate P&L-statement export
(realized P&L per symbol over a date range); a full FIFO/weighted-average
cost-basis derivation of one remains explicitly OUT OF SCOPE for this
change — `report_type='pnl'` rows are never written by this script, and
a future task could derive them from the `tradebook` rows this script
already writes.

RECONCILIATION (added 2026-11-28) — `get_dhan_tradebook_realized_pnl()` /
`reconcile_dhan_against_daily_book()` / `_dhan_run_reconciliation()` (see
their own docstrings, below the per-account orchestration section) ARE,
despite the paragraph above, a genuine — if deliberately approximate —
ground-truth check against `daily_book`, mirroring
`scripts.kite_console_pnl_sync.reconcile_against_daily_book()`. It is NOT
full FIFO: it sums Σsell_value − Σbuy_value per (account, symbol) from
already-ingested tradebook rows, restricted to symbols that are flat
(fully closed) across the queried rows, excluding and counting (never
silently including) any symbol that isn't. Run once, best-effort, at the
end of a successful `main()` call (unless `--ledger-only`).

INCREMENTAL DAILY MODE (added 2026-12-01) — `--mode sync` is now the
DEFAULT: with no explicit `--start`, the pull range starts the day after
the persisted "synced through" marker (`_DHAN_SYNC_MARKER_KEY`, stored via
the same `task_markers` settings category
`scripts.kite_console_pnl_sync.mark_synced_through()` uses for its own
marker — see `load_dhan_last_synced_through()` / `mark_dhan_synced_through()`),
falling back to `_DEFAULT_BACKFILL_START` on this process's first-ever run.
A bare invocation with no flags at all — the shape the daily scheduled job
runs — is therefore always safe: it never PERMANENTLY skips a day, and a
multi-day gap since the last marker (a missed run) is bridged in one go.
The marker itself is only ever advanced through `end - 1 day`, never
`end` (see the comment at the `mark_dhan_synced_through()` call site in
`main()` for why `end` defaults to `today`, a session not yet complete
when this job runs) — so a bare daily run DOES deliberately re-pull one
already-synced day (yesterday, from the prior run's own perspective) on
top of today's still-mostly-empty one every single time; the ingest/
upsert path is idempotent, so this costs an extra round-trip, never a
duplicate. `--mode backfill` is the explicit, marker-IGNORING one-time
full pull; it still advances the marker (through the same `end - 1 day`
rule) on success (an efficiency fix mirroring the Kite Console script's
own backfill branch). The marker is deliberately NOT advanced by a
`--ledger-only`/`--trades-only` (partial) run — see
`_dhan_full_run_succeeded()`'s own docstring. Reconciliation above now also
runs on a successful `sync`-mode run, not only `backfill` (same gate:
`exit_code == 0 and not args.ledger_only`).

ROW SHAPE — every row this script writes lands in the SAME
`broker_pnl_history` table Kite's own rows use, with `broker='dhan'`
(see that model's own column comment). `classify_instrument`,
`build_sync_row` and `ingest_rows` are imported directly from the
broker-agnostic `backend.api.algo.pnl_history` module (2026-11-28 —
no longer from the Kite script); `build_ledger_sync_row`,
`ingest_ledger_rows`, `validate_ledger_rows`, `alert_critical` and
`chunk_by_calendar_month` stay genuinely Kite-Console-scraper-authored
helpers and are still imported from `scripts.kite_console_pnl_sync`.
Either way, this script reuses them by IMPORTING, never copying — each Dhan raw
response is first mapped into the exact same Kite-CSV-shaped intermediate
dict (`symbol`/`trade_date`/`exchange`/`trade_type`/`quantity`/`price`/
`trade_id`/`order_id` for a trade; `particulars`/`posting_date`/`debit`/
`credit`/`net_balance` for a ledger entry) those shared functions already
expect, so a future schema or dedup-key change made to the Kite script's
own functions applies to Dhan rows for free.

UNVERIFIED AGAINST A LIVE ACCOUNT — no Dhan credentials were available
while building this (same constraint the operator brief itself flagged).
Every place a real-field-name assumption was made is called out in that
function's own docstring, most importantly:
  - `DhanBroker.trade_history()`'s own assumption that the paginated
    historical-trade endpoint returns the SAME per-trade shape as
    `get_trade_book()` (so it reuses `_normalise_trades()` unchanged).
  - `_dhan_ledger_entry_to_kite_shape()`'s guess at the ledger entry's
    free-text description field name (`narration` / `voucherdesc` /
    `vouchernumber`, tried in that order) — the aggregator
    (`_dhan_ledger_aggregate`) never needed this field, so there is no
    existing confirmed-live precedent for it in this codebase.
  - `dhanClientId` as the account-identifier key to scrub before storage
    (several spellings tried defensively — see `_dhan_scrub_client_id()`).
Building and unit-testing this code (with mocks) is this change's
deliverable; a real backfill run against a live Dhan account is a
deliberate follow-up, not attempted here.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.shared.helpers.ramboq_logger import get_logger  # noqa: E402

logger = get_logger(__name__)

# Reused, never copied — see module docstring. `ingest_rows`/`build_sync_row`
# come from the broker-agnostic module directly (2026-11-28) — no longer a
# Kite-script import for these two. The rest stay genuinely
# Kite-Console-scraper-authored and are still imported from that script.
from backend.api.algo.pnl_history import (  # noqa: E402
    build_sync_row,
    derive_dhan_realized_pnl_from_tradebook,
    ingest_rows,
    write_dhan_derived_pnl_rows,
)
from scripts.kite_console_pnl_sync import (  # noqa: E402
    alert_critical,
    alert_pnl_reconciliation_disagreement,
    build_ledger_sync_row,
    chunk_by_calendar_month,
    ingest_ledger_rows,
    validate_ledger_rows,
)

# A reasonable, operator-overridable guess (`--start`) at how far back a
# Dhan backfill should reach — NOT verified against the account's actual
# trading history start date, and not verified against any cap Dhan's own
# `get_trade_history` endpoint may impose on the requested range.
_DEFAULT_BACKFILL_START = date(2026, 4, 1)

# ---------------------------------------------------------------------------
# "Synced through" marker (added 2026-12-01) — mirrors
# `scripts.kite_console_pnl_sync.load_last_synced_through()` /
# `mark_synced_through()` exactly: same `task_markers` settings category,
# same `get_string`/`set_string` storage mechanism, distinct key. Unlike
# Kite's marker (which gates an expiry-TRIGGER detector — `should_sync_
# today()`), Dhan has no analogous per-expiry trigger concept, so this is
# simply "the last date a FULL (both tradebook + ledger) sync run covered
# through" — read by `--mode sync` (the default) to resolve an incremental
# `--start` when none is given explicitly.
# ---------------------------------------------------------------------------
_DHAN_SYNC_MARKER_KEY = "task_markers.dhan_pnl_sync_last_synced_date"


async def load_dhan_last_synced_through() -> "date | None":
    """Reads the persisted "synced through" marker. Returns `None` when no
    marker row exists yet (this process's first-ever `--mode sync` run, or
    a value that fails to parse as an ISO date) — a `None` is the SAFE
    "never synced before" signal, resolved by the caller to
    `_DEFAULT_BACKFILL_START`, never to an error.

    Fixed 2026-12-01 — this script runs as a FRESH OS subprocess on every
    invocation (`python -m scripts.dhan_pnl_sync`, spawned daily from
    `background.py:_run_pnl_sync_step()`), so `get_string()`'s in-process
    `_CACHE` is always empty here: a marker written by YESTERDAY's
    subprocess (a completely different process) is invisible to today's
    process until explicitly reloaded from the DB. Without this, every
    daily run silently fell back to "never synced before" and re-pulled
    the entire history from `_DEFAULT_BACKFILL_START` forever. `reload_cache()`
    is one cheap SELECT against the `settings` table — safe to call once
    per script invocation."""
    from backend.shared.helpers.settings import get_string, reload_cache
    await reload_cache()
    raw = get_string(_DHAN_SYNC_MARKER_KEY, "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


async def mark_dhan_synced_through(d: date) -> None:
    """Persist the "synced through" marker — same `task_markers` category
    `scripts.kite_console_pnl_sync.mark_synced_through()` uses for its own
    marker, distinct key."""
    from backend.shared.helpers.settings import set_string
    await set_string(_DHAN_SYNC_MARKER_KEY, d.isoformat(), category="task_markers")

# Dhan's (already Kite-mapped, via `_EXCHANGE_TO_DHAN`'s reverse) exchange
# string -> this table's own segment vocabulary. Deliberately NOT
# `backend.brokers.adapters.dhan._dhan_exchange_to_segment` /
# `_DHAN_SEGMENT_MAP` — those map to `daily_book`'s vocabulary
# ('equity' / 'commodity', F&O folded into 'equity'), a DIFFERENT
# vocabulary from this table's own ('equity' / 'derivatives' /
# 'commodities', matching `broker_pnl_history.segment`'s existing
# values and `scripts/kite_console_pnl_sync.py:_SEGMENT_FOR_EXCHANGE`).
_SEGMENT_FOR_DHAN_EXCHANGE: dict[str, str] = {
    "NSE": "equity", "BSE": "equity",
    "NFO": "derivatives", "BFO": "derivatives",
    "CDS": "derivatives", "BCD": "derivatives",
    "MCX": "commodities",  # NOT "derivatives" — matches the Kite script's
                            # own _SEGMENT_FOR_EXCHANGE["MCX"] == "commodities"
}


def _segment_for_exchange(exchange: "str | None") -> str:
    """Falls back to 'equity' for an unrecognised exchange string — the
    same conservative default `backend/brokers/adapters/dhan.py:
    _dhan_exchange_to_segment()` uses for its own (different) vocabulary."""
    return _SEGMENT_FOR_DHAN_EXCHANGE.get((exchange or "").strip().upper(), "equity")


# Plausible spellings for the account-identifier field Dhan embeds inside
# every trade/ledger entry. UNVERIFIED — see module docstring. Stripped
# defensively from every level of a raw payload before it reaches
# `raw_row` (JSONB), never stored unmasked.
_DHAN_CLIENT_ID_KEYS = ("dhanClientId", "dhan_client_id", "clientId", "client_id")


def _dhan_scrub_client_id(d: "dict | None") -> dict:
    """Pure — returns a shallow copy of `d` with every known
    account-identifier key removed. Never raises on a non-dict input
    (returns `{}`), since the caller always wants SOMETHING storable."""
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if k not in _DHAN_CLIENT_ID_KEYS}


def _dhan_trade_date_from_timestamp(ts: "str | None") -> "str | None":
    """Extracts a bare `YYYY-MM-DD` date string from a Dhan trade's
    `exchange_timestamp` field (as normalised by
    `backend.brokers.adapters.dhan._normalise_trades`), which may carry a
    full timestamp (`"YYYY-MM-DD HH:MM:SS"` or ISO-with-`T`) rather than a
    bare date. Returns `None` on anything unparseable — the caller
    (`_dhan_trade_to_kite_shape`) leaves `trade_date` empty rather than
    guessing, and the shared `validate_tradebook_rows`-style date check
    downstream (via `build_sync_row` -> `_parse_date_cell`) then simply
    can't parse it either, which is the same safe degrade `_parse_date_cell`
    already applies to any other unparseable date string."""
    if not ts:
        return None
    s = str(ts).strip()
    if len(s) < 10:
        return None
    candidate = s[:10]
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
        return candidate
    except ValueError:
        return None


def _dhan_trade_exchange(t: dict) -> "str | None":
    """Resolves the Kite-style exchange string ('NSE'/'BSE'/'NFO'/'BFO'/
    'MCX') for one normalised Dhan trade dict.

    Prefers deriving it from the ORIGINAL raw entry's `exchangeSegment`
    field (e.g. `"NSE_FNO"`), via the REVERSE of `backend.brokers.
    adapters.dhan._EXCHANGE_TO_DHAN` — this is the field Dhan's API
    actually encodes the equity-vs-F&O distinction in; the base
    `exchange` field alone (NSE/BSE/MCX) cannot distinguish an NFO trade
    from a plain NSE cash trade. Falls back to `_normalise_trades()`'s
    own already-set `exchange` key only when `exchangeSegment` is absent
    or doesn't map to anything known (e.g. a currency-derivatives
    segment this reverse map doesn't cover) — never raises either way."""
    try:
        from backend.brokers.adapters.dhan import _EXCHANGE_TO_DHAN
        reverse = {v: k for k, v in _EXCHANGE_TO_DHAN.items()}
        raw = t.get("_raw") or {}
        seg = str(raw.get("exchangeSegment") or "").strip().upper()
        if seg in reverse:
            return reverse[seg]
    except Exception:
        pass
    return t.get("exchange")


def dhan_trade_to_kite_shape(t: dict) -> dict:
    """Maps one ALREADY-NORMALISED Dhan trade dict (the shape
    `backend.brokers.adapters.dhan._normalise_trades()` / `DhanBroker.
    trade_history()` returns: `trade_id`, `order_id`, `tradingsymbol`,
    `exchange`, `transaction_type`, `quantity`, `average_price`,
    `exchange_timestamp`, `_raw`) into the Kite-CSV-shaped dict
    `backend.api.algo.pnl_history.build_sync_row()` expects (`symbol`,
    `trade_date`, `exchange`, `trade_type`, `quantity`, `price`,
    `trade_id`, `order_id`).

    Deliberately reuses `_normalise_trades()`'s own output UNCHANGED for
    every field EXCEPT `exchange` (see `_dhan_trade_exchange()`) rather
    than reading Dhan's raw per-trade fields a second time — that
    function already applies the MCX lot->contract conversion (via
    `_DHAN_LOT_BY_SECURITY`) and the Dhan->Kite tradingsymbol translation
    (`_dhan_to_kite_symbol`), and duplicating either here would risk the
    two copies drifting.

    The original Dhan trade object (`t["_raw"]`, scrubbed of any
    account-identifier field) is preserved under `_dhan_raw` so the
    stored `raw_row` carries the same key shape a Kite tradebook row's
    `raw_row` does NOT need to carry (Kite's own CSV row IS the raw row)
    — a future read-side consumer that wants the untranslated Dhan fields
    can still find them, scrubbed, at one predictable key regardless of
    which broker wrote the row."""
    return {
        "symbol": t.get("tradingsymbol"),
        "exchange": _dhan_trade_exchange(t),
        "trade_type": t.get("transaction_type"),
        "quantity": t.get("quantity"),
        "price": t.get("average_price"),
        "trade_date": _dhan_trade_date_from_timestamp(t.get("exchange_timestamp")),
        "trade_id": t.get("trade_id"),
        "order_id": t.get("order_id"),
        "_dhan_raw": _dhan_scrub_client_id(t.get("_raw")),
    }


# Dhan's own `narration` field for the two balance-sentinel rows is
# ALL-CAPS ("OPENING BALANCE" / "CLOSING BALANCE") — confirmed live,
# 2026-11-30 (DH3747, April 2026). `kite_console_pnl_sync.
# validate_ledger_rows()`'s sentinel exemption matches the exact
# Kite-cased literal strings ("Opening Balance" / "Closing Balance"),
# so an ALL-CAPS match must be normalized to that exact literal, not
# just title-cased, before being returned — an explicit map (not
# `.title()`) so the match can never silently drift from the
# validator's own literal tuple.
_DHAN_LEDGER_SENTINEL_PARTICULARS = {
    "OPENING BALANCE": "Opening Balance",
    "CLOSING BALANCE": "Closing Balance",
}


def _dhan_ledger_particulars(e: dict) -> str:
    """Best-effort free-text description for one raw Dhan ledger entry.
    Field names confirmed live, 2026-11-30 — see module docstring.
    Tries, in order, `narration` / `voucherdesc` / `vouchernumber`, then
    falls back to a generated, never-empty string (`validate_ledger_rows()`
    flags an empty `particulars` as malformed, so this must never return
    "").

    A matched value is normalized via `_DHAN_LEDGER_SENTINEL_PARTICULARS`
    when it is one of Dhan's own ALL-CAPS balance-sentinel narrations,
    keyed on a whitespace-collapsed, uppercased form so stray internal/
    leading/trailing whitespace in Dhan's own field can never break the
    validator's literal-tuple match."""
    for key in ("narration", "voucherdesc", "vouchernumber"):
        val = (e.get(key) or "").strip() if isinstance(e.get(key), str) else e.get(key)
        if val:
            val = str(val)
            canon = _DHAN_LEDGER_SENTINEL_PARTICULARS.get(" ".join(val.split()).upper())
            return canon if canon else val
    return f"Dhan ledger entry ({e.get('voucherdate') or 'unknown date'})"


def dhan_ledger_entry_to_kite_shape(e: dict) -> dict:
    """Maps one RAW Dhan ledger entry (as returned by `DhanBroker.
    ledger_entries_raw()` — the unaggregated sibling of `funds_ledger()`,
    fields `voucherdate`/`exchange`/`debit`/`credit`/`runbal` confirmed
    via `_dhan_ledger_aggregate()`'s own existing, tested parsing) into
    the Kite-ledger-CSV-shaped dict `build_ledger_sync_row()` /
    `validate_ledger_rows()` expect (`particulars`, `posting_date`,
    `debit`, `credit`, `net_balance`).

    `posting_date` is reused via `backend.brokers.adapters.dhan.
    _parse_dhan_date()` (the SAME parser `_dhan_ledger_aggregate()` already
    relies on for this exact field — handles DD/MM/YYYY, ISO date, and the
    real `"MMM DD, YYYY"` format confirmed live on `ledger_entries_raw()`),
    not a second, independent date parser — then re-rendered as a bare ISO
    string so the Kite-shaped `_parse_date_cell()` (which only understands
    string dates, not `datetime.date` objects) can parse it back downstream.

    A sentinel row's `posting_date` is forced to `None` regardless of what
    its own (placeholder) `voucherdate` parses to. Dhan's "OPENING
    BALANCE"/"CLOSING BALANCE" sentinel rows carry a real, parseable
    placeholder date (`"Jan 01, 1970"`, confirmed live 2026-11-30) —
    unlike Kite Console's own dateless sentinel rows. `build_ledger_sync_
    row()` filters a sentinel row OUT by `posting_date is None`, not by
    `particulars`, so leaving a parsed 1970-01-01 date on a Dhan sentinel
    would make that function wrongly build and ingest a real ledger row
    dated 1970-01-01. Forcing `posting_date = None` here makes the Dhan
    sentinel match Kite's own dateless sentinel shape end-to-end, entirely
    inside this mapper — no change to either shared function."""
    from backend.brokers.adapters.dhan import _parse_dhan_date

    particulars = _dhan_ledger_particulars(e)
    is_sentinel = particulars in _DHAN_LEDGER_SENTINEL_PARTICULARS.values()
    posting = None if is_sentinel else _parse_dhan_date(e.get("voucherdate"))
    return {
        "particulars": particulars,
        "posting_date": posting.isoformat() if posting else None,
        "debit": e.get("debit"),
        "credit": e.get("credit"),
        "net_balance": e.get("runbal"),
        "_dhan_raw": _dhan_scrub_client_id(e),
    }


# ---------------------------------------------------------------------------
# Active-account loading + mask registration
# ---------------------------------------------------------------------------

async def load_active_dhan_accounts(account_filter: "list[str] | None" = None) -> list:
    """Active Dhan `BrokerAccount` rows. Mirrors `scripts.
    kite_console_pnl_sync.load_active_kite_accounts()` exactly, filtered
    to `broker_id == 'dhan'` instead of Kite's `('zerodha_kite', 'kite')`
    pair (confirmed via `backend/brokers/connections.py`'s own
    `rebuild_from_db()` — every live Dhan-branch check there compares
    against the single literal `'dhan'`)."""
    from backend.api.database import shared_async_session
    from backend.api.models import BrokerAccount
    from sqlalchemy import select

    async with shared_async_session() as s:
        rows = (await s.execute(
            select(BrokerAccount).where(
                BrokerAccount.is_active.is_(True),
                BrokerAccount.broker_id == "dhan",
            )
        )).scalars().all()
    if account_filter:
        wanted = set(account_filter)
        rows = [r for r in rows if r.account in wanted]
    return list(rows)


def _register_all_active_dhan_masks(all_rows: list) -> None:
    """Registers the FULL active Dhan roster's mask — see module
    docstring for why this must never be called with an `--account`
    -filtered subset. `register_accounts()`'s ordinal-disambiguation
    (`D1####` / `D2####`) is decided purely by sorting accounts that
    collide on their own first-2-character prefix; since every active
    Dhan account shares the 'DH' prefix by construction, a filtered call
    (e.g. `--account DH6847` alone) would see NO collision at all and
    mint the WRONG mask (`DH####`, not `D2####`) — silently diverging
    from the mask the live app, and the read side's own Dhan rows, use
    for that exact account."""
    from backend.shared.helpers.utils import register_accounts

    client_ids = {r.account: r.client_id for r in all_rows if r.client_id}
    register_accounts([r.account for r in all_rows], client_ids=client_ids)


# ---------------------------------------------------------------------------
# Per-account orchestration
# ---------------------------------------------------------------------------

@dataclass
class DhanSyncOutcome:
    account: str
    ok: bool
    trades_ingested: int = 0
    ledger_ingested: int = 0
    reason: str = ""
    segment_errors: "list[str]" = field(default_factory=list)


async def _sync_account_trades(
    broker: Any, masked_account: str, start: date, end: date,
) -> "tuple[int, list[str]]":
    """Pulls + ingests tradebook rows for one account across every
    calendar-month chunk of `[start, end]`. Returns
    `(rows_ingested, [error strings])` — a per-chunk failure is recorded
    and the loop continues with the next chunk (same "one bad chunk never
    aborts the whole account" posture as the Kite script's own
    `_scrape_segment_chunks`), rather than aborting the whole backfill on
    one transient API hiccup."""
    from backend.api.database import async_session

    total = 0
    errors: "list[str]" = []
    for c_start, c_end in chunk_by_calendar_month(start, end):
        try:
            trades = await asyncio.to_thread(
                broker.trade_history, c_start.isoformat(), c_end.isoformat(),
            )
        except Exception as e:
            errors.append(f"tradebook {c_start}..{c_end}: {e}")
            continue
        if not trades:
            continue
        by_segment: "dict[str, list[dict]]" = {}
        for t in trades:
            mapped = dhan_trade_to_kite_shape(t)
            by_segment.setdefault(_segment_for_exchange(mapped.get("exchange")), []).append(mapped)
        for segment, rows in by_segment.items():
            try:
                async with async_session() as s:
                    n = await ingest_rows(
                        s, masked_account, segment, "tradebook", rows,
                        pull_start=c_start, pull_end=c_end, broker="dhan",
                    )
                total += n
            except Exception as e:
                errors.append(f"tradebook ingest {segment} {c_start}..{c_end}: {e}")
    return total, errors


async def _sync_account_ledger(
    broker: Any, masked_account: str, start: date, end: date,
) -> "tuple[int, list[str]]":
    """Pulls + ingests ledger rows for one account across every
    calendar-month chunk of `[start, end]`. Each chunk's mapped rows are
    validated via the shared `validate_ledger_rows()` BEFORE ingestion —
    a row dated outside the chunk's own range raises `ReportValidationError`
    there, which this function records as a chunk-scoped error rather than
    letting it reach `ingest_ledger_rows()`'s DELETE-then-insert (a
    mis-dated row landing outside the DELETE's own window would never be
    cleaned up by a later re-pull, silently accumulating)."""
    from backend.api.database import async_session
    from scripts.kite_console_pnl_sync import ReportValidationError

    total = 0
    errors: "list[str]" = []
    for c_start, c_end in chunk_by_calendar_month(start, end):
        try:
            entries = await asyncio.to_thread(
                broker.ledger_entries_raw, c_start.isoformat(), c_end.isoformat(),
            )
        except Exception as e:
            errors.append(f"ledger {c_start}..{c_end}: {e}")
            continue
        rows = [dhan_ledger_entry_to_kite_shape(e) for e in (entries or [])]
        try:
            validate_ledger_rows(rows, start=c_start, end=c_end, allow_empty=True)
        except ReportValidationError as e:
            errors.append(f"ledger validation {c_start}..{c_end}: {e}")
            continue
        try:
            async with async_session() as s:
                n = await ingest_ledger_rows(
                    s, masked_account, rows,
                    pull_start=c_start, pull_end=c_end, broker="dhan",
                )
            total += n
        except Exception as e:
            errors.append(f"ledger ingest {c_start}..{c_end}: {e}")
    return total, errors


async def sync_account(row, *, start: date, end: date, ledger_only: bool = False,
                        trades_only: bool = False) -> DhanSyncOutcome:
    """Orchestrates one account's backfill: resolve its `Broker` via
    `registry.get_broker()` (never a bespoke connection — see module
    docstring), then pull+ingest tradebook and ledger for `[start, end]`.

    Best-effort per account: an exception resolving the broker itself
    (e.g. the account isn't loaded in conn_service) fails that ONE
    account and is reported via the returned `DhanSyncOutcome`, mirroring
    the Kite script's own `main()` per-account try/except — one
    misconfigured account must never abort the whole batch."""
    from backend.brokers.registry import get_broker
    from backend.shared.helpers.utils import mask_account

    masked = mask_account(row.account)
    try:
        broker = get_broker(row.account)
    except Exception as e:
        return DhanSyncOutcome(account=masked, ok=False, reason=f"get_broker failed: {e}")

    # Best-effort MCX lot-size cache warm-up (see module docstring's
    # "UNVERIFIED" section). `trade_history()` (2026-11-27, revised same
    # day) already calls `_ensure_dhan_instruments()` itself and never
    # stores a known-possibly-wrong MCX quantity — an unresolved
    # security_id (not in the live master AND not resolvable via the
    # commodity-root fallback) is SKIPPED and reported via one
    # aggregated CRITICAL log per `trade_history()` call, never a
    # silently-wrong stored number. This call is therefore now a
    # belt-and-suspenders warm-up only, not the thing standing between a
    # cold cache and a wrong quantity — never treated as fatal if it
    # fails.
    try:
        await asyncio.to_thread(broker.instruments, "MCX")
    except Exception as e:
        logger.debug("dhan_pnl_sync: MCX instruments warm-up failed for %s: %s", masked, e)

    trades_n = 0
    ledger_n = 0
    errors: "list[str]" = []
    if not ledger_only:
        trades_n, trade_errors = await _sync_account_trades(broker, masked, start, end)
        errors.extend(trade_errors)
    if not trades_only:
        ledger_n, ledger_errors = await _sync_account_ledger(broker, masked, start, end)
        errors.extend(ledger_errors)

    return DhanSyncOutcome(
        account=masked, ok=not errors,
        trades_ingested=trades_n, ledger_ingested=ledger_n,
        segment_errors=errors,
    )


# ---------------------------------------------------------------------------
# Reconciliation — mirrors `scripts.kite_console_pnl_sync.
# reconcile_against_daily_book()` / `alert_pnl_reconciliation_disagreement()`
# for Dhan, reusing their SHARED, broker-agnostic core
# (`_reconcile_ground_truth_against_daily_book()` / `compare_pnl_groups()`
# / `_build_reconciliation_alert()` / `alert_pnl_reconciliation_disagreement()`
# itself) rather than a second, independent comparator or sender. The one
# genuinely Dhan-specific piece is the GROUND TRUTH SOURCE below — Dhan has
# no broker-reported P&L-statement export analogous to Kite Console's
# scrape (see module docstring's "REPORT TYPES" section: `report_type='pnl'`
# rows are never written for Dhan), so it is derived from this script's own
# already-ingested tradebook rows instead.
# ---------------------------------------------------------------------------

# Tolerance for treating one (account, symbol)'s queried tradebook rows as
# genuinely FLAT (fully closed) — i.e. Σbuy_qty == Σsell_qty. Quantities
# here are already-converted CONTRACT counts (see
# `get_dhan_tradebook_realized_pnl()`'s own docstring), stored as float-
# cast `Numeric` columns, so a tiny float epsilon absorbs Decimal/float
# round-trip noise without masking a genuinely still-open leg (which would
# differ by at least one whole contract, many orders of magnitude larger
# than this).
_DHAN_RECON_FLAT_QTY_EPSILON = 1e-6


async def get_dhan_tradebook_realized_pnl(
    account: "str | None" = None, start: "date | None" = None, end: "date | None" = None,
) -> dict:
    """Derives an APPROXIMATE realized-P&L ground truth for Dhan from
    THIS SCRIPT'S OWN already-ingested `broker_pnl_history` tradebook
    rows (`broker='dhan'`, `report_type='tradebook'`) — NOT full
    FIFO-matched realized P&L (that remains explicitly out of scope; see
    module docstring's "REPORT TYPES" section), but
    Σsell_value − Σbuy_value per (account, symbol), restricted to symbols
    that are genuinely FLAT across the queried rows
    (`abs(Σbuy_qty − Σsell_qty) <= _DHAN_RECON_FLAT_QTY_EPSILON`). A
    non-flat symbol (still carries an open leg over the queried rows) is
    EXCLUDED, counted, and returned under `excluded_symbols`/
    `excluded_count` — never silently included with a wrong realized
    figure derived from a mix of closed and still-open cost basis.

    MCX LOT->CONTRACT CONVERSION — CONFIRMED, NOT ASSUMED: `buy_value`/
    `sell_value` are `qty * price`
    (`backend.api.algo.pnl_history._fill_fields_for_row()`), where `qty`
    is `build_sync_row()`'s own `row["quantity"]`
    (`backend.api.algo.pnl_history.build_sync_row()`, via
    `_parse_float_cell(row.get("quantity"))`). For a Dhan MCX trade, that
    `row["quantity"]` is `dhan_trade_to_kite_shape()`'s passthrough of
    the ALREADY-NORMALISED Dhan trade's own `t["quantity"]`
    (`dhan_trade_to_kite_shape()`'s own docstring — deliberately reused
    UNCHANGED rather than re-read from Dhan's raw per-trade fields a
    second time), which in turn is `_normalise_trades(strict_mcx_lot=True)`'s
    own `_tq` (`backend/brokers/adapters/dhan.py`) AFTER its
    lot->contract multiplication (`_tq *= _ls` / `_tq *= _root_ls`) has
    already run — confirmed by reading all three functions in this one
    call chain, not assumed from the historical MCX lot-size bug fix
    alone. So a Dhan MCX round-trip's `buy_value`/`sell_value`, and
    therefore this function's `realized` figure, are already in
    CONTRACT units, matching `daily_book`'s own convention. See
    `backend/tests/test_dhan_pnl_reconciliation.py::TestMcxUnitsAlreadyConverted`
    for the explicit end-to-end regression covering this exact chain —
    confirmed to fail (computing a ~100x-too-small realized figure) when
    `_normalise_trades(strict_mcx_lot=False)` is substituted in, i.e.
    when the lot->contract step is skipped.

    UNBOUNDED BY DEFAULT (`start`/`end` both `None` — the way
    `_dhan_run_reconciliation()` below calls this): "flat" then means
    genuinely fully closed across the ENTIRE ingested tradebook history
    for that (account, symbol), not merely within an arbitrary window —
    so the carry-over ambiguity described next does not arise for the
    intended, default usage (a backfill range covering the symbol's
    whole life).

    KNOWN RESIDUAL when `start`/`end` DO narrow the query (flagged, not
    fixed here — a deliberate scope decision, not an oversight): "flat
    within the window" is not the same as "flat at window start". A
    position opened before `start` and only partly closed inside
    `[start, end]` can look flat here by coincidence (e.g. long 1
    contract before the window, then one SELL and one BUY inside it)
    while still carrying pre-window cost basis this function cannot see.
    Detecting that would need cross-checking `daily_book`'s own qty as
    of `start` — a second query shape this function doesn't otherwise
    need, deliberately left for a future task.

    Returns the same shape `backend.api.algo.pnl_history.
    get_accumulated_pnl()`'s `by_account_root_expiry` dict, plus an
    explicit exclusion count (no equivalent exists on the Kite side,
    since its ground truth has no such exclusion step):
        {"by_account_root_expiry": {(account, symbol_root, expiry): pnl, ...},
         "overall_total": float,
         "excluded_count": int, "excluded_symbols": [(account, symbol), ...]}
    """
    from sqlalchemy import select, and_
    from backend.api.models import BrokerPnlHistory
    from backend.api.database import async_session
    from backend.shared.helpers.utils import mask_account

    T = BrokerPnlHistory
    filters = [T.broker == "dhan", T.report_type == "tradebook"]
    if account:
        filters.append(T.account == mask_account(account))
    if start:
        filters.append(T.trade_date >= start)
    if end:
        filters.append(T.trade_date <= end)

    async with async_session() as session:
        result = await session.execute(
            select(
                T.account, T.symbol, T.symbol_root, T.expiry,
                T.buy_qty, T.sell_qty, T.buy_value, T.sell_value,
            ).where(and_(*filters))
        )
        rows = result.all()

    per_symbol: "dict[tuple, dict]" = {}
    for acct, symbol, root, exp, buy_qty, sell_qty, buy_value, sell_value in rows:
        key = (acct, symbol)
        entry = per_symbol.setdefault(key, {
            "root": None, "expiry": None,
            "buy_qty": 0.0, "sell_qty": 0.0,
            "buy_value": 0.0, "sell_value": 0.0,
        })
        entry["buy_qty"] += float(buy_qty or 0.0)
        entry["sell_qty"] += float(sell_qty or 0.0)
        entry["buy_value"] += float(buy_value or 0.0)
        entry["sell_value"] += float(sell_value or 0.0)
        # root/expiry are deterministic per symbol (classify_instrument()
        # is a pure function of the symbol string alone), so every row
        # for one symbol agrees — this just tolerates a hypothetical
        # null on one row rather than requiring every row to carry it.
        if entry["root"] is None and root is not None:
            entry["root"] = root
        if entry["expiry"] is None and exp is not None:
            entry["expiry"] = exp

    by_account_root_expiry: "dict[tuple, float]" = {}
    overall_total = 0.0
    excluded_symbols: "list[tuple]" = []
    for (acct, symbol), e in per_symbol.items():
        if abs(e["buy_qty"] - e["sell_qty"]) > _DHAN_RECON_FLAT_QTY_EPSILON:
            excluded_symbols.append((acct, symbol))
            continue
        realized = e["sell_value"] - e["buy_value"]
        root = e["root"] or (symbol or "").upper()
        gkey = (acct, root, e["expiry"])
        by_account_root_expiry[gkey] = by_account_root_expiry.get(gkey, 0.0) + realized
        overall_total += realized

    return {
        "by_account_root_expiry": by_account_root_expiry,
        "overall_total": overall_total,
        "excluded_count": len(excluded_symbols),
        "excluded_symbols": excluded_symbols,
    }


async def reconcile_dhan_against_daily_book(
    account: "str | None" = None, start: "date | None" = None, end: "date | None" = None,
) -> dict:
    """Dhan equivalent of `scripts.kite_console_pnl_sync.
    reconcile_against_daily_book()` — reuses that script's SAME, now-
    shared comparison core (`_reconcile_ground_truth_against_daily_book()`
    / `compare_pnl_groups()`), never a second, independent comparator,
    with Dhan's own derived ground truth
    (`get_dhan_tradebook_realized_pnl()`) in place of Kite's
    broker-scraped P&L statement. Adds `excluded_count`/
    `excluded_symbols` onto the returned summary — absent from Kite's
    own summary shape, since its ground truth has no equivalent
    exclusion step."""
    from scripts.kite_console_pnl_sync import _reconcile_ground_truth_against_daily_book

    ground_truth = await get_dhan_tradebook_realized_pnl(account=account, start=start, end=end)
    summary = await _reconcile_ground_truth_against_daily_book(
        ground_truth["by_account_root_expiry"],
        account=account, start=start, end=end,
    )
    summary["excluded_count"] = ground_truth["excluded_count"]
    summary["excluded_symbols"] = ground_truth["excluded_symbols"]
    return summary


async def _dhan_run_reconciliation() -> None:
    """Best-effort reconciliation summary, run once after a successful
    backfill — never raises, never blocks the real sync outcome.
    Mirrors `scripts.kite_console_pnl_sync.main()`'s own post-backfill
    reconciliation call (same unbounded, no-account/no-date-filter
    invocation — see `get_dhan_tradebook_realized_pnl()`'s own
    docstring for why calling it unbounded is also the one that avoids
    its documented carry-over-ambiguity residual). Extracted out of
    `main()` to keep that function's own complexity under this
    project's CC gate."""
    try:
        summary = await reconcile_dhan_against_daily_book()
        logger.info(
            "dhan_pnl_sync: reconciliation: %d group(s) compared, %d "
            "discrepancy/discrepancies found (%d missing, %d disagree); "
            "%d symbol(s) excluded as not-yet-flat",
            summary["groups_compared"], summary["discrepancy_count"],
            summary["missing_count"], summary["disagree_count"],
            summary.get("excluded_count", 0),
        )
        await alert_pnl_reconciliation_disagreement(
            summary,
            title_prefix="Dhan P&L reconciliation",
            source_name="Dhan P&L sync",
        )
    except Exception:
        logger.exception("dhan_pnl_sync: reconciliation summary failed (non-fatal)")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--mode", choices=("sync", "backfill", "derive-pnl"), default="sync",
        help="'sync' (DEFAULT, added 2026-12-01) is the ONGOING incremental "
             "daily pull: with no explicit --start, the range starts the day "
             "after the persisted 'synced through' marker "
             f"({_DHAN_SYNC_MARKER_KEY}), or {_DEFAULT_BACKFILL_START.isoformat()} "
             "when no marker exists yet (this process's first-ever run) — so a "
             "bare invocation with no flags at all is always safe: it never "
             "re-pulls an already-covered range, and a multi-day gap since the "
             "last marker (a missed run) is bridged in one go, through --end "
             "(default: today). On a successful FULL run (not --ledger-only / "
             "--trades-only — see those flags' own help), the marker advances "
             "to --end. 'backfill' is the explicit, marker-IGNORING one-time "
             f"full historical pull (default start unchanged: "
             f"{_DEFAULT_BACKFILL_START.isoformat()}) — it still advances the "
             "marker on a successful full run too (an efficiency fix mirroring "
             "the Kite Console script's own backfill branch: without it, the "
             "FIRST ongoing 'sync' run after a one-time 'backfill' would "
             "immediately re-pull the whole backfilled range again). "
             "'derive-pnl' (2026-11-30) runs the FIFO realized-P&L derivation "
             "over ALREADY-INGESTED tradebook rows — no broker call, no "
             "Connections() bootstrap, and no interaction with the 'synced "
             "through' marker. See `backend.api.algo.pnl_history`'s "
             "'Dhan-only: realized P&L derived via FIFO' section for the full "
             "design, including the 4 correctness gaps it addresses.",
    )
    p.add_argument(
        "--account", action="append", default=None,
        help="Restrict to one or more account codes (repeatable). "
             "Default: every active Dhan account. Narrows which "
             "accounts are SYNCED — mask registration still always sees "
             "the full active roster first (see module docstring).",
    )
    p.add_argument(
        "--start", type=lambda s: date.fromisoformat(s), default=None,
        help="Pull start date (YYYY-MM-DD). Explicit --start always wins over "
             "'sync' mode's marker-derived default and over 'backfill' mode's "
             f"own default ({_DEFAULT_BACKFILL_START.isoformat()}).",
    )
    p.add_argument(
        "--end", type=lambda s: date.fromisoformat(s), default=None,
        help="Backfill end date (YYYY-MM-DD). Default: today (IST).",
    )
    p.add_argument(
        "--ledger-only", action="store_true",
        help="Pull only the ledger, skipping the tradebook entirely. A "
             "successful --ledger-only run does NOT advance the 'synced "
             "through' marker — it covered only one of the two surfaces, so "
             "the next full run must still re-cover this exact range for the "
             "tradebook it skipped.",
    )
    p.add_argument(
        "--trades-only", action="store_true",
        help="Pull only the tradebook, skipping the ledger entirely. Same "
             "marker-non-advancement rule as --ledger-only, for the ledger "
             "surface it skipped.",
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Resolve accounts and the date range, print the plan, and "
             "exit without calling any broker or touching the database.",
    )
    p.add_argument(
        "--write", action="store_true",
        help="--mode derive-pnl only. Without this flag (the default), "
             "derive-pnl COMPUTES and PRINTS the result (including every "
             "gap it hit) but writes nothing — a brand-new, correctness-"
             "sensitive derivation is meant to be reviewed before its "
             "numbers land in `broker_pnl_history`. With --write, the "
             "result is persisted as `report_type='pnl_derived'` rows "
             "(never `'pnl'` — see `write_dhan_derived_pnl_rows()`'s own "
             "docstring).",
    )
    return p


async def _run_derive_pnl_mode(args) -> int:
    """`--mode derive-pnl` — runs the FIFO realized-P&L derivation over
    already-ingested tradebook rows and prints the result, including
    every gap it hit (see `backend.api.algo.pnl_history`'s "Dhan-only:
    realized P&L derived via FIFO" section for the full design). Writes
    `report_type='pnl_derived'` rows ONLY when `--write` is passed —
    see `_build_arg_parser()`'s own `--write` help text for why the
    default is print-only. Makes NO broker call (no `Connections()`
    bootstrap) — pure DB + OHLCV `db_only=True` reads."""
    import json
    from backend.api.database import async_session

    wanted = set(args.account) if args.account else None

    if args.dry_run:
        # Honour --dry-run's documented contract ("... without calling
        # any broker or touching the database") even though derive-pnl
        # never calls a broker and is already read-only by default.
        print(json.dumps({
            "mode": "derive-pnl", "accounts": sorted(wanted) if wanted else "all active Dhan accounts",
            "write": args.write,
        }, indent=2))
        return 0

    results = {}
    if wanted:
        for acct in wanted:
            one = await derive_dhan_realized_pnl_from_tradebook(account=acct)
            results.setdefault("by_account", {}).update(one["by_account"])
            results.setdefault("groups", []).extend(one["groups"])
            results.setdefault("gaps", []).extend(one["gaps"])
            results["as_of"] = one["as_of"]
    else:
        results = await derive_dhan_realized_pnl_from_tradebook()

    print(json.dumps({
        "as_of": results.get("as_of").isoformat() if results.get("as_of") else None,
        "by_account": results.get("by_account", {}),
        "group_count": len(results.get("groups", [])),
        "gap_count": len(results.get("gaps", [])),
        "gaps": results.get("gaps", []),
    }, indent=2, default=str))

    if results.get("gaps"):
        logger.warning(
            "dhan_pnl_sync derive-pnl: %d gap(s) encountered — never silently "
            "excluded without being reported: %s",
            len(results["gaps"]), results["gaps"],
        )

    if args.write:
        accounts_written = sorted(set(g["account"] for g in results.get("groups", [])))
        for masked_account in accounts_written:
            async with async_session() as session:
                n = await write_dhan_derived_pnl_rows(session, masked_account, results["groups"])
            logger.info(
                "dhan_pnl_sync derive-pnl: wrote %d pnl_derived row(s) for %s",
                n, masked_account,
            )
    else:
        logger.info("dhan_pnl_sync derive-pnl: --write not passed — nothing written")

    return 0


async def _resolve_dhan_pull_range(
    args, today: date,
) -> "tuple[date, date, date | None]":
    """Resolves `(start, end, last_synced_through)` for 'sync'/'backfill'
    mode. Extracted out of `main()` to keep that function's own
    complexity under this project's CC gate — a pure/async leaf with one
    settings read and no other side effects, directly unit-testable.

    'sync' (the default) resolves its own start from the persisted
    "synced through" marker, falling back to `_DEFAULT_BACKFILL_START` on
    this process's first-ever run (no marker row yet) — see
    `load_dhan_last_synced_through()`'s own docstring. 'backfill' always
    ignores the marker for its own start (explicit, one-time full pull).
    An explicit `--start`/`--end` always wins over either default."""
    last_synced: "date | None" = None
    if args.mode == "sync":
        last_synced = await load_dhan_last_synced_through()
        default_start = (
            last_synced + timedelta(days=1) if last_synced is not None
            else _DEFAULT_BACKFILL_START
        )
    else:
        default_start = _DEFAULT_BACKFILL_START
    start = args.start or default_start
    end = args.end or today
    return start, end, last_synced


def _dhan_dry_run_payload(
    args, target_rows: "list", start: date, end: date, last_synced: "date | None",
) -> dict:
    """Pure builder for `--dry-run`'s printed plan — extracted alongside
    `_resolve_dhan_pull_range()` for the same CC-gate reason."""
    from backend.shared.helpers.utils import mask_account
    return {
        "mode": args.mode,
        "accounts": [mask_account(r.account) for r in target_rows],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "ledger_only": args.ledger_only,
        "trades_only": args.trades_only,
        "last_synced_through": last_synced.isoformat() if last_synced else None,
    }


def _dhan_full_run_succeeded(args, exit_code: int) -> bool:
    """True only for a successful FULL run (both tradebook and ledger
    were in scope this invocation) — gates "synced through" marker
    advancement. See `_build_arg_parser()`'s `--ledger-only`/
    `--trades-only` help text for why a partial run must never advance
    the marker: it covered only one of the two surfaces, so the next
    full run must still re-cover this exact range for the surface this
    run skipped."""
    return exit_code == 0 and not args.ledger_only and not args.trades_only


async def main(argv: "list[str] | None" = None) -> int:
    import json
    from backend.brokers.connections import Connections
    from backend.shared.helpers.date_time_utils import timestamp_indian

    args = _build_arg_parser().parse_args(argv)
    if args.ledger_only and args.trades_only:
        logger.error("dhan_pnl_sync: --ledger-only and --trades-only are mutually exclusive")
        return 1

    if args.mode == "derive-pnl":
        return await _run_derive_pnl_mode(args)

    all_rows = await load_active_dhan_accounts()
    _register_all_active_dhan_masks(all_rows)

    wanted = set(args.account) if args.account else None
    target_rows = [r for r in all_rows if wanted is None or r.account in wanted]

    today = timestamp_indian().date()
    start, end, last_synced = await _resolve_dhan_pull_range(args, today)

    if args.dry_run:
        print(json.dumps(
            _dhan_dry_run_payload(args, target_rows, start, end, last_synced),
            indent=2,
        ))
        return 0

    if not target_rows:
        logger.warning("dhan_pnl_sync: no active Dhan accounts to sync")
        return 0

    if start > end:
        # Only reachable with an operator-supplied inverted explicit range
        # (an explicit `--end` earlier than the marker-derived `start`) —
        # never an error, never a silent no-op: logged, and the marker is
        # left untouched. NOTE (2026-12-01): a bare, no-flags second
        # same-day 'sync' run no longer short-circuits here — the marker
        # now advances only through `end - 1 day` (see the comment at the
        # `mark_dhan_synced_through()` call below for why), so `start`
        # resolves to `end` itself on a same-day rerun, not past it. That
        # rerun harmlessly re-pulls today's still-mostly-empty range again
        # (idempotent upsert) rather than short-circuiting — intentional.
        logger.info(
            "dhan_pnl_sync: resolved range is empty (start %s > end %s) — "
            "already synced through; nothing to do",
            start, end,
        )
        return 0

    # Populate `Connections`/the broker registry so `get_broker()` can
    # resolve — see module docstring. Best-effort: a failure here still
    # lets `get_broker()` raise its own clear error per account below,
    # rather than this script crashing outright before any account is
    # even attempted.
    try:
        await Connections().rebuild_from_db()
    except Exception as e:
        logger.warning("dhan_pnl_sync: Connections().rebuild_from_db() failed: %s", e)

    exit_code = 0
    for row in target_rows:
        try:
            outcome = await sync_account(
                row, start=start, end=end,
                ledger_only=args.ledger_only, trades_only=args.trades_only,
            )
        except Exception as e:  # one account's crash never aborts the batch
            from backend.shared.helpers.utils import mask_account
            masked = mask_account(row.account)
            logger.exception("dhan_pnl_sync: unexpected failure for %s", masked)
            await alert_critical(
                "Dhan P&L sync crashed", masked, detail=str(e),
                source_name="Dhan P&L sync",
                alert_event="dhan_pnl_sync_failed",
            )
            exit_code = 1
            continue
        if not outcome.ok:
            exit_code = 1
            logger.warning(
                "dhan_pnl_sync: %s completed with errors: %s",
                outcome.account, outcome.segment_errors,
            )
            await alert_critical(
                "Dhan P&L sync had chunk failures", outcome.account,
                detail="; ".join(outcome.segment_errors[:5]),
                source_name="Dhan P&L sync",
                alert_event="dhan_pnl_sync_failed",
                action_required=False,
            )
        else:
            logger.info(
                "dhan_pnl_sync: %s ok — %d trade row(s), %d ledger row(s)",
                outcome.account, outcome.trades_ingested, outcome.ledger_ingested,
            )

    # Advance the "synced through" marker on a successful FULL run only
    # (both 'sync' and 'backfill' — mirrors the Kite Console script's own
    # "backfill also marks the marker" efficiency fix, so the FIRST
    # ongoing 'sync' after a one-time 'backfill' doesn't immediately
    # re-pull the whole backfilled range again). Deliberately gated on
    # `not args.ledger_only and not args.trades_only`: a partial run has
    # NOT synced both surfaces, so the next full run must still re-cover
    # this exact range for whichever surface this run skipped — advancing
    # the marker here would silently let that gap slip past the next
    # run's own `start` floor.
    #
    # Fixed 2026-12-01 — marks through `end - 1 day`, never `end` itself.
    # `end` defaults to `today` (see `_resolve_dhan_pull_range()`), and
    # this job runs BEFORE today's own trading session (09:00-23:30 IST)
    # has happened. Marking "synced through today" at e.g. 05:30 IST would
    # make TOMORROW's default `start` resolve to `today + 1`, permanently
    # skipping every real trade/ledger entry `today` ever produces — the
    # marker would have certified a day as covered before that day's data
    # existed. Under-marking by one day instead means each run harmlessly
    # re-pulls one already-synced day (yesterday, from the PRIOR run's
    # perspective) in addition to today's (still-empty) one; the ingest/
    # upsert path is idempotent (`ON CONFLICT ... DO UPDATE`), so the
    # re-pull costs an extra round-trip, never a duplicate or a double-
    # count. This applies uniformly to both 'sync' and 'backfill' mode,
    # and to an explicit `--end` in the past (which simply gets marked
    # one day short of itself — safe for the same reason).
    if _dhan_full_run_succeeded(args, exit_code):
        await mark_dhan_synced_through(end - timedelta(days=1))

    # Best-effort reconciliation summary — mirrors
    # scripts.kite_console_pnl_sync.main()'s own post-backfill gate
    # (`exit_code == 0`), plus skipping a `--ledger-only` run (which
    # never touched the tradebook this invocation, so there would be
    # nothing fresh to reconcile against) — never raises, never blocks
    # the real sync outcome. See `_dhan_run_reconciliation()`'s own
    # docstring for why it is called unbounded, not scoped to
    # `start`/`end`.
    if exit_code == 0 and not args.ledger_only:
        await _dhan_run_reconciliation()

    return exit_code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
