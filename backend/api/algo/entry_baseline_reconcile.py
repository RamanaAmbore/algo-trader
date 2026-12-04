"""Entry-baseline RECONCILIATION — backfills `fo_entry_baselines` rows for
real position-change transitions the live postback-triggered capture
(`entry_baseline.py:schedule_entry_baseline_capture`) never saw and never
will: historical F&O trades that predate this platform's own order
tracking (confirmed: 683 of 1,860 real F&O trades predate the first
`AlgoOrder` row ever created, 2026-06-18), AND any trade placed manually
via the Kite app directly — outside this platform's own order-tracking
flow — which the operator has confirmed is an ONGOING situation, not just
historical. Both gaps are the SAME gap (a fill with no `AlgoOrder` row),
so one mechanism — "find a real position-change transition with no
`fo_entry_baselines` row yet, backfill it from the Kite tradebook" —
covers both, re-run daily as part of the existing tradebook sync.

**Unit of work is a POSITION-CHANGE TRANSITION, never a raw tradebook
trade/fill row** (2026-12 operator correction to this module's original
per-fill design). A single transition (e.g. "opened 50 lots of X") can be
composed of several individual trades — partial fills, or several small
orders placed in quick succession. Writing one row per raw trade would
put multiple baseline rows in competition for what `payoff_clip.py`
considers a single transition frame. This module instead reuses
`payoff_clip.py`'s OWN transition-detection machinery WHOLESALE —
`reconstruct_position_timeline()` / `TimelineFrame` (the exact
day-over-day `daily_book` diff payoff_clip's own clip-rendering path
already performs) — rather than re-implementing a parallel diff, and
writes exactly ONE `fo_entry_baselines` row per detected transition.

For each transition (one `TimelineFrame`'s one `changed_legs` entry,
i.e. one (account, symbol) whose net quantity moved on that frame's own
day), this module looks up the Kite tradebook trade(s) for that exact
(account, symbol, day) and takes the LAST contributing trade's own
timestamp as the capture moment — the trade that completed the
transition, mirroring how a transition frame's own `as_of` is already
determined elsewhere in this codebase. Timestamp/price extraction reuses
`payoff_clip.py`'s own `_tradebook_event_timestamp()` /
`_tradebook_event_price()` (parses `raw_row['order_execution_time']`,
already confirmed against real Kite Console exports) rather than
re-deriving a second, independent parser.

**Idempotency key is the transition's own identity, never `trade_id`.**
`FoEntryBaseline.reconcile_key` is `f"{account}|{symbol}|{session_date
.isoformat()}"` — the SAME `(account, symbol, session_date)` triple this
table's own read-side index already keys on — backed by a UNIQUE
constraint, inserted via `ON CONFLICT (reconcile_key) DO NOTHING`.
`trade_id` is stored too (the last contributing trade's own id) but is
PURELY FORENSIC: a late-posted trade on a re-sync can change which trade
was "last" for an already-captured transition without the transition
itself being new, so keying dedup on `trade_id` would let that re-sync
spuriously insert a second row for the same transition.

**This does NOT change the live postback-triggered capture path**
(`entry_baseline.py`) — a live fill is typically the sole trade causing
its own transition anyway; any partial-fill coalescing concern on that
side is a separate, smaller question this change does not address.

**Scope: Kite only.** Dhan's `historical_data()` is unwired (returns
empty) and Groww has no tradebook rows in `broker_pnl_history` at all —
both are explicitly skipped and logged once per run (never a silent
no-op), matching this codebase's established convention of explaining a
deliberate gap rather than leaving it unexplained.

**Pacing.** `DEFAULT_BATCH_SIZE` bounds the number of (account, symbol,
transition-day) candidates visited in one run — each candidate costs a
tradebook lookup and, for an OPTION leg, a historical intraday-bar
broker call, so this keeps one daily run's Kite historical-data traffic
bounded regardless of how large the one-off historical backlog is.
Detection is windowed per F&O root: `_WINDOW_DAYS` (25) is chosen so a
`reconstruct_position_timeline()` call can NEVER raise `FrameCapExceeded`
— that function's frame grain is at most ONE frame per CALENDAR DAY
(see `payoff_clip.py:_build_history_frames()`), so a 25-day window plus
the seed frame is 26 frames, comfortably under `payoff_clip.MAX_FRAMES`
(30), with no adaptive retry needed. A per-root resume cursor
(`task_markers.entry_baseline_reconcile_cursor_<root>`, same DB-backed
"did today's job already run" pattern as `_edb_marker_date()` in
`background.py`) lets the ~683-row one-off backlog drain over several
daily runs without this run ever reprocessing already-covered days, and
survives a process restart.

**Historical underlying-spot resolution degrade.** A future leg's own
traded price IS its underlying reference (same convention
`entry_baseline.py`'s live path already uses — no second fetch). An
option leg needs the underlying's HISTORICAL price at the triggering
trade's exact timestamp, via `intraday_store.get_or_fetch_intraday()`.
Investigated (not assumed) what that function does when no usable bars
exist: Tier 3 (`broker.historical_data()`) resolves its instrument TOKEN
from `_get_today_token_map()` — TODAY's live instrument list — so an
anchor future that has itself since expired/rolled (the dominant case
for a months-old backfill candidate) has no token in that map and Tier 3
silently returns `[]`, with NO distinction from "the date is outside
Kite's own historical-data lookback window" (also an unconfirmed exact
number in this codebase, reported as roughly 60 days for minute-level
data per Kite's public docs) — both converge to the same empty result.
Given that, this module does NOT add a coarser `ohlcv_daily`-EOD-close
fallback: a daily CLOSE price stands in for a specific INTRADAY moment
only approximately, and both downstream consumers' own contracts
(`positions.py`'s σ-calibration baseline, `payoff_clip.py`'s "the real
underlying price at fill time" chart marker) depend on genuine intraday
precision — silently substituting a less-precise EOD number would
violate that contract rather than honestly degrading it. On an empty/
too-old bar result this module instead leaves `underlying_exchange` /
`underlying_symbol` / `underlying_price` all `None` (the SAME all-or-
nothing degrade `entry_baseline.py`'s live-path `_cb_resolve_option_
underlying()` already uses on failure) and still inserts the row with
its order-shape fields intact — never retried again once inserted, same
"capture is never a correctness gate" rule as the live path.

**Runs IN-PROCESS, never a subprocess.** Unlike
`scripts/kite_console_pnl_sync.py`'s Playwright-driven steps (kept out of
`ramboq_api`'s own process for the OOM/blocking reasons documented at
`backend/api/background.py`'s `_daily_pnl_sync_cycle` module comment),
this module only makes plain broker REST calls
(`get_or_fetch_intraday()` — the exact same kind of in-process broker
call this backend already makes from dozens of other routes/background
tasks) — there is no browser-automation risk to avoid here. Hooked into
`_daily_pnl_sync_cycle()` (same prod-only gate, same fire-and-forget
task) AFTER the Kite tradebook sync subprocess step completes — so the
tradebook rows this module needs already exist — and BEFORE the Dhan
steps, so a slow or failing reconciliation run never blocks Dhan's own
sync.

Never a correctness gate, same convention as `entry_baseline.py`: every
public entry point here is best-effort and swallows its own failures.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# See module docstring's "Pacing" section for why 25 days can never
# trip payoff_clip.MAX_FRAMES (30).
_WINDOW_DAYS = 25

# See module docstring's "Pacing" section. Generous relative to a
# typical day's real new transitions (a handful), while still letting
# the ~683-row one-off historical backlog drain over roughly a week of
# daily runs without materially lengthening the Kite/Dhan sync cycle
# this hangs off of.
DEFAULT_BATCH_SIZE = 80

_RECONCILE_CURSOR_PREFIX = "task_markers.entry_baseline_reconcile_cursor_"


def _tr_reconcile_key(account: str, symbol: str, session_date: date) -> str:
    """The transition's own natural identity -- see module docstring's
    "Idempotency key" section. Never `trade_id`."""
    return f"{account}|{symbol.upper()}|{session_date.isoformat()}"


def _tr_cursor_key(root: str) -> str:
    return f"{_RECONCILE_CURSOR_PREFIX}{root.upper()}"


def _tr_read_cursor(root: str) -> Optional[date]:
    """Sync read, same precedent as every other `task_markers.*` reader
    in `background.py` (e.g. `_edb_marker_date()`)."""
    from backend.shared.helpers.settings import get_string

    raw = get_string(_tr_cursor_key(root), "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


async def _tr_write_cursor(root: str, d: date) -> None:
    from backend.shared.helpers.settings import set_string

    await set_string(
        _tr_cursor_key(root), d.isoformat(), category="task_markers",
        description=(
            f"Last calendar date through which entry_baseline_reconcile has "
            f"fully processed root {root.upper()}'s position-change "
            "transitions. Restart-safety resume cursor for the one-off "
            "historical backlog + ongoing outside-platform-trade "
            "reconciliation job -- see entry_baseline_reconcile.py."
        ),
    )


async def _tr_kite_accounts(session) -> tuple[list[str], int]:
    """Returns `(sorted raw Kite account codes, count of non-Kite
    accounts)`. Mirrors `scripts/kite_console_pnl_sync.py:
    load_active_kite_accounts()`'s own `broker_id` filter without
    importing that Playwright-adjacent module."""
    from sqlalchemy import select
    from backend.api.models import BrokerAccount

    rows = (await session.execute(
        select(BrokerAccount).where(BrokerAccount.is_active.is_(True))
    )).scalars().all()
    kite = sorted(r.account for r in rows if r.broker_id in ("zerodha_kite", "kite"))
    non_kite = len(rows) - len(kite)
    return kite, non_kite


async def _tr_candidate_roots(session, kite_masked_accounts: set[str]) -> list[str]:
    """Distinct F&O `symbol_root`s present in any Kite tradebook row for
    the given MASKED accounts -- the universe of roots this run needs to
    consider. Equity rows are excluded; a bare equity ticker has no
    position-change-transition concept this module cares about."""
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory

    if not kite_masked_accounts:
        return []
    rows = (await session.execute(
        select(BrokerPnlHistory.symbol_root).where(
            BrokerPnlHistory.broker == "kite",
            BrokerPnlHistory.report_type == "tradebook",
            BrokerPnlHistory.instrument_type.in_(("option", "future")),
            BrokerPnlHistory.account.in_(sorted(kite_masked_accounts)),
            BrokerPnlHistory.symbol_root.isnot(None),
        ).distinct()
    )).all()
    return sorted({r[0] for r in rows if r[0]})


async def _tr_resolve_effective_start(
    session, kite_accounts: list[str], root: str, yesterday: date,
) -> Optional[date]:
    """First-ever-run-per-root starting point -- reuses `payoff_clip.py`'s
    own `_resolve_matching_symbols()` / `_resolve_effective_start_date()`
    (the exact helpers `reconstruct_position_timeline()` itself calls
    when given `start_date=None`) rather than re-deriving "where does
    this root's real history begin" a second way. Returns `None` when
    this root has no `daily_book` history at all for these accounts."""
    from backend.api.algo.payoff_clip import (
        _resolve_matching_symbols, _resolve_effective_start_date,
    )

    symbols = await _resolve_matching_symbols(session, kite_accounts, root)
    if not symbols:
        return None
    return await _resolve_effective_start_date(session, kite_accounts, symbols, yesterday)


def _tr_build_qty_history(frames: list) -> list[dict]:
    """For each frame index i, the `{(account, symbol): qty}` state as of
    just BEFORE frame i was applied -- i.e. the "previous" state a
    transition's own delta is computed against. Replays `frame.legs`
    (the FULL held book as of that frame, which `reconstruct_position_
    timeline()` already returns) in chronological order; this is the
    exact bookkeeping `payoff_clip.py:_build_history_frames()` already
    does internally and discards after building `changed_legs` -- that
    function stays pure/I-O-free by design (see its own docstring), so
    this module rebuilds just this one piece externally from its public
    return value rather than reaching into its private internals."""
    history: list[dict] = []
    state: dict = {}
    for fr in frames:
        history.append(dict(state))
        state = {
            (leg["account"], str(leg["symbol"]).upper()): int(leg["qty"])
            for leg in fr.legs
        }
    return history


async def _tr_fetch_symbol_trades(
    session, masked_account: str, symbol: str, trade_date: date,
) -> list[tuple[datetime, float, Optional[str]]]:
    """Real Kite tradebook trades for one (masked account, EXACT symbol,
    EXACT trade_date) as `(timestamp, price, trade_id)` tuples. Reuses
    `payoff_clip.py`'s own `_tradebook_event_timestamp()` /
    `_tradebook_event_price()` -- the already-tested rules for parsing
    `raw_row['order_execution_time']` and the price-with-fallback
    convention -- rather than re-deriving them; this function's own job
    is only to also keep each row's `trade_id`, which those helpers'
    tuple-shaped callers in `payoff_clip.py` never needed."""
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory
    from backend.api.algo.payoff_clip import (
        _tradebook_event_timestamp, _tradebook_event_price,
    )

    rows = (await session.execute(
        select(BrokerPnlHistory).where(
            BrokerPnlHistory.broker == "kite",
            BrokerPnlHistory.account == masked_account,
            BrokerPnlHistory.report_type == "tradebook",
            BrokerPnlHistory.symbol == symbol,
            BrokerPnlHistory.trade_date == trade_date,
        )
    )).scalars().all()
    out: list[tuple[datetime, float, Optional[str]]] = []
    for row in rows:
        ts = _tradebook_event_timestamp(row, trade_date)
        price = _tradebook_event_price(row)
        out.append((ts, price, row.trade_id))
    return out


async def _tr_resolve_option_underlying(
    symbol: str, trigger_ts: datetime, session_date: date,
) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """An option leg's HISTORICAL underlying anchor + spot AT the
    triggering trade's own timestamp. All-or-nothing on any failure --
    see module docstring's "Historical underlying-spot resolution
    degrade" section for why no coarser EOD-close fallback is added."""
    from backend.api.algo.derivatives import option_underlying_quote_key

    try:
        u_key = option_underlying_quote_key(symbol)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ENTRY-BASELINE-RECONCILE] anchor resolve failed for {symbol}: {exc}")
        return None, None, None
    if not u_key or ":" not in u_key:
        return None, None, None
    u_exch, u_sym = u_key.split(":", 1)

    try:
        from backend.api.persistence.intraday_store import get_or_fetch_intraday
        # "30minute" -- the same interval EVERY existing caller of this
        # function in this codebase uses (routes/quote.py); no call site
        # anywhere uses a finer interval, so this stays consistent rather
        # than introducing an unprecedented value.
        bars = await get_or_fetch_intraday(u_sym, u_exch, session_date, interval="30minute")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ENTRY-BASELINE-RECONCILE] historical intraday fetch failed for {u_key}: {exc}")
        return None, None, None
    if not bars:
        return None, None, None

    target_utc = trigger_ts.astimezone(timezone.utc) if trigger_ts.tzinfo else trigger_ts.replace(tzinfo=timezone.utc)
    try:
        best = min(bars, key=lambda b: abs(datetime.fromisoformat(b["bar_ts"]) - target_utc))
        price = float(best.get("close") or 0.0)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ENTRY-BASELINE-RECONCILE] bar selection failed for {u_key}: {exc}")
        return None, None, None
    if price <= 0:
        return None, None, None
    return u_exch.upper(), u_sym, price


async def _tr_insert_row(**fields) -> None:
    """`INSERT ... ON CONFLICT (reconcile_key) DO NOTHING` -- the
    reconcile path's own idempotency key, never `algo_order_id` (always
    NULL here) and never `trade_id`. Same single-place-swallows-DB-
    failure shape as `entry_baseline.py:_cb_insert_row`."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.database import async_session
    from backend.api.models import FoEntryBaseline

    async with async_session() as session:
        stmt = pg_insert(FoEntryBaseline).values(**fields)
        stmt = stmt.on_conflict_do_nothing(index_elements=["reconcile_key"])
        await session.execute(stmt)
        await session.commit()


async def _tr_row_already_exists(session, account: str, symbol: str, as_of: date) -> bool:
    """Any source -- a row (live or reconcile) for this exact transition
    already exists; never double up the overlay for the same frame.
    Fails toward "treat as existing" (skip) on a query error, never
    toward a possible duplicate insert."""
    try:
        from sqlalchemy import select
        from backend.api.models import FoEntryBaseline

        existing = (await session.execute(
            select(FoEntryBaseline.id).where(
                FoEntryBaseline.account == account,
                FoEntryBaseline.symbol == symbol,
                FoEntryBaseline.session_date == as_of,
            ).limit(1)
        )).first()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] existing-row check failed for {account}/{symbol}/{as_of}: {exc}")
        return True
    return existing is not None


async def _tr_resolve_last_trade(
    session, account: str, symbol: str, as_of: date, stats: dict,
) -> "tuple[datetime, float, Optional[str]] | None":
    """Finds the LAST contributing Kite tradebook trade for one
    (account, symbol, transition day), verifies its own session agrees
    with `as_of`, and returns `(timestamp_aware_ist, price, trade_id)`
    or `None` on any skip -- bumping the matching `stats[...]` counter
    itself so `_tr_process_leg_transition` stays a flat sequence of
    guard checks."""
    from backend.shared.helpers.utils import mask_account, is_account_registered

    if not is_account_registered(account):
        logger.warning(
            f"[ENTRY-BASELINE-RECONCILE] {account} not in the live mask "
            f"registry -- its mask cannot be proven unique, so tradebook "
            f"attribution is skipped for {symbol} on {as_of}."
        )
        stats["skipped_unregistered_account"] += 1
        return None
    masked = mask_account(account)

    try:
        trades = await _tr_fetch_symbol_trades(session, masked, symbol, as_of)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] tradebook lookup failed for {account}/{symbol}/{as_of}: {exc}")
        return None
    if not trades:
        # Settlement/devolvement/expiry-forced change with no real
        # tradebook trade -- not a tradebook-backed transition at all.
        # Correctly, permanently un-reconcilable from this source.
        stats["skipped_no_trade"] += 1
        return None

    from backend.api.algo.payoff_clip import _coerce_aware_ist
    last_ts, last_price, last_trade_id = max(trades, key=lambda t: _coerce_aware_ist(t[0]))
    last_ts_aware = _coerce_aware_ist(last_ts)

    from backend.api.algo.expiry_freeze import session_date_of
    last_session = session_date_of(last_ts_aware)
    if last_session != as_of:
        logger.warning(
            f"[ENTRY-BASELINE-RECONCILE] {account}/{symbol}: last trade's own "
            f"session ({last_session}) disagrees with the detected "
            f"transition day ({as_of}) -- skipping rather than storing a "
            "self-inconsistent row."
        )
        stats["skipped_session_mismatch"] += 1
        return None

    fill_price = float(last_price or 0.0)
    if fill_price <= 0:
        stats["skipped_no_trade"] += 1
        return None
    return last_ts_aware, fill_price, last_trade_id


async def _tr_resolve_underlying_for_kind(
    symbol: str, exchange: str, fill_price: float, last_ts_aware: datetime,
    as_of: date, stats: dict,
) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """Routes to the futures-own-price convention or the historical
    option-spot resolver, by the symbol's own parsed kind."""
    from backend.api.algo.derivatives import parse_tradingsymbol
    try:
        parsed = parse_tradingsymbol(symbol)
    except Exception:
        parsed = None
    kind = (parsed or {}).get("kind")

    if kind == "fut":
        # Same convention as entry_baseline.py's live path -- a future's
        # own traded price IS the underlying reference, no second fetch.
        return exchange.upper() or None, symbol, fill_price
    if kind == "opt":
        u_exch, u_sym, u_price = await _tr_resolve_option_underlying(symbol, last_ts_aware, as_of)
        if u_price is None:
            stats["degraded_no_spot"] += 1
        return u_exch, u_sym, u_price
    return None, None, None


async def _tr_process_leg_transition(
    session, leg: dict, as_of: date, prev_state: dict, stats: dict,
) -> None:
    """One `TimelineFrame.changed_legs` entry -> at most one inserted
    `fo_entry_baselines` row. Never raises -- every failure degrades to
    a `stats[...] += 1` bump and a log line, exactly like every other
    best-effort function in this module/its live-path sibling. Kept as
    a flat sequence of guard checks -- the real branching lives in
    `_tr_resolve_last_trade()` / `_tr_resolve_underlying_for_kind()`."""
    account = str(leg.get("account") or "")
    symbol = str(leg.get("symbol") or "").upper()
    exchange = str(leg.get("exchange") or "")
    if not account or not symbol:
        return

    curr_qty = int(leg.get("qty") or 0)
    prev_qty = int(prev_state.get((account, symbol)) or 0)
    delta = curr_qty - prev_qty
    if delta == 0:
        # avg_cost-only change with no real quantity transition (e.g. a
        # devolvement-driven cost-basis rebase) -- nothing to anchor a
        # fill price to.
        stats["skipped_zero_delta"] += 1
        return

    if await _tr_row_already_exists(session, account, symbol, as_of):
        stats["skipped_existing"] += 1
        return

    resolved = await _tr_resolve_last_trade(session, account, symbol, as_of, stats)
    if resolved is None:
        return
    last_ts_aware, fill_price, last_trade_id = resolved

    side = "BUY" if delta > 0 else "SELL"
    quantity = abs(delta)
    u_exch, u_sym, u_price = await _tr_resolve_underlying_for_kind(
        symbol, exchange, fill_price, last_ts_aware, as_of, stats,
    )

    try:
        await _tr_insert_row(
            algo_order_id=None,
            account=account,
            symbol=symbol,
            exchange=exchange,
            side=side,
            quantity=quantity,
            fill_price=fill_price,
            underlying_exchange=u_exch,
            underlying_symbol=u_sym,
            underlying_price=u_price,
            filled_at=last_ts_aware,
            session_date=as_of,
            source="tradebook_reconcile",
            trade_id=last_trade_id,
            reconcile_key=_tr_reconcile_key(account, symbol, as_of),
        )
        stats["inserted"] += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] insert failed for {account}/{symbol}/{as_of}: {exc}")


async def _tr_process_window(
    session, kite_accounts: list[str], root: str, start: date, end: date,
    budget: list[int], stats: dict,
) -> bool:
    """One `reconstruct_position_timeline()` call's worth of transitions.
    Returns True iff the window was fully considered (so the caller may
    advance the resume cursor past `end`) -- False on a hard failure
    (never expected given the window-size bound, but defended anyway) or
    once `budget` runs out mid-window (so the SAME window is retried
    next run; every already-inserted/already-skipped candidate in it is
    naturally a cheap no-op on retry via the existing-row check and the
    `ON CONFLICT (reconcile_key)` guard, so re-visiting it is safe, just
    not free)."""
    from backend.api.algo.payoff_clip import (
        reconstruct_position_timeline, FrameCapExceeded,
    )

    try:
        frames = await reconstruct_position_timeline(kite_accounts, root, start, end)
    except FrameCapExceeded as exc:
        logger.warning(
            f"[ENTRY-BASELINE-RECONCILE] root={root} {start}..{end}: "
            f"{exc} -- leaving cursor unmoved, will retry"
        )
        return False
    except ValueError as exc:
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] root={root} {start}..{end}: bad range ({exc}) -- skipping")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] root={root} {start}..{end} failed: {exc}")
        return False

    history = _tr_build_qty_history(frames)
    for idx, fr in enumerate(frames):
        if fr.event_type == "seed" or not fr.changed_legs:
            continue
        prev_state = history[idx]
        for leg in fr.changed_legs:
            if budget[0] <= 0:
                return False
            budget[0] -= 1
            stats["transitions_considered"] += 1
            await _tr_process_leg_transition(session, leg, fr.as_of, prev_state, stats)
    return True


async def _tr_process_root(
    session, kite_accounts: list[str], root: str, yesterday: date,
    budget: list[int], stats: dict,
) -> None:
    cursor = _tr_read_cursor(root)
    if cursor is not None and cursor >= yesterday:
        stats["roots_fully_caught_up"] += 1
        return

    if cursor is not None:
        window_start: Optional[date] = cursor + timedelta(days=1)
    else:
        window_start = await _tr_resolve_effective_start(session, kite_accounts, root, yesterday)
        if window_start is None:
            # No real daily_book history at all for this root -- mark it
            # caught-up-through-yesterday so future runs skip it quickly
            # instead of re-resolving "no history" every single day.
            await _tr_write_cursor(root, yesterday)
            return

    while budget[0] > 0 and window_start is not None and window_start <= yesterday:
        window_end = min(window_start + timedelta(days=_WINDOW_DAYS - 1), yesterday)
        ok = await _tr_process_window(session, kite_accounts, root, window_start, window_end, budget, stats)
        if not ok:
            break
        await _tr_write_cursor(root, window_end)
        stats["windows_processed"] += 1
        window_start = window_end + timedelta(days=1)


async def run_entry_baseline_reconciliation(batch_size: int = DEFAULT_BATCH_SIZE) -> dict:
    """Main entry point -- see module docstring. Best-effort: never
    raises to its caller. Returns a stats dict for logging/tests."""
    stats = {
        "roots_considered": 0,
        "windows_processed": 0,
        "transitions_considered": 0,
        "inserted": 0,
        "skipped_existing": 0,
        "skipped_no_trade": 0,
        "skipped_session_mismatch": 0,
        "skipped_zero_delta": 0,
        "skipped_unregistered_account": 0,
        "degraded_no_spot": 0,
        "non_kite_accounts_skipped": 0,
        "roots_fully_caught_up": 0,
    }
    try:
        from backend.api.database import async_session
        from backend.shared.helpers.date_time_utils import timestamp_indian
        from backend.shared.helpers.utils import mask_account, is_account_registered

        async with async_session() as session:
            kite_accounts, non_kite_count = await _tr_kite_accounts(session)
            stats["non_kite_accounts_skipped"] = non_kite_count
            if non_kite_count:
                logger.info(
                    f"[ENTRY-BASELINE-RECONCILE] {non_kite_count} non-Kite "
                    "(Dhan/Groww) account(s) out of scope for this "
                    "enrichment -- Dhan's historical_data() is unwired and "
                    "Groww has no tradebook rows; both are skipped "
                    "explicitly, not silently."
                )
            if not kite_accounts:
                logger.info("[ENTRY-BASELINE-RECONCILE] no active Kite accounts -- nothing to do")
                return stats

            masked_set = {
                mask_account(a) for a in kite_accounts if is_account_registered(a)
            }
            roots = await _tr_candidate_roots(session, masked_set)
            stats["roots_considered"] = len(roots)

            today = timestamp_indian().date()
            yesterday = today - timedelta(days=1)
            budget = [int(batch_size)]
            for root in roots:
                if budget[0] <= 0:
                    break
                await _tr_process_root(session, kite_accounts, root, yesterday, budget, stats)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE-RECONCILE] run failed: {exc}")

    logger.info(f"[ENTRY-BASELINE-RECONCILE] run complete: {stats}")
    return stats
