"""
Litestar-integrated background scheduler.

Runs entirely inside the Litestar event loop — no ARQ, no Redis required.
Blocking broker API calls are offloaded to a ThreadPoolExecutor so they
never stall the async event loop.

Two tasks are started on Litestar startup:
  1. _task_performance — refresh holdings/positions/funds every N minutes during market hours,
                         fire loss alerts. The open-market summary is permanently disabled
                         (2026-10-28 operator instruction: "market open summary is not
                         required as alert. market close is enough") —
                         _perf_send_open_summaries is still called every cycle but is a
                         no-op. The market-closure (close) report is sent separately, once
                         daily after MCX settles, by _run_close_once (see
                         _task_post_market_cron), and only on a confirmed MCX trading day.
  2. _task_market      — hydrate market cache from DB at startup (whatever
                         row exists, regardless of age — never blocks a
                         visitor on a live Gemini call). The daily proactive
                         refresh itself no longer runs on its own clock —
                         see _daily_content_refresh_cycle, spawned from the
                         same 05:30 IST wake-up as _task_holiday_refresh.

All tasks are cancelled cleanly on Litestar shutdown.
"""

import asyncio
import time as _time
from backend.api.cache import peek as _cache_peek_chain
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, time as dtime, timezone
from typing import Optional

import pandas as pd

from backend.api.database import async_session
from backend.api.helpers import exchange_clock
from backend.api.helpers.exchange_clock import is_trading_day_today, sessions_with_snapshot_time_now
from backend.api.algo.daily_snapshot import fix_daily_book_prev_close
from backend.brokers.client import is_cutover_on
from backend.shared.helpers.date_time_utils import (
    timestamp_indian, is_market_open, timestamp_display, is_trading_day,
)
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_int
from backend.shared.helpers.utils import config, get_nearest_time, get_cycle_date

logger = get_logger(__name__)

# Thread pool for blocking broker calls (keeps async loop responsive)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ramboq-bg")

# ---------------------------------------------------------------------------
# Intraday equity-curve buffer
# ---------------------------------------------------------------------------
# (ist_timestamp_iso, day_pnl_inr, cum_pnl_inr) — one point per performance
# tick (~5 min during market hours). maxlen=200 covers a full 6.5-hour
# Indian trading day at 5-min cadence (~78 points) plus generous headroom.
# Wiped on IST date rollover so the buffer always reflects the current day.
# Each point is (ts, day_pnl, cum_pnl, h_pnl, h_day, p_pnl, p_day) where
# the trailing 4 numbers break down the aggregates the chart used to show:
#   H  = holdings lifetime P&L          (h_pnl)
#   ΔH = holdings today's change        (h_day)
#   P  = positions lifetime P&L         (p_pnl)
#   ΔP = positions today's change       (p_day)  — derived from positions'
#                                                  day_change_val; equals P for
#                                                  pure-intraday (MIS) books,
#                                                  differs for NRML carry-forward
_intraday_equity: deque[tuple[str, float, float, float, float, float, float]] = deque(maxlen=200)
_intraday_equity_date: date | None = None

# Tracks the last date _task_expiry_check successfully ran its engine pass.
# Prevents restart-after-09:20 from skipping today entirely by detecting
# that we have not yet run on today's date.
_expiry_last_run_date: "date | None" = None

# Per-gate daily dedup sentinel for _snapshot_probe_nse_mcx.
# Ensures each gate fires exactly once per calendar day even if multiple
# 30-second polls land in the ±1 min snapshot_time window.
_snapshot_fired_today: dict[str, "date | None"] = {"NON-MCX": None, "MCX": None}

# Ticker lifecycle sentinels — module scope so _session_guard can seed them
# at startup and _task_daily_snapshot's main loop respects the state without
# re-firing events already handled during startup recovery.
_unsub_nonmcx_done_global:   "date | None" = None  # non-MCX unsub sentinel
_ticker_stop_done_global:    "date | None" = None  # full ticker stop sentinel


# ---------------------------------------------------------------------------
# Segment config helpers
# ---------------------------------------------------------------------------

def _get_segments() -> list[dict]:
    """Gate-level session list for close-summary + sparkline warm + watchdog.

    When the exchange_clock cache is warm, returns open sessions sourced from the
    DB-backed exchange_schedule table (one dict per gate session with is_open=True).
    Falls back to a hardcoded two-gate default (NON-MCX 08:00-15:30, MCX 08:00-23:30)
    if the cache has not been populated yet or the import fails.  The fallback
    matches the exchange_schedule seed rows so behaviour is unchanged during
    cold-start or tests that do not warm the exchange_clock cache.
    """
    try:
        if exchange_clock._CACHE:
            sessions = []
            for gate in ("NON-MCX", "MCX"):
                for sess in exchange_clock.get_today_gate_sessions(gate):
                    if (sess.is_open
                            and sess.open_time is not None
                            and sess.close_time is not None):
                        sessions.append({
                            'name':             sess.gate,
                            'hours_start':      sess.open_time,
                            'hours_end':        sess.close_time,
                            'holiday_exchange': sess.gate,
                            'exchanges':        set(sess.exchanges or []),
                        })
            if sessions:
                return sessions
    except Exception:
        pass
    # Hardcoded fallback — mirrors the exchange_schedule seed rows.
    return [
        {
            'name':             'NON-MCX',
            'hours_start':      dtime(8, 0),
            'hours_end':        dtime(15, 30),
            'holiday_exchange': 'NSE',
            'exchanges':        {'NSE', 'BSE', 'NFO', 'BFO', 'CDS'},
        },
        {
            'name':             'MCX',
            'hours_start':      dtime(8, 0),
            'hours_end':        dtime(23, 30),
            'holiday_exchange': 'MCX',
            'exchanges':        {'MCX'},
        },
    ]


def _yaml_segment_for_gate(gate: str) -> dict:
    """Map an exchange_clock GATE name (``"NON-MCX"`` / ``"MCX"`` — the
    shape `_get_segments()` returns, gate-level dicts with bare `dtime`
    hours_start/hours_end and NO sessions/evening_open_on_holidays keys)
    to the corresponding raw ``market_segments`` YAML config block (the
    shape `_segment_is_open()` / `is_any_segment_open()` expect, with
    string "HH:MM" hours + the real sessions/evening_open_on_holidays
    fields).

    2026-10-20 fix (Defect 2 — fragmented market open/close determination):
    `_perf_probe_open_segments` and `_watchdog_check_market_open` iterate
    `_get_segments()`'s gate-shaped dicts, which never carried
    `evening_open_on_holidays` at all — so an MCX evening session on an
    equity holiday always read closed via those two call sites,
    independent of (and more fundamentally broken than) the missing
    `sessions=`/`evening_open_on_holidays=` kwargs bug on the OTHER
    unified call sites. ``"MCX"`` maps to the ``commodity`` YAML block;
    every other gate (``"NON-MCX"`` today) maps to ``equity``.
    """
    from backend.shared.helpers.utils import config as _cfg
    segments = _cfg.get("market_segments", {}) or {}
    if gate == "MCX":
        return segments.get("commodity", {}) or {}
    return segments.get("equity", {}) or {}


def _default_seg_state() -> dict:
    """Return a per-gate state dict with NON-MCX and MCX gate keys."""
    return {
        'NON-MCX': {'last_open': None, 'last_close': None},
        'MCX': {'last_open': None, 'last_close': None},
    }


def _fetch_special_sessions_safe(exchange: str) -> list:
    """Wrapper around ``fetch_special_sessions`` that never raises.

    Used by background pollers (watchdog, etc.) that need the special-
    session override list but must not crash on a DB outage.  Returns an
    empty list on any error (fail-open — normal calendar logic applies).
    """
    try:
        from backend.brokers.broker_apis import fetch_special_sessions
        return fetch_special_sessions(exchange)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Daily market-status cache (2026-10-28 closed-hours broker-call reduction)
# ---------------------------------------------------------------------------
# Several background loops (`_task_order_poll`, and — until their
# removal in the Bracket/Template-GTT removal, T3.2, 2026-11 —
# `_task_trail_stop`/`_task_oco_pair_watcher`) were making a real
# broker call on every tick, all night, with no closed-hours gate at
# all — each would otherwise need
# to independently re-derive "is any segment open right now" via
# `fetch_holidays` / `fetch_special_sessions`, duplicating the exact same
# calendar resolution multiple times per minute across multiple loops.
#
# This section resolves each configured segment's (is_trading_day,
# open_time, close_time) ONCE per IST calendar day, by calling
# `_get_segments()` plus the EXISTING, already-persistently-cached
# `fetch_holidays()` / `fetch_special_sessions_async()` helpers exactly
# once each per segment per day, then caches the result in-process keyed
# by that IST date. It is NOT a re-implementation of calendar logic —
# every value here is read straight out of those functions' own caches.
#
# The cheap hot-path checker (`is_segment_open_cached` /
# `is_any_segment_open_cached`) below does a pure wall-clock compare
# against this cache and performs ZERO holiday/special-session/DB work.
_MARKET_STATUS_CACHE: dict[str, dict] = {}
_MARKET_STATUS_CACHE_DATE: "date | None" = None
_market_status_resolve_lock = asyncio.Lock()


async def _msc_marker_date() -> "date | None":
    """DB-backed 'was today's market-status cache already resolved by
    some process' marker — same restart-dedup idiom as
    `_pcf_marker_date()` (see that function's own docstring for the
    pattern this mirrors). Used only for log-dedup / traceability across
    restarts within the same IST day; the functional gate every caller
    actually depends on is the in-process `_MARKET_STATUS_CACHE_DATE`
    check in `_resolve_market_status_today()` below — a bare date string
    cannot reconstruct the resolved per-segment payload, only record the
    fact that *some* process resolved it today."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.market_status_resolved_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _msc_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.market_status_resolved_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the daily per-segment market-status cache "
            "(_resolve_market_status_today) was resolved. Log-dedup / "
            "traceability marker only — the real gate every closed-"
            "hours-skip caller depends on is the in-process "
            "_MARKET_STATUS_CACHE_DATE check, which this marker does "
            "not replace."
        ),
    )


async def _resolve_segment_status_today(seg: dict, now: datetime) -> dict:
    """Resolve one `_get_segments()` gate dict into
    ``{"is_trading_day": bool, "open_time": dtime|None, "close_time": dtime|None}``
    for *now*'s IST calendar date.

    Mirrors `date_time_utils.is_market_open()`'s own precedence (special-
    session override beats the holiday calendar, which beats the plain
    weekday/session-window check) but collapses the result to a single
    effective open/close window per gate per day — the granularity the
    closed-hours-skip callers below actually need. This does NOT replace
    `_segment_is_open()` / `is_market_open()`, which stay the per-tick
    authoritative checkers for every other call site in the codebase.
    """
    from backend.brokers.broker_apis import fetch_holidays, fetch_special_sessions_async

    exch = str((seg or {}).get("holiday_exchange") or "NSE").upper().strip()
    today = now.date()

    try:
        holidays = await asyncio.to_thread(fetch_holidays, exch)
    except Exception as e:
        logger.warning(f"[MARKET-STATUS-CACHE] fetch_holidays({exch}) failed: {e}")
        holidays = set()

    try:
        specials = await fetch_special_sessions_async(exch)
    except Exception as e:
        logger.warning(
            f"[MARKET-STATUS-CACHE] fetch_special_sessions_async({exch}) failed: {e}"
        )
        specials = []

    today_special = next(
        (s for s in (specials or []) if s.get("date") == today), None,
    )
    if today_special is not None:
        start = today_special.get("start")
        end = today_special.get("end")
        if start is not None and end is not None and start < end:
            # Real override window (e.g. a late-announced/ad-hoc session).
            return {"is_trading_day": True, "open_time": start, "close_time": end}
        # Zero-width (or malformed) override row — explicit "closed all
        # day" (e.g. the MCX evening-closed-holiday rows — see CLAUDE.md
        # "MCX evening-closed holidays"). Must NOT fall through to the
        # plain calendar check below.
        return {"is_trading_day": False, "open_time": None, "close_time": None}

    try:
        trading = is_trading_day(today, holiday_set=holidays, exchange=exch, now=now)
    except Exception as e:
        logger.warning(f"[MARKET-STATUS-CACHE] is_trading_day({exch}) failed: {e}")
        trading = True  # fail-open — never falsely suppress a real broker call

    if not trading:
        return {"is_trading_day": False, "open_time": None, "close_time": None}

    return {
        "is_trading_day": True,
        "open_time": (seg or {}).get("hours_start"),
        "close_time": (seg or {}).get("hours_end"),
    }


async def _resolve_market_status_today(force: bool = False) -> dict[str, dict]:
    """Resolve + cache every configured segment's today-status, ONCE per
    IST calendar day. Safe to call from any of the closed-hours-skip
    loops on every iteration — a same-day cache hit returns immediately
    with zero holiday/special-session/DB work.

    Concurrent first-callers on a fresh day serialize on
    `_market_status_resolve_lock` instead of each independently hitting
    `fetch_holidays` / `fetch_special_sessions_async`.

    Pass ``force=True`` to re-resolve regardless of the cached date (used
    by the 05:30 holiday-refresh pre-warm hook so a stale pre-restart
    cache from yesterday is never served into today).

    Known limitation — same-day edits (mirrors the equivalent limitation
    already documented for `fetch_special_sessions()` itself): an
    operator who adds/edits a `market_special_sessions` row AFTER this
    cache has already resolved today will not see it reflected until the
    next IST calendar day's resolution (or a process restart, which
    resets the in-process cache). This only governs the four closed-
    hours-skip background loops (trailing-stop reprice, OCO sibling-
    cancel, the chase-independent order-poll sweep, and the retired
    funds-offhours fetch) — it does NOT affect order placement, chase,
    template-attach, or any other real-money gate, all of which still
    call `_segment_is_open()` / `is_market_open()` fresh on every check.
    """
    global _MARKET_STATUS_CACHE, _MARKET_STATUS_CACHE_DATE

    today = timestamp_indian().date()
    if not force and _MARKET_STATUS_CACHE_DATE == today and _MARKET_STATUS_CACHE:
        return _MARKET_STATUS_CACHE

    async with _market_status_resolve_lock:
        # Re-check after acquiring the lock — another caller may have
        # already resolved today while we were waiting on it.
        now = timestamp_indian()
        today = now.date()
        if not force and _MARKET_STATUS_CACHE_DATE == today and _MARKET_STATUS_CACHE:
            return _MARKET_STATUS_CACHE

        resolved: dict[str, dict] = {}
        for seg in _get_segments():
            name = str(seg.get("name") or seg.get("holiday_exchange") or "UNKNOWN")
            resolved[name] = await _resolve_segment_status_today(seg, now)

        _MARKET_STATUS_CACHE = resolved
        _MARKET_STATUS_CACHE_DATE = today

        try:
            if await _msc_marker_date() != today:
                await _msc_mark_done(today)
            logger.info(f"[MARKET-STATUS-CACHE] resolved for {today.isoformat()}: {resolved}")
        except Exception as e:
            logger.debug(f"[MARKET-STATUS-CACHE] marker write failed (non-fatal): {e}")

        return resolved


def is_segment_open_cached(segment_or_exchange: str, now: "datetime | None" = None) -> bool:
    """Cheap, synchronous "is this segment open right now?" check backed
    by the once-per-day cache resolved by `_resolve_market_status_today()`
    — performs NO live holiday/special-session/DB work on this hot path.

    Callers MUST `await _resolve_market_status_today()` at least once
    today before relying on this returning anything other than the
    fail-open default below — every closed-hours-skip loop in this file
    does so once per iteration (the second-and-later calls that same day
    are free, since the resolver short-circuits on its own cache).

    ``segment_or_exchange`` matches either a `_get_segments()` gate NAME
    (``"NON-MCX"`` / ``"MCX"``) or one of that gate's member EXCHANGE
    codes (``"NSE"``, ``"MCX"``, ``"NFO"``, ...) — callers that only know
    the exchange code (the common case for order/trail/OCO rows, which
    carry an exchange field, not a gate name) don't need to resolve the
    gate name themselves first.

    Fail-open by design: returns **True** ("assume open, make the real
    broker call") when the cache hasn't been resolved yet today, or when
    *segment_or_exchange* matches no configured gate — a cold cache can
    never cause this helper to silently suppress a broker call that
    should have happened. A caller that wants to skip a broker call must
    see an explicit **False** from every segment it checks.
    """
    now = now or timestamp_indian()
    if not _MARKET_STATUS_CACHE or _MARKET_STATUS_CACHE_DATE != now.date():
        return True

    key = str(segment_or_exchange or "").upper().strip()
    t = now.time()
    segs_by_name = {str(s.get("name") or "").upper(): s for s in _get_segments()}

    for name, info in _MARKET_STATUS_CACHE.items():
        name_upper = name.upper()
        if name_upper != key:
            seg = segs_by_name.get(name_upper) or {}
            exchanges = {str(e).upper() for e in (seg.get("exchanges") or [])}
            if key not in exchanges:
                continue
        if not info.get("is_trading_day"):
            continue
        open_t = info.get("open_time")
        close_t = info.get("close_time")
        if open_t is not None and close_t is not None and open_t <= t <= close_t:
            return True
    return False


def is_any_segment_open_cached(now: "datetime | None" = None) -> bool:
    """Cheap "is ANY configured segment open right now?" check, backed by
    the same once-per-day cache as `is_segment_open_cached()`. This is
    what the closed-hours-skip background loops below actually call —
    they don't need per-segment granularity, only "should I skip my real
    broker call entirely this iteration?"

    Same fail-open convention as `is_segment_open_cached()`: a cold cache
    reads as "open" (never falsely skip a broker call), so this returns
    **True** until `_resolve_market_status_today()` has resolved at least
    once today.
    """
    now = now or timestamp_indian()
    if not _MARKET_STATUS_CACHE or _MARKET_STATUS_CACHE_DATE != now.date():
        return True
    return any(is_segment_open_cached(name, now) for name in _MARKET_STATUS_CACHE)


# ---------------------------------------------------------------------------
# Direct broker fetch helpers
# ---------------------------------------------------------------------------

def _fetch_margins_direct() -> pd.DataFrame:
    """
    Returns pandas DataFrame with REAL (unmasked) account codes — the agent
    engine's own condition evaluation needs the real codes to match against
    per-account thresholds. "Masking is unnecessary because it only reaches
    the owner" is NOT the policy and was wrong: account codes are masked at
    the render boundary regardless of audience (CLAUDE.md "Account masking"
    / "mask_account(s)... Used in all alerts + summaries"). The actual
    masking point for this frame's data is downstream, in the summary-table
    builders (`alert_utils._build_funds_rows` et al.) that format this
    DataFrame for Telegram/email — those mask each account code before it
    reaches a notification. Public `/api/funds` re-applies masking on its
    own output for the marketing site, a separate consumer of the same raw
    data.
    """
    from backend.brokers import broker_apis
    df = pd.concat(broker_apis.fetch_margins(), ignore_index=True)
    total_row = df.select_dtypes(include='number').sum()
    total_row['account'] = 'TOTAL'
    return pd.concat([df, pd.DataFrame([total_row])], ignore_index=True)


def _bg_holdings_add_pct(frame: "pd.DataFrame") -> None:
    """Mutate *frame* in-place: add pnl_percentage and day_change_percentage columns.

    day_change_percentage denominator is the opening value (cur_val − day_change_val),
    i.e. yesterday's closing value.  This matches _compute_summary_df in holdings.py
    which uses ``prev = cur - dcv`` as the denominator for day_change_percentage.
    Using cur_val as denominator would understate the move for positive days.
    """
    if 'pnl' in frame.columns and 'inv_val' in frame.columns:
        frame['pnl_percentage'] = frame['pnl'] / frame['inv_val'] * 100
    if 'day_change_val' in frame.columns and 'cur_val' in frame.columns:
        open_val = frame['cur_val'] - frame['day_change_val']
        # Guard against zero denominator (all-zero or new position row).
        frame['day_change_percentage'] = frame['day_change_val'].where(
            open_val == 0, frame['day_change_val'] / open_val.where(open_val != 0, 1) * 100
        ).where(open_val != 0, 0)


def _fetch_holdings_direct() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (row_df, summary_df) with real account codes (see _fetch_margins_direct)."""
    from backend.brokers import broker_apis
    raw = pd.concat(broker_apis.fetch_holdings(), ignore_index=True)

    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'inv_val', 'cur_val', 'pnl', 'day_change_val',
                                      'pnl_percentage', 'day_change_percentage'])
        return raw, empty

    sum_cols = [c for c in ['inv_val', 'cur_val', 'pnl', 'day_change_val'] if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    _bg_holdings_add_pct(grouped)

    totals = grouped[sum_cols].sum().to_frame().T
    totals['account'] = 'TOTAL'
    _bg_holdings_add_pct(totals)

    summary = pd.concat([grouped, totals], ignore_index=True).fillna(0)
    return raw, summary


def _rebuild_holdings_summary(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Recompute the per-account + TOTAL summary from a (possibly mutated)
    holdings row DataFrame.  Used by _perf_fetch_all_broker_data after the
    async stale-close override patches close_price and day_change_val in-place."""
    if raw.empty or 'account' not in raw.columns:
        return pd.DataFrame(columns=['account', 'inv_val', 'cur_val', 'pnl', 'day_change_val',
                                     'pnl_percentage', 'day_change_percentage'])
    sum_cols = [c for c in ['inv_val', 'cur_val', 'pnl', 'day_change_val'] if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    _bg_holdings_add_pct(grouped)
    totals = grouped[sum_cols].sum().to_frame().T
    totals['account'] = 'TOTAL'
    _bg_holdings_add_pct(totals)
    return pd.concat([grouped, totals], ignore_index=True).fillna(0)


def _rebuild_positions_summary(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Recompute the per-account + TOTAL summary from a (possibly mutated)
    positions row DataFrame.  Used by _perf_fetch_all_broker_data after the
    async stale-close override patches close_price and day_change_val in-place.

    Day P&L SSOT: when `realised`/`unrealised` (broker-sourced) and
    `prev_settlement_pnl` (backfilled by `_override_stale_close_from_snapshot`,
    which always runs immediately before this function) are present, the
    `day_change_val` column used for the per-account sum is overridden with
    the baseline-diff formula so this SSE/polling rollup agrees with
    `_build_polars_summary` in positions.py. Uses the pnl-fallback-aware
    variant (`pnl_math.baseline_diff_day_pnl_series_with_fallback`) when a
    `pnl` column is present — SAME trigger positions.py's
    `_with_baseline_diff_day_change` uses, so a row where `realised` AND
    `unrealised` are both exactly 0 but `pnl` is nonzero (e.g. Groww rows
    missing native realised_pnl/unrealised_pnl) resolves identically on
    both paths instead of silently disagreeing (2026-09 Day P&L audit
    round 3, item #4). Falls back to the plain (no-pnl-fallback) series
    when `pnl` is absent, and to the legacy `day_change_val` column
    (apply_day_change_backstop-derived) when realised/unrealised are
    absent entirely — this keeps the sync `_fetch_positions_direct`
    worker (which runs before the baseline is available) unaffected;
    only this post-override rebuild is upgraded.
    """
    # Captured up front — `.attrs` is a plain dict on the DataFrame
    # instance and generally survives `.copy()`/in-place mutation, but
    # this function is the single choke point _perf_fetch_all_broker_data
    # relies on to rebuild `sum_positions` post-override, so the
    # propagation is made explicit here rather than assumed.
    _partial_outage = getattr(raw, 'attrs', {}).get('partial_outage')
    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'pnl', 'day_change_val', 'day_change_percentage'])
        if _partial_outage:
            empty.attrs['partial_outage'] = _partial_outage
        return empty
    if {'realised', 'unrealised'}.issubset(raw.columns):
        from backend.api.algo.pnl_math import (
            baseline_diff_day_pnl_series, baseline_diff_day_pnl_series_with_fallback,
        )
        raw = raw.copy()
        _base = raw['prev_settlement_pnl'] if 'prev_settlement_pnl' in raw.columns else 0.0
        if 'pnl' in raw.columns:
            raw['day_change_val'] = baseline_diff_day_pnl_series_with_fallback(
                raw['realised'], raw['unrealised'], raw['pnl'], _base
            )
        else:
            raw['day_change_val'] = baseline_diff_day_pnl_series(
                raw['realised'], raw['unrealised'], _base
            )
        # baseline_stale (2026-11 Day P&L audit; corrected in the 6D
        # follow-up audit) — a daily_book snapshot-writer gap row must
        # contribute its own lifetime `pnl` here, NOT a hard 0.0, for
        # the SAME reason positions.py:_with_baseline_diff_day_change
        # does — this rollup feeds the performance-refresh
        # `sum_positions` summary, in turn read by NavStrip's P slot AND
        # the `day_val`/`day_pct` grammar metrics (`loss-positions-
        # total` and every other agent condition keyed on Positions
        # scope). A hard 0.0 here silently reads a position that is
        # genuinely losing real money today as flat in the one feed the
        # critical-tier loss guard reads — see
        # pnl_math.baseline_gap_day_pnl_substitute's own docstring.
        if 'baseline_stale' in raw.columns:
            from backend.api.algo.pnl_math import baseline_gap_day_pnl_substitute
            _gap_fallback = (
                pd.to_numeric(raw['pnl'], errors='coerce').apply(
                    baseline_gap_day_pnl_substitute
                ) if 'pnl' in raw.columns
                else pd.Series(0.0, index=raw.index)
            )
            raw['day_change_val'] = raw['day_change_val'].where(
                ~raw['baseline_stale'].fillna(False).astype(bool), _gap_fallback
            )
    sum_cols = [c for c in ('pnl', 'day_change_val') if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index() if sum_cols \
        else pd.DataFrame(columns=['account'] + list(sum_cols))
    # Compute per-account denominator: Σ|prev_close × quantity|
    # Prefer prev_close (post-override canonical column); fall back to close_price
    # (raw broker column) so test fixtures that supply close_price still work.
    _close_col = 'prev_close' if 'prev_close' in raw.columns else (
        'close_price' if 'close_price' in raw.columns else None
    )
    if _close_col and 'quantity' in raw.columns:
        _prev_val_series = (
            pd.to_numeric(raw[_close_col], errors='coerce').fillna(0)
            * pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
        ).abs()
        _raw_w = raw.copy()
        _raw_w['_prev_val'] = _prev_val_series
        denom = _raw_w.groupby('account')['_prev_val'].sum().reset_index()
        grouped = grouped.merge(denom, on='account', how='left').fillna({'_prev_val': 0.0})
    else:
        grouped['_prev_val'] = 0.0
    total_row: dict = {'account': 'TOTAL'}
    for _c in sum_cols:
        total_row[_c] = float(grouped[_c].sum()) if _c in grouped.columns else 0.0
    total_row['_prev_val'] = float(grouped['_prev_val'].sum())
    summary = pd.concat([grouped, pd.DataFrame([total_row])], ignore_index=True)
    open_val = summary['_prev_val']
    if 'day_change_val' in summary.columns:
        dcv = summary['day_change_val']
        summary['day_change_percentage'] = dcv.where(
            open_val == 0,
            dcv / open_val.where(open_val != 0, 1) * 100
        ).where(open_val != 0, 0)
    else:
        summary['day_change_percentage'] = 0.0
    result = summary.drop(columns=['_prev_val'])
    if _partial_outage:
        result.attrs['partial_outage'] = _partial_outage
    return result


def _account_margin_base(df_margins: "pd.DataFrame", account) -> float | None:
    """Total margin base for one account = used margin + available net
    margin ('util debits' + 'net'). Used as the day_pct/pnl_rate_pct
    denominator for POSITIONS (fix #10 — audit defect: notional was
    Σ|prev_close × quantity| over CURRENT rows, which drops closed
    (qty=0) legs from the denominator while their P&L stays in the
    numerator; worked example: -25k realised + one small open leg
    computed to -500% against notional).

    2026-10 audit fix (pnl_pct denominator): the actual formula now
    lives in `backend.api.algo.pnl_math.account_margin_base` so
    `grammar.py`'s `_metric_pnl_pct` resolver can share the SAME
    denominator without creating a circular import (background.py
    imports the agent engine → grammar.py; grammar.py must not import
    background.py back). This function is kept as a thin alias so
    every existing caller in this module (`_apply_positions_margin_pct`
    etc.) keeps working unchanged.
    """
    from backend.api.algo.pnl_math import account_margin_base
    return account_margin_base(df_margins, account)


def _apply_positions_margin_pct(
    summary: "pd.DataFrame", df_margins: "pd.DataFrame",
) -> "pd.DataFrame":
    """Add a `day_change_pct_margin` column to a positions summary frame
    (fix #10): day_change_val / account margin base × 100 — see
    `_account_margin_base` for the denominator rationale.

    MCX lots-vs-contracts — verified, not assumed, before wiring this
    in (per the audit's explicit ask): this denominator is entirely ₹
    sourced from the funds API, with no quantity/lot_size term at all,
    so the historical MCX lots-vs-contracts bug class (CLAUDE.md
    "Critical math guards") cannot reach this computation. The notional
    denominator it replaces was ALSO already lot-safe — `quantity` is
    normalised to contracts by `broker_apis._annotate_lot_size` before
    `_fetch_positions_direct` / `_rebuild_positions_summary` ever read
    it (confirmed by reading `_annotate_lot_size` + `_fetch_positions_local`,
    2026-09 alerts audit) — so no unit bug existed at this specific
    point either way.

    Writes a NEW column rather than overwriting `day_change_percentage`
    (notional-based) — that column has no other confirmed consumer today
    (send_summary's `_summary_positions_rows` only reads `pnl`), but
    leaving it untouched avoids ever having to prove a negative for a
    future caller. NaN where margin data is unavailable for an account;
    `grammar_tokens.metric_day_pct._metric_day_pct` and this module's `_update_pnl_history`
    both treat NaN as "skip" rather than falling back to notional.
    """
    if summary is None or summary.empty or 'account' not in summary.columns:
        return summary
    summary = summary.copy()
    if 'day_change_val' not in summary.columns:
        summary['day_change_pct_margin'] = float('nan')
        return summary
    # Vectorised (no iterrows — perf gate) — one margin-base lookup per
    # DISTINCT account (typically a handful), then a single vectorised
    # divide across the whole frame.
    base_map = {
        acct: _account_margin_base(df_margins, acct)
        for acct in summary['account'].unique()
    }
    bases = pd.to_numeric(summary['account'].map(base_map), errors='coerce')
    dcv = pd.to_numeric(summary['day_change_val'], errors='coerce')
    summary['day_change_pct_margin'] = (dcv / bases) * 100.0
    return summary


def _fetch_positions_direct() -> tuple[pd.DataFrame, pd.DataFrame]:
    from backend.brokers import broker_apis
    from backend.api.algo.pnl_math import apply_day_change_backstop
    from backend.api.routes.positions import (
        _override_stale_ltp_from_ticker, _is_positions_outage,
        _positions_partial_outage_accounts,
    )
    per_acct = broker_apis.fetch_positions()
    # Outage detection — reuses positions.py's `_is_positions_outage` (A2,
    # 2026-09) rather than a parallel implementation. Covers the same two
    # masked-failure shapes: (1) per_acct non-empty but every frame carries
    # attrs['fetch_failed']=True (all accounts have zero rows AND no LKG to
    # substitute — see `_stale_substitute_frame`'s docstring in
    # broker_apis.py, which only sets fetch_failed on the no-LKG branch), or
    # (2) per_acct == [] while accounts are configured. Pre-fix, shape (1)
    # concatenated to an empty-but-well-formed frame and fell straight
    # through the `raw.empty` guard below as a fake "no positions" result —
    # this worker feeds `_perf_fetch_all_broker_data` (background poller:
    # intraday-equity curve, open/close summaries, the loss-* agent engine's
    # sum_positions) AND `_compute_firm_nav` (auth.py — NavCard
    # `/api/auth/firm-nav`, `/api/auth/me/nav`, redundant direct-fetch
    # inside its own day/cum P&L fallback path) directly, so a masked
    # outage silently reported P&L=0 through every one of those surfaces
    # instead of erroring loudly.
    # Shape (2) previously raised an opaque `ValueError: No objects to
    # concatenate` from `pd.concat([])` — same end result (exception
    # propagates to the caller's broad except) but with a confusing message;
    # now raises the same clear outage message as shape (1).
    if _is_positions_outage(per_acct):
        raise RuntimeError(
            "Broker (Kite) returned no positions data — upstream Bad Gateway / "
            "outage (background._fetch_positions_direct)"
        )
    # PARTIAL outage (some, not all, accounts fetch_failed) — must be
    # detected BEFORE pd.concat (attrs are dropped after concat). Carried
    # forward as a `.attrs['partial_outage']` flag on both returned frames
    # (never as a tuple-shape change — other callers depend on the plain
    # (raw, summary) contract) so the agent engine's total-scope leaf
    # (grammar_tokens.scope_positions_total._scope_positions_total) and
    # _update_pnl_history's TOTAL
    # pnl_history sample can both skip/freeze this tick instead of
    # silently evaluating/recording a P&L total that's missing one
    # account's contribution.
    _partial_outage_accts = _positions_partial_outage_accounts(per_acct)
    raw = pd.concat(per_acct, ignore_index=True) if per_acct else pd.DataFrame()
    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'pnl', 'day_change_val', 'day_change_percentage'])
        if _partial_outage_accts:
            raw.attrs['partial_outage'] = _partial_outage_accts
            empty.attrs['partial_outage'] = _partial_outage_accts
        return raw, empty
    # Mirror the ordering of _patch_raw_positions in positions.py:
    #   1. _override_stale_ltp_from_ticker — patch last_price + day_change_val
    #      from the live KiteTicker tick_map for rows where Kite's REST lags.
    #      (Sync function — safe to call from a ThreadPoolExecutor worker.)
    #   2. apply_day_change_backstop — rescue Case 1 + Case 3 where Kite
    #      omits day_change_val for new / fully-closed positions.
    # NOTE: _override_stale_close_from_snapshot is async; it is called by
    # _perf_fetch_all_broker_data after this sync worker returns.
    _override_stale_ltp_from_ticker(raw)
    # Apply the shared Case 1 + Case 3 Day P&L backstop so this task's
    # summary agrees with the /api/positions route (both go through
    # `apply_day_change_backstop`). Without this, the NavStrip P "today"
    # slot ships lifetime pnl for new / fully-closed positions when
    # Kite's REST endpoint ships last_price=0 and the polars enrichment
    # gate zeroes day_change_val.
    raw = apply_day_change_backstop(raw)
    # Include day_change_val in the per-account groupby so the
    # performance TOTAL row has the intraday delta that
    # `_perf_extract_total_pnl_fields` feeds into NavStrip P slot 1.
    sum_cols = [c for c in ('pnl', 'day_change_val') if c in raw.columns]
    if sum_cols:
        grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    else:
        grouped = pd.DataFrame(columns=['account'] + sum_cols)
    # Compute per-account denominator: Σ|prev_close × quantity|
    # Prefer prev_close (post-override canonical column); fall back to close_price
    # (raw broker column) so test fixtures that supply close_price still work.
    _close_col = 'prev_close' if 'prev_close' in raw.columns else (
        'close_price' if 'close_price' in raw.columns else None
    )
    if _close_col and 'quantity' in raw.columns:
        _prev_val_series = (
            pd.to_numeric(raw[_close_col], errors='coerce').fillna(0)
            * pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
        ).abs()
        _raw_copy = raw.copy()
        _raw_copy['_prev_val'] = _prev_val_series
        denom = _raw_copy.groupby('account')['_prev_val'].sum().reset_index()
        grouped = grouped.merge(denom, on='account', how='left').fillna({'_prev_val': 0.0})
    else:
        grouped['_prev_val'] = 0.0
    total_row = {'account': 'TOTAL'}
    for _c in sum_cols:
        total_row[_c] = grouped[_c].sum() if _c in grouped.columns else 0.0
    total_row['_prev_val'] = float(grouped['_prev_val'].sum())
    total   = pd.DataFrame([total_row])
    summary = pd.concat([grouped, total], ignore_index=True)
    open_val = summary['_prev_val']
    if 'day_change_val' in summary.columns:
        dcv = summary['day_change_val']
        summary['day_change_percentage'] = dcv.where(
            open_val == 0,
            dcv / open_val.where(open_val != 0, 1) * 100
        ).where(open_val != 0, 0)
    else:
        summary['day_change_percentage'] = 0.0
    summary = summary.drop(columns=['_prev_val'])
    if _partial_outage_accts:
        raw.attrs['partial_outage'] = _partial_outage_accts
        summary.attrs['partial_outage'] = _partial_outage_accts
    return raw, summary


def _fetch_settlement_closes() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Raw close_price fetch for CloseReset — no enrichment, no backfill, no token needed."""
    from backend.brokers import broker_apis
    try:
        frames_h = broker_apis.fetch_holdings(raw_only=True)
        df_h = pd.concat(frames_h, ignore_index=True) if frames_h else pd.DataFrame()
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] raw holdings close fetch failed: %s", exc)
        df_h = pd.DataFrame()
    try:
        frames_p = broker_apis.fetch_positions(raw_only=True)
        df_p = pd.concat(frames_p, ignore_index=True) if frames_p else pd.DataFrame()
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] raw positions close fetch failed: %s", exc)
        df_p = pd.DataFrame()
    return df_h, df_p


def _bg_build_underlying_keys(
    df_positions: "pd.DataFrame",
) -> "dict[str, str]":
    """Return {underlying_name: kite_ltp_key} for every distinct F&O symbol
    in df_positions.  Pure computation; no IO."""
    from backend.api.algo.derivatives import parse_tradingsymbol, option_underlying_quote_key
    out: dict[str, str] = {}
    for sym in df_positions['tradingsymbol'].dropna().astype(str).unique():
        parsed = parse_tradingsymbol(sym)
        if not parsed:
            continue
        name = parsed.get('root')
        ltp_key = option_underlying_quote_key(sym)
        if name and ltp_key:
            out.setdefault(name, ltp_key)
    return out


def _bg_extract_ltp_from_resp(
    underlyings: "dict[str, str]",
    resp: dict,
) -> "dict[str, float]":
    """Map broker.ltp() response back to {underlying_name: float}."""
    out: dict[str, float] = {}
    for name, key in underlyings.items():
        quote = resp.get(key) or {}
        ltp = quote.get('last_price')
        if ltp is None:
            continue
        try:
            out[name] = float(ltp)
        except (TypeError, ValueError):
            continue
    return out


def _resolve_spot_prices(df_positions: pd.DataFrame) -> dict[str, float]:
    """Fetch underlying spot LTPs for every distinct option/future
    underlying in the open position book. One broker.ltp call covers
    every flavour (NSE index, stock options, MCX commodity futures).

    Returns {underlying_name: ltp}. Empty dict on broker failure or
    empty book. Consumed by ctx.spot_prices for the expiry-aware
    grammar resolvers (is_itm / is_ntm).
    """
    if df_positions is None or df_positions.empty or 'tradingsymbol' not in df_positions.columns:
        return {}
    underlyings = _bg_build_underlying_keys(df_positions)
    if not underlyings:
        # Observability (2026-12-01): was silent. Visible at INFO so a
        # NavStrip "Theoretical Day P&L" slot stuck on "—" despite real
        # F&O positions held is diagnosable from logs alone.
        logger.info(
            "[SPOT-PRICES] no F&O underlyings resolved from df_positions — "
            "theoretical loss features will show null this tick"
        )
        return {}
    try:
        from backend.brokers.registry import get_market_data_broker
        broker = get_market_data_broker()
        resp = broker.ltp(list(underlyings.values())) or {}
    except Exception as e:
        # Observability (2026-12-01): raised from DEBUG to INFO — a
        # grammar-resolver reprice failure downstream of this is otherwise
        # undiagnosable from prod logs (INFO floor), since DEBUG is never
        # written there.
        logger.info(f"[SPOT-PRICES] _resolve_spot_prices: broker.ltp failed: {e}")
        return {}
    return _bg_extract_ltp_from_resp(underlyings, resp)


# ---------------------------------------------------------------------------
# Async wrappers — run blocking calls in thread pool
# ---------------------------------------------------------------------------

async def _run(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, fn, *args)


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------

async def _load_market_from_db():
    """Return MarketResponse if a DB row exists at all, else None.

    2026-09 scheduling fix: this function is called by BOTH the live
    request path (`market._db_or_gemini`) and the background startup
    hydration path (`_task_market`) — it must serve whatever row exists
    REGARDLESS OF AGE. A calendar-day-aware "is this stale" check belongs
    ONLY in `_market_needs_refresh_today()` (background/startup-catchup
    path). Putting an age gate here (the pre-fix behaviour: None once the
    row turned 24h old) meant every cold-cache click between IST midnight
    and whenever the proactive refresh actually completed fell through to
    a live, BLOCKING Gemini call from `_db_or_gemini` — reproducing the
    exact multi-second page-load delay this scheduling redesign exists to
    eliminate, just shifted to a different time window. None is returned
    ONLY when literally no row exists at all (first-ever boot, empty DB)
    — `_db_or_gemini` falls through to a live inline Gemini call in that
    one case, by design.

    The `refreshed_at` field is derived FROM `generated_at` (the Postgres
    timestamp of when the content was actually written to the DB), not
    from the persisted `refreshed_at` string. Both values come from the
    same write moment originally, but tying the rendered stamp to the
    SQL column makes it unambiguous: the timestamp the operator sees
    is exactly when this content was last updated, even if a future
    code path (e.g. a background re-formatter) updates the string field
    independently."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.api.schemas import MarketResponse
    from backend.shared.helpers.date_time_utils import format_dual_tz

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return None
        return MarketResponse(
            content=row.content,
            cycle_date=row.cycle_date,
            refreshed_at=format_dual_tz(row.generated_at),
        )
    except Exception as e:
        logger.error(f"Background: market DB load failed: {e}")
        return None


async def _market_needs_refresh_today() -> bool:
    """True when no MarketReport row exists yet, or its `generated_at`
    (converted to an IST calendar date) isn't today.

    Used ONLY by the background scheduled/startup-catchup path
    (`_daily_content_refresh_cycle` / `_task_market`'s startup check) —
    never by the live request path. See `_load_market_from_db` docstring
    for why the two checks must stay separate."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return True
        return row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date()
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] market freshness check failed (assume stale): {e}")
        return True


async def _save_market_to_db(resp) -> None:
    """Upsert id=1 row with the latest market report.

    The async engine is bound to the main event loop. When this runs on
    another loop, hand the write to the main loop and await it here.
    """
    import asyncio
    from backend.api.persistence import write_queue
    main = write_queue.get_main_loop()
    if main is not None and main.is_running() and asyncio.get_running_loop() is not main:
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_save_market_row(resp), main))
        return
    await _save_market_row(resp)


async def _save_market_row(resp) -> None:
    from datetime import datetime, timezone
    from backend.api.database import async_session
    from backend.api.models import MarketReport

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
            now_utc = datetime.now(timezone.utc)
            if row:
                row.content = resp.content
                row.cycle_date = resp.cycle_date
                row.refreshed_at = resp.refreshed_at
                row.generated_at = now_utc
            else:
                s.add(MarketReport(
                    id=1, content=resp.content, cycle_date=resp.cycle_date,
                    refreshed_at=resp.refreshed_at, generated_at=now_utc,
                ))
            await s.commit()
        logger.info("Background: market report saved to DB")
    except Exception as e:
        logger.error(f"Background: market DB save failed: {e}")


async def _task_market(state: dict) -> None:
    """
    Startup only: hydrate the in-process cache from whatever MarketReport
    DB row exists (regardless of age — a stale row is still infinitely
    better than blocking the first visitor on a live Gemini call), then
    kick the shared daily content-refresh cycle in case today's report
    is missing (`_spawn_daily_content_refresh` — a no-op if that cycle
    is already running, e.g. this startup races the 05:30 wake-up).

    2026-09 scheduling redesign: the OLD independent daily while-loop
    (re-warmed on its own `performance.market_refresh_time` clock,
    default 08:30 IST) is retired — a double scheduler would generate
    the Gemini report twice a day, with the later run overwriting the
    morning's content for no reason. Market now refreshes ONLY from
    `_daily_content_refresh_cycle`, spawned once from the SAME 05:30 IST
    wake-up `_task_holiday_refresh` already uses (one shared clock, not
    two independent ones).

    IMPORTANT — this coroutine returns almost immediately (hydrate +
    spawn, no loop). It MUST be scheduled as a plain one-shot
    `asyncio.create_task`, NOT wrapped in `_supervised` (`_supervised`
    is `while True: await coro_fn()` with no break on a normal return —
    wrapping a function that returns quickly would re-invoke it in a
    tight infinite loop, hammering the DB and re-spawning the daily
    cycle nonstop). The body is wrapped in its own try/except here
    instead, since there's no supervisor to catch a crash.
    """
    from backend.api.cache import _store
    import time as _time

    try:
        cached = await _load_market_from_db()
        if cached:
            _store["market"] = (_time.monotonic() + 86400, cached)
            logger.info(f"Background: market cache hydrated from DB (cycle {cached.cycle_date})")
        else:
            logger.info("Background: no market report in DB yet (first-ever boot)")

        _spawn_daily_content_refresh()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Background: market startup task failed: {e}")


# ═════════════════════════════════════════════════════════════════════════
#  Shared daily content-refresh cycle (2026-09) — market + news
# ═════════════════════════════════════════════════════════════════════════
#
# ONE shared wake-up trigger, spawned from _task_holiday_refresh's existing
# 05:30 IST wake-up (no trading-day gate, same as holiday refresh itself)
# AND from _task_market's startup path (catch-up — fires at ANY hour if
# today's refresh hasn't happened yet). `_DAILY_CONTENT_TASK` is a
# module-level handle so a startup race against the 05:30 wake-up (or the
# wake-up firing twice) never spawns a second concurrent cycle — Gemini's
# free-tier budget doesn't want two runs a day, and news's accumulate
# (purge+insert) must never overlap itself.
#
# The spawned task is fire-and-forget (asyncio.create_task, NOT awaited) —
# a hung Gemini/RSS call inside this cycle must never stall
# _task_holiday_refresh's own retry-until-08:00 loop for the holiday
# calendar, and vice versa. Not wrapped in `_supervised` (that wrapper
# loops forever; this cycle is meant to finish once per day), so its own
# body is wrapped in try/except here so a crash is logged, not silent.

_DAILY_CONTENT_TASK: "asyncio.Task | None" = None


def _daily_content_generation_enabled() -> bool:
    """True on prod (main branch) only.

    2026-09: prod is the SOLE generator for market/news content — the
    Gemini market-summary call and the news RSS accumulate (and, as of
    2026-12, the Gemini market-outlook call) are public, non-account-specific,
    and identical between environments, so
    running them independently on both dev and prod (both waking on the
    same 05:30 IST trigger) doubled Gemini quota usage and duplicate RSS
    egress for no operator benefit. Dev's `/api/market` and `/api/news`
    routes instead proxy-read prod's already-generated content over
    loopback (`backend/api/helpers/dev_content_proxy.py`).

    Reuses the same `deploy_branch` config signal `_task_deploy_sync_check()`
    reads (and `is_prod_branch()` already exposes) — deliberately not a new
    flag. Pure function, no subprocess/DB access, safe to call every tick."""
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


def _spawn_daily_content_refresh() -> None:
    """Fire-and-forget spawn of `_daily_content_refresh_cycle`, guarded
    against double-spawn."""
    global _DAILY_CONTENT_TASK
    if _DAILY_CONTENT_TASK is not None and not _DAILY_CONTENT_TASK.done():
        logger.info("[DAILY-CONTENT] refresh already in flight — skip spawn")
        return

    async def _guarded() -> None:
        try:
            await _daily_content_refresh_cycle()
        except Exception as e:
            logger.error(f"[DAILY-CONTENT] cycle crashed: {e}")

    _DAILY_CONTENT_TASK = asyncio.create_task(_guarded())


# ═════════════════════════════════════════════════════════════════════════
#  Daily P&L/tradebook/ledger incremental sync (2026-12-01)
# ═════════════════════════════════════════════════════════════════════════
#
# Operator instruction: "there is a 5:30 event, you can add refresh to it
# with no negative consequence to existing 5:30 event" — piggybacks on the
# SAME 05:30 IST wake-up `_task_holiday_refresh` already uses, via the
# identical fire-and-forget spawn shape `_spawn_daily_content_refresh`
# (above) already established: a module-level task handle guards against
# a double-spawn race, the spawned task is NEVER awaited inline (a slow or
# hung sync run must never delay `_task_holiday_refresh`'s own
# retry-until-08:00 loop, and vice versa — the only thing shared is the
# wake-up MOMENT, not either task's outcome), and its own body is wrapped
# in try/except since it isn't `_supervised`.
#
# Unlike the content-refresh cycle (a Gemini/RSS call made directly from
# this process), the actual sync work is a SEPARATE OS SUBPROCESS per step
# (`asyncio.create_subprocess_exec`, the same pattern `_task_perf_snapshot`
# already uses for `perf_baseline.py`/`perf_capture_run.sh`) — never an
# in-process import of `scripts.kite_console_pnl_sync`/`scripts.dhan_pnl_sync`.
# `kite_console_pnl_sync.py` drives a real Playwright browser; running
# browser automation inside `ramboq_api`'s own event loop/process is the
# same OOM/blocking risk class as the Aug 11-12 2026 incident documented
# elsewhere in CLAUDE.md — this module's whole design, right down to the
# perf-snapshot precedent it borrows from, exists to avoid repeating it.
#
# Prod-only (same gate `_daily_content_generation_enabled()` uses, same
# reasoning): both scripts hit real, shared-budget/rate-limited external
# resources (a real Kite Console browser session, Dhan's REST API) tied to
# the SAME real broker accounts regardless of which environment's process
# triggers them — running this on both dev and prod would double real
# external traffic against those accounts for no benefit, the exact
# problem that gate already exists to prevent for Gemini/RSS. Dev's own
# `broker_pnl_history` copy (in `ramboq_dev`) simply does not get a daily
# automated refresh today; an operator-triggered manual run (backfill or
# otherwise) against dev remains unaffected by this gate.
#
# Each of the three steps below reconciles against `daily_book` and alerts
# on a genuine disagreement ENTIRELY INSIDE the script itself (see
# `_run_reconciliation_and_alert()` in kite_console_pnl_sync.py and the
# mirrored Dhan call) — this wrapper's own job is only to launch each
# step, give it a generous timeout, and make sure a LAUNCH failure or a
# timeout (a failure mode the script's own alerting never gets a chance to
# see, since it never got to run) is never silent. One step's failure
# never blocks the next — e.g. a Dhan outage must not skip Kite's sync,
# and a tradebook/ledger sync failure must still let `derive-pnl` attempt
# a best-effort run against whatever tradebook data already exists.

_PNL_SYNC_TASK: "asyncio.Task | None" = None

# Generous but bounded — a real Kite Console Playwright session across
# several accounts can legitimately take minutes; this runs once a day in
# the background, never time-critical to the second. `_task_holiday_refresh`
# is never blocked waiting on this (see module comment above), so a long
# step here has no knock-on effect on anything else.
_PNL_SYNC_STEP_TIMEOUT_S = 900

# 2026-12-04 — the Kite Console step's FIRST-EVER clean run (confirmed
# live: 2026-12-03, killed at the 900s cap while still making real
# progress — tradebook/ledger files for both accounts were still
# landing at 00:11, 11 minutes in) needs far longer than every
# subsequent run will: `mark_synced_through()` is written only once, at
# the very end of a successful run, so a run killed mid-way never
# records progress and the NEXT day's run restarts the SAME large
# backfill-shaped scrape from scratch — a loop that can never complete
# on the default 900s budget. Scoped to the Kite step alone (Dhan's
# steps already complete in seconds) and generous on purpose: this is a
# background, once-the-marker-exists-never-this-slow-again job, not a
# repeating cost.
_PNL_SYNC_KITE_STEP_TIMEOUT_S = 2700


async def _run_pnl_sync_step(
    label: str, argv: "list[str]", *, root, timeout_s: int = _PNL_SYNC_STEP_TIMEOUT_S,
) -> None:
    """One subprocess step — launches `argv` (already including the
    venv python path), waits up to `timeout_s` (defaults to
    `_PNL_SYNC_STEP_TIMEOUT_S`), logs the outcome. Never raises — a
    launch failure, a timeout, or a non-zero exit are all logged
    (CRITICAL, so the existing ERROR_AGENT catch-all alert pipeline
    picks it up — see CLAUDE.md's alert-pipeline entries for why a bare
    `logger.critical` is the correct, minimal way to guarantee a failure
    here is never silent, with no account identity of its own to mask
    at this level)."""
    logger.info("[PNL-SYNC] %s: %s", label, " ".join(argv))
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_s,
            )
        except asyncio.TimeoutError:
            proc.kill()
            logger.critical(
                "[PNL-SYNC] %s timed out after %ds — killed",
                label, timeout_s,
            )
            return
    except Exception as exc:
        logger.critical("[PNL-SYNC] %s failed to launch: %s", label, exc)
        return

    if proc.returncode != 0:
        logger.critical(
            "[PNL-SYNC] %s exited %d — stderr: %s",
            label, proc.returncode, (stderr or b"").decode("utf-8", "replace")[:500],
        )
    else:
        logger.info("[PNL-SYNC] %s completed ok", label)


async def _daily_pnl_sync_cycle() -> None:
    """The three incremental steps, in order, each independent — see the
    module comment above for why subprocess (never in-process import) and
    why one step's failure never blocks the next."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent.parent
    venv_py = root / "venv" / "bin" / "python"
    python = str(venv_py) if venv_py.exists() else "python"

    # Ordered list, not three hardcoded calls — adding a future Groww
    # sync script (operator: "in future for Groww too") is a one-line
    # addition here once that script exists, not a redesign.
    steps = [
        ("kite sync (P&L + tradebook + ledger)",
         [python, "-m", "scripts.kite_console_pnl_sync", "--mode", "sync"],
         _PNL_SYNC_KITE_STEP_TIMEOUT_S),
    ]
    for label, argv, timeout_s in steps:
        await _run_pnl_sync_step(label, argv, root=root, timeout_s=timeout_s)

    # entry_baseline_reconcile — runs IN-PROCESS (never a subprocess; see
    # that module's own docstring for why), AFTER the Kite tradebook sync
    # step above so the `broker_pnl_history` rows it reads already exist,
    # and BEFORE the Dhan steps below so a slow/failing reconciliation run
    # never blocks Dhan's own sync. Independently wrapped — its own
    # internal try/except never raises, this outer one is pure defense in
    # depth, matching every other step in this cycle's "one step's
    # failure never blocks the next" rule.
    try:
        from backend.api.algo.entry_baseline_reconcile import run_entry_baseline_reconciliation
        await run_entry_baseline_reconciliation()
    except Exception as exc:
        logger.critical(f"[PNL-SYNC] entry-baseline reconciliation crashed: {exc}")

    steps = [
        ("dhan sync (tradebook + ledger, incremental default)",
         [python, "-m", "scripts.dhan_pnl_sync"],
         _PNL_SYNC_STEP_TIMEOUT_S),
        ("dhan derive-pnl (FIFO P&L from the tradebook just synced)",
         [python, "-m", "scripts.dhan_pnl_sync", "--mode", "derive-pnl", "--write"],
         _PNL_SYNC_STEP_TIMEOUT_S),
    ]
    for label, argv, timeout_s in steps:
        await _run_pnl_sync_step(label, argv, root=root, timeout_s=timeout_s)


def _spawn_daily_pnl_sync() -> None:
    """Fire-and-forget spawn of `_daily_pnl_sync_cycle`, guarded against
    double-spawn — byte-identical shape to `_spawn_daily_content_refresh`
    above. Prod-only; see the module comment for why."""
    from backend.shared.helpers.utils import is_prod_branch

    if not is_prod_branch():
        return

    global _PNL_SYNC_TASK
    if _PNL_SYNC_TASK is not None and not _PNL_SYNC_TASK.done():
        logger.info("[PNL-SYNC] cycle already in flight — skip spawn")
        return

    async def _guarded() -> None:
        try:
            await _daily_pnl_sync_cycle()
        except Exception as e:
            logger.error(f"[PNL-SYNC] cycle crashed: {e}")

    _PNL_SYNC_TASK = asyncio.create_task(_guarded())


async def _perform_market_refresh_once() -> bool:
    """One market-refresh attempt: Gemini fetch (offloaded to executor) +
    cache prime + best-effort DB persist. Returns True on success, False
    to signal the caller should retry.

    2026-09 audit fix: `_save_market_to_db` swallows every exception
    internally and never signals failure to its caller (defensive — a
    transient DB hiccup during a background save must not crash this
    cycle). Pre-fix, this function called `cache.invalidate("market")`
    after the (unchecked) DB save, so a DB write failure silently
    discarded the freshly-generated Gemini content: invalidate just
    clears the key, and the NEXT request's `_db_or_gemini` would then
    read the OLD (unsaved) DB row instead of the content just paid for
    with a real Gemini call. Fix: prime the cache DIRECTLY with the
    fresh result — `cache.put`, not `cache.invalidate` — BEFORE the DB
    save, so this process serves the fresh content regardless of
    whether persistence succeeds. `_save_market_to_db` still runs
    (best-effort persistence for other processes / the next restart);
    its own failure is logged but no longer discards anything."""
    from backend.api.routes.market import fetch_fresh
    from backend.api import cache as _cache_mod

    try:
        result = await _run(fetch_fresh)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market fetch raised: {e}")
        return False
    if result is None:
        logger.warning("[DAILY-CONTENT] market: Gemini returned empty — will retry")
        return False

    _cache_mod.put("market", result, ttl_seconds=86400)
    try:
        # _save_market_to_db already swallows every exception internally
        # in production — this outer catch is pure defense-in-depth so a
        # pathological failure here can never turn "the cache is already
        # correctly primed" into an incorrectly-signalled retry.
        await _save_market_to_db(result)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market DB save raised unexpectedly: {e}")

    logger.info(f"[DAILY-CONTENT] market refreshed for cycle {get_cycle_date(hours=0, mins=0)}")
    try:
        from backend.api.routes.ws import broadcast
        import json
        broadcast(json.dumps({"event": "market_updated", "refreshed_at": timestamp_display()}))
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market WS broadcast failed: {e}")
    return True


async def _perform_news_refresh_once() -> bool:
    """Thin wrapper around news.py's `_perform_news_daily_refresh_once` —
    kept here so `_daily_content_refresh_cycle` only imports from
    background module scope, matching `_perform_market_refresh_once`'s
    shape. Name kept as "refresh" (not renamed) — it never truncated,
    it's news.py's own inner function that was renamed off "reset"."""
    from backend.api.routes.news import _perform_news_daily_refresh_once
    return await _perform_news_daily_refresh_once()


async def _outlook_needs_refresh_today() -> bool:
    """True when no MarketOutlook row exists yet, or its `generated_at`
    (converted to an IST calendar date) isn't today. Same shape as
    `_market_needs_refresh_today` — background-path-only check."""
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
        if not row:
            return True
        return row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date()
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook freshness check failed (assume stale): {e}")
        return True


async def _load_outlook_from_db():
    """Return MarketOutlookResponse if a DB row exists at all, else None.

    Mirrors `_load_market_from_db` — serves whatever row exists REGARDLESS
    OF AGE (the live `/api/market/outlook` route; freshness is solely the
    background cycle's job via `_outlook_needs_refresh_today`)."""
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook
    from backend.api.schemas import MarketOutlookResponse
    from backend.shared.helpers.date_time_utils import format_dual_tz

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
        if not row:
            return None
        return MarketOutlookResponse(
            content=row.content,
            cycle_date=row.cycle_date,
            refreshed_at=format_dual_tz(row.generated_at),
        )
    except Exception as e:
        logger.error(f"Background: outlook DB load failed: {e}")
        return None


async def _save_outlook_to_db(resp) -> None:
    """Upsert id=1 row with the latest market outlook. Same cross-loop
    hand-off shape as `_save_market_to_db` — see its docstring."""
    import asyncio as _asyncio
    from backend.api.persistence import write_queue
    main = write_queue.get_main_loop()
    if main is not None and main.is_running() and _asyncio.get_running_loop() is not main:
        await _asyncio.wrap_future(_asyncio.run_coroutine_threadsafe(_save_outlook_row(resp), main))
        return
    await _save_outlook_row(resp)


async def _save_outlook_row(resp) -> None:
    from datetime import datetime, timezone
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
            now_utc = datetime.now(timezone.utc)
            if row:
                row.content = resp.content
                row.cycle_date = resp.cycle_date
                row.refreshed_at = resp.refreshed_at
                row.generated_at = now_utc
            else:
                s.add(MarketOutlook(
                    id=1, content=resp.content, cycle_date=resp.cycle_date,
                    refreshed_at=resp.refreshed_at, generated_at=now_utc,
                ))
            await s.commit()
        logger.info("Background: market outlook saved to DB")
    except Exception as e:
        logger.error(f"Background: outlook DB save failed: {e}")


async def _todays_market_report_content() -> "str | None":
    """Direct DB read of TODAY's MarketReport content only — used solely
    as the input to the outlook prompt. Distinct from `_load_market_from_db`
    (which serves the live route regardless of age): the outlook must only
    ever be generated from today's market report, never a stale one, since
    `_save_market_to_db` swallows save failures and the DB row could
    legitimately still be yesterday's. Returns None when no row exists, or
    the row isn't from today."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return None
        if row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date():
            return None
        return row.content
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook: market report read failed: {e}")
        return None


async def _perform_outlook_refresh_once() -> bool:
    """One outlook-refresh attempt — Gemini fetch (offloaded to executor)
    + cache prime + best-effort DB persist, same shape as
    `_perform_market_refresh_once`. Consumes today's already-generated
    MarketReport content and recent news headlines as prompt inputs, so
    callers must only invoke this once both have succeeded for today (see
    `_attempt_outlook_refresh_if_ready`). Returns True on success, False
    to signal the caller should retry."""
    from backend.shared.helpers import genai_api
    from backend.api.routes.news import _build_news_response_from_db
    from backend.api.schemas import MarketOutlookResponse
    from backend.api import cache as _cache_mod

    market_content = await _todays_market_report_content()
    if market_content is None:
        logger.warning("[DAILY-CONTENT] outlook: today's market report not ready — will retry")
        return False

    try:
        news_resp = await _build_news_response_from_db()
        headlines = [it.title for it in news_resp.items[:50]]
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook: news read failed ({e}) — proceeding with none")
        headlines = []

    try:
        content = await _run(genai_api.get_market_outlook, market_content, headlines)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] outlook fetch raised: {e}")
        return False
    if content is None:
        logger.warning("[DAILY-CONTENT] outlook: Gemini returned empty — will retry")
        return False

    result = MarketOutlookResponse(
        content=content,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
    )
    _cache_mod.put("market_outlook", result, ttl_seconds=86400)
    try:
        # _save_outlook_to_db already swallows every exception internally
        # (mirrors _save_market_to_db) — this outer catch is pure
        # defense-in-depth, matching _perform_market_refresh_once's shape.
        await _save_outlook_to_db(result)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] outlook DB save raised unexpectedly: {e}")

    logger.info(f"[DAILY-CONTENT] outlook refreshed for cycle {get_cycle_date(hours=0, mins=0)}")
    return True


async def _attempt_outlook_refresh_if_ready(market_done: bool, news_done: bool) -> bool:
    """Returns True once the outlook already exists for today, OR once it
    was just successfully generated this pass. Generation is attempted
    only after BOTH market and news have succeeded this day, since the
    outlook prompt consumes their content as input — if either isn't done
    yet, this simply reports whatever `_outlook_needs_refresh_today` says
    (never attempts, never silently marks itself done)."""
    outlook_done = not await _outlook_needs_refresh_today()
    if outlook_done or not (market_done and news_done):
        return outlook_done
    return await _perform_outlook_refresh_once()


async def _daily_content_refresh_cycle() -> None:
    """Retry-every-30-min loop, hard stop at 08:00 IST — attempts whatever
    (market / news / outlook) hasn't succeeded yet each pass. Runs every
    calendar day, no trading-day gate (same shape as
    `_task_holiday_refresh`'s own retry loop). The news retention purge
    (2-year rolling window) also runs once per pass, unconditionally —
    it's a cheap marker check once the current year's purge has already
    run, and gating it behind the market/news/outlook give-up logic would
    mean it never runs at all on a day where everything else is already
    fresh at pass 1.

    2026-09: no-ops entirely on dev — see `_daily_content_generation_enabled`.
    Dev serves market/news/outlook via the loopback proxy to prod instead
    of ever calling Gemini or truncating its own news table. Safe to spawn
    repeatedly (every 05:30 wake-up, every `_task_market` startup) since
    each call just returns immediately."""
    if not _daily_content_generation_enabled():
        logger.info(
            "[DAILY-CONTENT] dev environment (deploy_branch != main) — "
            "generation skipped; market/news/outlook are served via "
            "loopback proxy from prod instead (see dev_content_proxy.py)"
        )
        return

    while True:
        market_done = not await _market_needs_refresh_today()
        if not market_done:
            market_done = await _perform_market_refresh_once()

        from backend.api.routes.news import _news_needs_reset_today
        news_done = not await _news_needs_reset_today()
        if not news_done:
            news_done = await _perform_news_refresh_once()

        outlook_done = await _attempt_outlook_refresh_if_ready(market_done, news_done)

        try:
            from backend.api.routes.news import _perform_news_retention_purge_once
            await _perform_news_retention_purge_once()
        except Exception as e:
            logger.error(f"[DAILY-CONTENT] news retention purge step failed: {e}")

        if market_done and news_done and outlook_done:
            logger.info("[DAILY-CONTENT] cycle complete for today")
            return

        now_ist = timestamp_indian()
        if now_ist.hour >= 8:
            logger.warning(
                f"[DAILY-CONTENT] give-up after 08:00 IST — "
                f"market_done={market_done} news_done={news_done} "
                f"outlook_done={outlook_done}"
            )
            return
        await asyncio.sleep(30 * 60)


async def _task_news_keepwarm() -> None:
    """Recurring intraday keep-warm — re-primes the plain "news" cache
    key every 5 minutes so a visitor's request almost never hits a cold
    RSS fetch (which can take several seconds across the configured feeds).

    Scoped to the plain "news" key ONLY — never "news_scored" (that
    variant calls Gemini per-headline for sentiment tagging; the public
    /market page's fetchNews() never requests `sentiment=true`, so
    warming it would burn free-tier Gemini quota for a variant nobody
    asks for).

    5 minutes (not 10, not 60) is deliberate: the plain RSS-only path
    calls zero Gemini, so there is no AI-quota concern justifying a
    longer interval, and 5 minutes keeps the residual cold-cache window
    tight relative to the news route's own 60s in-process cache TTL.
    The cache.put TTL here (360s) is intentionally longer than the
    5-minute interval so a slightly-delayed warm cycle never lets the
    primed entry expire before the next one runs.

    Independent of `_daily_content_refresh_cycle` — this is its own
    supervised interval loop; the "one shared clock" rule applies only
    to the once-daily 05:30 wake-up, not this recurring keep-warm.

    2026-09: on dev, each iteration is a no-op (see
    `_daily_content_generation_enabled` / `_news_keepwarm_once`) — dev's
    "news" cache key is instead served by `NewsController`'s own loopback
    proxy to prod, which primes its own short-TTL cache on demand."""
    while True:
        try:
            await _news_keepwarm_once()
        except Exception as e:
            logger.error(f"[NEWS-KEEPWARM] failed: {e}")
        await asyncio.sleep(5 * 60)


async def _news_keepwarm_once() -> None:
    """One keep-warm iteration's body, factored out of `_task_news_keepwarm`'s
    while-loop so it's directly unit-testable (no sleep/loop to work around).

    No-ops on dev — see `_daily_content_generation_enabled`."""
    if not _daily_content_generation_enabled():
        logger.debug(
            "[NEWS-KEEPWARM] dev environment — skip (served via loopback "
            "proxy from prod instead)"
        )
        return

    from backend.api.routes.news import _fetch_and_accumulate
    from backend.api import cache as _cache_mod

    fresh = await _fetch_and_accumulate()
    # Never prime the cache with an empty result — _fetch_and_accumulate
    # returns items=[] on a DB read failure (e.g. a transient race against
    # _perform_news_daily_refresh_once's purge+insert), and priming that for
    # 360s would freeze the news feed BLANK for six minutes — the exact
    # "silently collapse to empty" failure CLAUDE.md's staleness-freeze
    # rule forbids. An empty fetch simply skips this cycle; the previous
    # good cache entry (or the route's own TTL) keeps serving until the
    # NEXT keep-warm cycle succeeds.
    if fresh.items:
        _cache_mod.put("news", fresh, ttl_seconds=360)


_PERF_KICK_EVENT: asyncio.Event | None = None


def kick_performance() -> bool:
    """Wake `_task_performance` immediately instead of waiting for its
    next 5-min cycle. Called by the sim driver when an iteration
    auto-stops so the live engine resumes within one broker round-trip
    instead of leaving a 5-min agent gap. No-op if the event hasn't
    been initialized (pre-startup, or _task_performance not running)."""
    if _PERF_KICK_EVENT is None:
        return False
    _PERF_KICK_EVENT.set()
    return True


async def _perf_probe_open_segments(
    segments: list[dict],
    holiday_cache: dict,
    now,
) -> list[dict]:
    """Fan out open-segment probes for every segment in parallel.
    Returns the subset whose exchange is currently open (calendar +
    live-quote probe). Each probe runs in `asyncio.to_thread` so the
    blocking Kite check doesn't stall the event loop.

    2026-10-20 fix (Defect 2 unification) — the legacy direct
    `is_market_open()` call here never passed `evening_open_on_holidays=`
    (sourced from the real YAML block via `_yaml_segment_for_gate()`), so
    an MCX evening session on an equity holiday always read closed.
    Deliberately does NOT pass the sessions kwarg — unlike the YAML-config-shaped
    call sites (market.py/quote.py/watchlist.py), `seg` here is a
    *gate*-shaped dict from `_get_segments()` (`seg['hours_start']` /
    `seg['hours_end']`), which already carries the gate's own, per-date
    `exchange_schedule`-sourced window (today just the recurring
    08:00-23:30 default, but a future DST-adjusted or Muhurat override
    row is read from the SAME source) — overriding with the YAML's
    static `sessions` list would silently discard that per-date accuracy.
    """
    from backend.shared.helpers.date_time_utils import is_market_open
    def _probe_open(seg):
        exch = seg['holiday_exchange']
        try:
            from backend.brokers.broker_apis import fetch_special_sessions
            special = fetch_special_sessions(exch)
        except Exception:
            special = []
        return is_market_open(
            now, holiday_cache.get(exch, set()),
            seg['hours_start'], seg['hours_end'],
            exchange=exch,
            evening_open_on_holidays=bool(
                _yaml_segment_for_gate(exch).get("evening_open_on_holidays", False)
            ),
            special_sessions=special,
        )
    open_results = await asyncio.gather(*(
        asyncio.to_thread(_probe_open, seg) for seg in segments
    ))
    return [seg for seg, ok in zip(segments, open_results) if ok]


async def _perf_fetch_all_broker_data() -> tuple:
    """Serial broker fetches: (df_holdings, sum_holdings, df_positions,
    sum_positions, df_margins). Serial by design — parallel calls raced
    the daily Kite token-refresh (each call kicks its own login + 2FA
    at 23h). Each op capped at 45s so a wedged cycle doesn't wedge the
    poller forever."""
    try:
        (df_holdings, sum_holdings) = await asyncio.wait_for(
            _run(_fetch_holdings_direct), timeout=45
        )
        try:
            from backend.api.routes.holdings import (
                _override_stale_close_for_holdings, _pin_pending_open_holdings,
            )
            from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
            await _override_stale_close_for_holdings(df_holdings)
            # Item 1 (2026-10-22) — this path feeds sum_holdings into the
            # loss-* agent engine AND the NavStrip P badge via
            # `_perf_run_agent_engine`/intraday-equity below; it must get
            # the same pending-open pin the live `/api/holdings` route
            # gets, or the live incident's phantom Day P&L move survives
            # here even after the route itself is fixed.
            if not df_holdings.empty and 'exchange' in df_holdings.columns:
                await prewarm_pending_open_segments(
                    {str(e).upper() for e in df_holdings['exchange'].dropna().unique()}
                )
                _pin_pending_open_holdings(df_holdings)
            sum_holdings = _rebuild_holdings_summary(df_holdings)
        except Exception as _oe:
            logger.warning(f"[PERF] holdings close-override failed (summary unchanged): {_oe}")
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=holdings timeout=45s")
        df_holdings, sum_holdings = pd.DataFrame(), pd.DataFrame()

    try:
        (df_positions, sum_positions) = await asyncio.wait_for(
            _run(_fetch_positions_direct), timeout=45
        )
        try:
            from backend.api.routes.positions import (
                _override_stale_close_from_snapshot, _resolve_pending_open_exchanges,
                _pin_pending_open_rows,
            )
            from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
            await _override_stale_close_from_snapshot(df_positions)
            # Item 1 (2026-10-22) — same rationale as the holdings branch
            # above. `_fetch_positions_direct` already ran
            # `apply_day_change_backstop` INSIDE itself (before this
            # function's own override call), so there is no later
            # backstop call here to re-derive day_change_val from this
            # pin's (now-zeroed) value — safe to pin immediately before
            # rebuilding the summary.
            if not df_positions.empty and 'exchange' in df_positions.columns:
                await prewarm_pending_open_segments(
                    {str(e).upper() for e in df_positions['exchange'].dropna().unique()}
                )
                _pending_exch = _resolve_pending_open_exchanges(df_positions)
                _pin_pending_open_rows(df_positions, _pending_exch)
            sum_positions = _rebuild_positions_summary(df_positions)
        except Exception as _oe:
            logger.warning(f"[PERF] positions close-override failed (summary unchanged): {_oe}")
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=positions timeout=45s")
        df_positions, sum_positions = pd.DataFrame(), pd.DataFrame()

    try:
        df_margins = await asyncio.wait_for(
            _run(_fetch_margins_direct), timeout=45
        )
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=margins timeout=45s")
        df_margins = pd.DataFrame()

    # Fix #10 — margin (not notional) denominator for positions day_pct /
    # pnl_rate_pct. Must run here (margins fetched serially AFTER
    # positions, by design — see this function's docstring) rather than
    # inside `_fetch_positions_direct`/`_rebuild_positions_summary`
    # themselves, which run before df_margins exists.
    try:
        sum_positions = _apply_positions_margin_pct(sum_positions, df_margins)
    except Exception as _mpe:
        logger.warning(f"[PERF] positions margin-pct denominator failed: {_mpe}")

    return df_holdings, sum_holdings, df_positions, sum_positions, df_margins


def _bg_total_field(frame: "pd.DataFrame", col: str, default: float = 0.0) -> float:
    """Safe float accessor for a named column in a TOTAL-row frame."""
    if frame.empty or col not in frame.columns:
        return default
    val = frame[col].iloc[0]
    return float(val) if pd.notna(val) else default


def _perf_extract_total_pnl_fields(
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
) -> tuple[float, float, float, float]:
    """Pull (h_day, h_pnl, p_pnl, p_day) from the TOTAL row of the
    per-account summary frames. p_day falls back to p_pnl for pure-MIS
    books where the lifetime and today's deltas are the same number."""
    h_total = all_sum_h.loc[all_sum_h['account'] == 'TOTAL']
    p_total = all_sum_p.loc[all_sum_p['account'] == 'TOTAL']

    h_day = _bg_total_field(h_total, 'day_change_val')
    h_pnl = _bg_total_field(h_total, 'pnl')
    p_pnl = _bg_total_field(p_total, 'pnl')
    # p_day falls back to p_pnl for pure-MIS books
    p_day = _bg_total_field(p_total, 'day_change_val', default=p_pnl)
    return h_day, h_pnl, p_pnl, p_day


def _perf_append_intraday_equity(
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
    now,
    today,
) -> None:
    """Append one point to the intraday equity-curve buffer. Wipes on IST
    date rollover so the chart always reflects the current day only.
    Mutates the module-level `_intraday_equity` deque and
    `_intraday_equity_date` marker.

    Skips the append entirely (freezes at the last good point) when
    `all_sum_p` carries a `.attrs['partial_outage']` flag (2026-09
    partial-outage guard) — this deque feeds `auth._compute_firm_nav`'s
    `firm_day_pnl`/`firm_cum_pnl` preference path, so recording an
    understated TOTAL here would show a wrong Day P&L on NavCard via
    that indirect route, same class of bug the grammar/pnl_history
    guards close for the agent-engine side."""
    global _intraday_equity, _intraday_equity_date
    try:
        if _intraday_equity_date != today:
            _intraday_equity.clear()
            _intraday_equity_date = today

        if (getattr(all_sum_p, 'attrs', {}) or {}).get('partial_outage'):
            logger.warning(
                "[PARTIAL-OUTAGE] intraday-equity append skipped this tick — "
                f"accounts={all_sum_p.attrs.get('partial_outage')}"
            )
            return

        h_day, h_pnl, p_pnl, p_day = _perf_extract_total_pnl_fields(
            all_sum_h, all_sum_p,
        )
        day_pnl = h_day + p_day
        cum_pnl = h_pnl + p_pnl
        _intraday_equity.append((
            now.isoformat(), day_pnl, cum_pnl,
            h_pnl, h_day, p_pnl, p_day,
        ))
        logger.info(
            f"Equity-curve point: day=₹{day_pnl:.0f} "
            f"cum=₹{cum_pnl:.0f} (H=₹{h_pnl:.0f} ΔH=₹{h_day:.0f} "
            f"P=₹{p_pnl:.0f} ΔP=₹{p_day:.0f}, n={len(_intraday_equity)})"
        )
    except Exception as _eq_err:
        logger.warning(f"Background: equity-curve append skipped: {_eq_err}")


async def _perf_send_open_summaries(
    open_segments: list[dict],
    seg_state: dict,
    now,
    today,
    open_offset: int,
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
    ist_display: str,
    df_margins: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> None:
    """Permanently disabled (2026-10-28 operator instruction: "market open
    summary is not required as alert. market close is enough").

    Deliberately neutered at the top, unconditionally, rather than only
    removed from its call site in `_task_performance` — this way the open
    summary can never fire again even if a future caller is added, without
    anyone having to remember this decision. The full signature + the
    `_task_performance` call site are both left in place on purpose (zero
    behaviour-adjacent diff elsewhere in that loop); every parameter below
    is now unused. Do NOT remove this early return to "re-enable" the open
    summary without an explicit new operator instruction — the close
    summary (`_run_close_once`) is the one daily report that stays.
    """
    return


# ─────────────────────────────────────────────────────────────────────────
# Sprint 21 — orders.* scope family + pre-tracked quote.* market-data scope.
#
# Both helpers are deliberately standalone (not inlined into
# `_perf_run_agent_engine`, which is already the one function `_task_
# performance` calls for agent-engine wiring) — keeps each easy to
# unit-test in isolation and keeps `_perf_run_agent_engine` itself from
# growing past the CC gate. Each swallows its own exceptions and returns
# `[]` on any failure so a DB hiccup or a broker outage degrades the new
# scopes to "no rows this tick" rather than taking down the whole
# performance-refresh cycle (same resilience contract `position_rows` /
# `spot_prices` already have above).
# ─────────────────────────────────────────────────────────────────────────

async def _perf_fetch_orders_rows() -> list[dict]:
    """Query currently OPEN/active `AlgoOrder` rows for the `orders.*`
    scope family (`agent_evaluator.Context.orders_rows`).

    "Open" = `mode == 'live'` (sim/paper/replay/shadow orders never reach
    a real broker and are not part of the operator's real order book —
    see CLAUDE.md "Template attach mode gate") AND `status` not in
    `ALGO_ORDER_TERMINAL_STATUSES` (FILLED/CANCELLED/REJECTED/UNFILLED/
    CANCEL_FAILED) — this also keeps the default `"OPEN"` status AND the
    legitimate non-terminal `"HELD"` status (order_hold.py) as "open".
    No `created_at` bound — a long-resting stuck order is a MORE urgent
    signal for an alert agent, not a less relevant one.

    A cheap, indexed, single-table query — same cost profile as the
    positions/holdings/funds fetch above, NOT a live broker call.
    """
    from backend.api.models import AlgoOrder, ALGO_ORDER_TERMINAL_STATUSES
    from sqlalchemy import select as _sa_select

    try:
        async with async_session() as session:
            stmt = _sa_select(AlgoOrder).where(
                AlgoOrder.mode == 'live',
                AlgoOrder.status.notin_(ALGO_ORDER_TERMINAL_STATUSES),
            )
            result = await session.execute(stmt)
            rows = result.scalars().all()
    except Exception as e:
        logger.warning(f"Background: orders_rows fetch failed: {e}")
        return []

    out: list[dict] = []
    for r in rows:
        try:
            _limit = float(r.current_limit) if r.current_limit is not None else None
            _init  = float(r.initial_price) if r.initial_price is not None else None
            price  = _limit if _limit is not None else _init
            out.append({
                "account":      r.account,
                "tradingsymbol": r.symbol,
                "exchange":     r.exchange,
                "side":         r.transaction_type,
                "quantity":     int(r.quantity or 0),
                "price":        price,
                "status":       r.status,
                "order_id":     r.broker_order_id,
            })
        except Exception as e:
            logger.debug(f"Background: skipped malformed orders_row id={getattr(r, 'id', '?')}: {e}")
    return out


def _collect_quote_symbols_from_conditions(conditions: list) -> "set[tuple[str, str | None]]":
    """Pure walk — given a list of agent `conditions` trees, return the
    set of `(symbol, exchange_or_None)` pairs referenced via a `quote.*`
    leaf's `scope_filter.symbol` (+ optional `scope_filter.exchange`)
    qualifier.

    Mirrors `agent_evaluator.validate()`'s generic `$ref`/`all`/`any`/
    `not` walk (same recursion shape, cycle-guarded) so a `quote.*` leaf
    nested inside a condition fragment is discovered too. No DB/agent-
    loading I/O here — callers resolve agents separately (see
    `_perf_build_quote_rows` below) — so this is directly unit-testable
    against a synthetic condition dict.
    """
    out: set[tuple[str, str | None]] = set()

    def walk(node, visited: frozenset = frozenset()) -> None:
        if not isinstance(node, dict):
            return
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return
            if isinstance(body, dict):
                walk(body, visited | {ref})
            return
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            for child in (node.get(key) or []):
                walk(child, visited)
            return
        if 'not' in node:
            walk(node.get('not'), visited)
            return
        if 'log' in node:
            return
        scope_tok = node.get('scope')
        if isinstance(scope_tok, str) and scope_tok.startswith('quote.'):
            sf = node.get('scope_filter') or {}
            sym = sf.get('symbol') if isinstance(sf, dict) else None
            if sym and sym != '*':
                exch = sf.get('exchange')
                exch = str(exch).upper() if (exch and exch != '*') else None
                out.add((str(sym).upper(), exch))

    for cond in conditions or []:
        try:
            walk(cond)
        except Exception:
            continue
    return out


async def _perf_build_quote_rows() -> list[dict]:
    """Pre-track ad-hoc market data for every symbol referenced by at
    least one active agent's `quote.*` condition leaf
    (`agent_evaluator.Context.quote_rows`).

    Sprint 21 architecture decision (b) — pre-track into a dataframe the
    same way `watchlist.*` already works, rather than live-fetching per
    condition evaluation, so every scope's read cost stays uniform
    (cheap, in-memory) at the price of the same staleness profile every
    other scope already has. Reuses `routes/quote.py`'s existing
    `resolve_market_data_keys` (virtual MCX/CDS root resolution) +
    `_fetch_ltp` directly — no new quote-fetching code.

    Missing-vs-zero: `_fetch_ltp` returns `ltp=0.0` (not an exception) on
    a total broker failure — a row with `last_price=0.0` is dropped
    entirely rather than exposed as a confirmed zero price, so a
    `quote.tracked.ltp < X` leaf can never false-fire off a fetch outage.

    Exchange resolution (fix — every non-NSE `quote.tracked` symbol used
    to silently never fire, because this function blindly defaulted every
    symbol to NSE regardless of its real exchange): a leaf's own
    `scope_filter.exchange` (already extracted by
    `_collect_quote_symbols_from_conditions`) wins when present. Absent,
    `symbol_resolver.resolve_exchange_for_symbol` consults the live
    instruments cache instead of guessing NSE — see that function's
    docstring for the full resolution policy, including the deliberate
    "skip rather than guess wrong" outcome for a symbol genuinely
    cross-listed on 2+ non-NSE exchanges with no qualifier given.
    """
    from backend.api.algo.agent_engine import _cycle_load_agents
    from backend.api.algo.symbol_resolver import resolve_exchange_for_symbol, resolve_market_data_keys
    from backend.api.routes.quote import _fetch_ltp

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: quote_rows — active agent load failed: {e}")
        return []

    symbols = _collect_quote_symbols_from_conditions(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    )
    if not symbols:
        return []

    keys: list[str] = []
    key_to_pair: dict[str, tuple[str, str]] = {}
    for sym, exch in symbols:
        if exch:
            exch_u = exch.upper()
        else:
            try:
                exch_u = await resolve_exchange_for_symbol(sym)
            except Exception as e:
                logger.debug(f"Background: quote_rows exchange resolution failed for '{sym}': {e}")
                exch_u = None
            if not exch_u:
                logger.debug(
                    f"Background: quote_rows — skipping '{sym}' (no explicit exchange "
                    f"qualifier and symbol is ambiguous across non-NSE exchanges)"
                )
                continue
        k = f"{exch_u}:{sym}"
        if k in key_to_pair:
            # Dedupe — two different leaves referencing the SAME symbol
            # (one with an explicit exchange qualifier, one without, both
            # resolving to the same broker key) must not double-fetch or
            # produce two identical quote rows.
            continue
        keys.append(k)
        key_to_pair[k] = (sym, exch_u)

    try:
        key_map = await resolve_market_data_keys(keys)
    except Exception as e:
        logger.warning(f"Background: quote_rows symbol resolution failed: {e}")
        return []

    rows: list[dict] = []
    for k in keys:
        sym, exch = key_to_pair[k]
        broker_key = key_map.input_to_broker.get(k, k)
        b_exch, b_sym = broker_key.split(":", 1) if ":" in broker_key else (exch, sym)
        try:
            q = await _run(_fetch_ltp, b_exch, b_sym, exch, sym)
        except Exception as e:
            logger.debug(f"Background: quote_rows fetch failed for {k}: {e}")
            continue
        if not q.ltp or q.ltp <= 0:
            # Missing-vs-zero — a failed/empty fetch never masquerades as
            # a confirmed LTP of 0 (see docstring above).
            continue
        rows.append({
            "tradingsymbol": sym,
            "exchange":      exch,
            "last_price":    q.ltp,
            "bid":           q.bid,
            "ask":           q.ask,
            "volume":        q.volume,
        })
    return rows


def _conditions_reference_watchlist_scope(conditions: list) -> bool:
    """Pure walk — True when at least one leaf across `conditions` (one
    entry per active agent's `agent.conditions` tree) uses a
    `watchlist.*` scope token. Same recursion shape as
    `_collect_quote_symbols_from_conditions` (short-circuits on first
    hit) — a boolean gate rather than a symbol collector, since
    `watchlist.*` scopes carry no per-leaf qualifier to extract.
    """
    def walk(node, visited: frozenset = frozenset()) -> bool:
        if not isinstance(node, dict):
            return False
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return False
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return False
            return walk(body, visited | {ref}) if isinstance(body, dict) else False
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            return any(walk(child, visited) for child in (node.get(key) or []))
        if 'not' in node:
            return walk(node.get('not'), visited)
        if 'log' in node:
            return False
        scope_tok = node.get('scope')
        return isinstance(scope_tok, str) and scope_tok.startswith('watchlist.')

    for cond in conditions or []:
        try:
            if walk(cond):
                return True
        except Exception:
            continue
    return False


async def _fetch_watchlist_rows_raw() -> list[dict]:
    """Ungated raw fetch for the `watchlist.*` row shape — extracted from
    `_perf_fetch_watchlist_rows` (Sprint G) so a SECOND gate
    (`_perf_build_symbols_rows`'s `symbols.*` kinds — 'watchlist'/'pinned')
    can reuse the exact same fetch without also requiring a bare
    `watchlist.*` scope to be referenced somewhere. Carries no gate of its
    own — callers decide when it's worth paying for.

    User scope: `Agent` rows carry no owner/user_id column (this is a
    single-operator trading app, not multi-tenant per-user alerting —
    see `User.role`'s own comment: designated/admin/trader/risk/
    partner tiers), so this reuses every watchlist owned by a
    designated/admin-role user, UNIONED with the global (`is_global`)
    Pinned list — the same visibility rule `routes/watchlist.py`'s own
    list endpoint grants a designated/admin caller. Deduped on
    (list name, exchange, tradingsymbol) across owners in case more
    than one designated/admin user exists, so two operators owning a
    same-named 'Default' list can never double-fire an agent off the
    same symbol.

    Reuses `sim/driver.py`'s `_sd_build_watchlist_row` row-builder
    directly so `Context.watchlist_rows`' row SHAPE is byte-identical
    between the sim and live paths — any future `watchlist.*` scope/
    metric resolver change only has to special-case the row shape
    once.
    """
    from backend.api.algo.sim.driver import _sd_build_watchlist_row
    from backend.api.models import User, Watchlist, WatchlistItem
    from backend.api.routes.watchlist import _fetch_quotes
    from sqlalchemy import select as _sa_select, or_ as _sa_or

    try:
        async with async_session() as session:
            wl_result = await session.execute(
                _sa_select(Watchlist.id, Watchlist.name).where(
                    _sa_or(
                        Watchlist.is_global == True,  # noqa: E712
                        Watchlist.user_id.in_(
                            _sa_select(User.id).where(User.role.in_(("designated", "admin")))
                        ),
                    )
                )
            )
            wls = list(wl_result.all())
            if not wls:
                return []
            wl_map = {wid: wname for (wid, wname) in wls}
            items_result = await session.execute(
                _sa_select(WatchlistItem)
                .where(WatchlistItem.watchlist_id.in_(list(wl_map.keys())))
                .order_by(WatchlistItem.watchlist_id, WatchlistItem.sort_order)
            )
            items = list(items_result.scalars().all())
    except Exception as e:
        logger.warning(f"Background: watchlist_rows DB fetch failed: {e}")
        return []

    if not items:
        return []

    try:
        quotes = await _fetch_quotes(items)
    except Exception as e:
        logger.warning(f"Background: watchlist_rows quote fetch failed: {e}")
        return []

    qmap = {q.item_id: q for q in quotes}
    rows = [_sd_build_watchlist_row(it, qmap.get(it.id), wl_map) for it in items]

    # Missing-vs-zero (same contract as _perf_build_quote_rows): a row
    # whose quote fetch failed/was empty carries last_price=0.0 from
    # `_sd_build_watchlist_row`'s own `_sd_qf` default — drop it rather
    # than expose it as a confirmed zero LTP, so `watchlist.*.ltp < X`
    # can never false-fire off a fetch outage.
    seen: set[tuple] = set()
    out: list[dict] = []
    for r in rows:
        if not r.get("last_price") or r["last_price"] <= 0:
            continue
        dedupe_key = (r.get("account"), r.get("exchange"), r.get("tradingsymbol"))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append(r)
    return out


async def _perf_fetch_watchlist_rows() -> list[dict]:
    """Live-path population for the `watchlist.*` scope family
    (`agent_evaluator.Context.watchlist_rows`) — this is the live
    mirror of `SimDriver._watchlist_rows` (see
    `backend/api/algo/sim/driver.py:_fetch_user_watchlist_rows` /
    `_sd_build_watchlist_row`), which was the ONLY path populating this
    field before this fix; the live `_perf_run_agent_engine` path left
    it permanently empty, so `watchlist.*` agents never fired in
    production (see `Context.watchlist_rows`'s own field comment,
    predates this fix).

    Gated like `_perf_build_quote_rows` — only queries the DB + fetches
    quotes when at least one active agent's condition actually
    references a `watchlist.*` scope (`_conditions_reference_watchlist_
    scope`), so an install with no watchlist-scoped agents pays zero
    extra cost per cycle. The raw fetch itself now lives in
    `_fetch_watchlist_rows_raw` (Sprint G — shared with the `symbols.*`
    'watchlist'/'pinned' kinds, which need the SAME data under a
    DIFFERENT gate).
    """
    from backend.api.algo.agent_engine import _cycle_load_agents

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: watchlist_rows — active agent load failed: {e}")
        return []

    if not _conditions_reference_watchlist_scope(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    ):
        return []

    return await _fetch_watchlist_rows_raw()


# ═══════════════════════════════════════════════════════════════════════════
#  Symbols scope family (Sprint G) — watchlist/pinned/gainers/losers union
# ═══════════════════════════════════════════════════════════════════════════
#
# `agent_evaluator.Context.symbols_rows` — populated once per
# `_task_performance` cycle, gated like every other opt-in scope family
# above (quote.*/orders.*/watchlist.*): zero extra cost when no active
# agent's condition actually references `symbols.*`.
#
# The GLOBAL "Pinned" watchlist (`Watchlist.is_global == True`, always
# named "Pinned" — see `routes/watchlist.py:_sgp_find_or_create_global` /
# `DEMO_WATCHLIST_NAME`) is the real backing store for `kind='pinned'`;
# every OTHER watchlist `_fetch_watchlist_rows_raw` returns is `kind=
# 'watchlist'`. Both kinds reuse that one raw fetch — no second DB query.
#
# `kind='gainers'`/`'losers'` reuse `routes/watchlist._get_movers_rows`
# (the SAME computation `GET /watchlist/movers` serves — Sprint G
# extracted it to a plain function precisely so this background path
# could call it) — never a second winners/losers implementation. Split
# by the sign of `change_pct`, the identical classification
# `_combine_movers` already uses internally (positive -> winners/
# gainers, negative -> losers) — not reinvented here.

_SYMBOLS_PINNED_WATCHLIST_NAME = "Pinned"


def _collect_symbols_kinds_from_conditions(conditions: list) -> "set[str]":
    """Pure walk — given a list of agent `conditions` trees, return the
    set of `kind` qualifier values ('watchlist'/'pinned'/'gainers'/
    'losers') referenced by at least one `symbols.*` leaf's
    `scope_filter.kind`. Same recursion shape as
    `_collect_quote_symbols_from_conditions` (short-circuit-free, cycle-
    guarded via the `$ref` visited set) — no DB/agent-loading I/O here.
    """
    out: set[str] = set()

    def walk(node, visited: frozenset = frozenset()) -> None:
        if not isinstance(node, dict):
            return
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return
            if isinstance(body, dict):
                walk(body, visited | {ref})
            return
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            for child in (node.get(key) or []):
                walk(child, visited)
            return
        if 'not' in node:
            walk(node.get('not'), visited)
            return
        if 'log' in node:
            return
        scope_tok = node.get('scope')
        if isinstance(scope_tok, str) and scope_tok.startswith('symbols.'):
            sf = node.get('scope_filter') or {}
            kind = sf.get('kind') if isinstance(sf, dict) else None
            if kind and kind != '*':
                out.add(str(kind).lower())

    for cond in conditions or []:
        try:
            walk(cond)
        except Exception:
            continue
    return out


def _symbols_rows_from_watchlist_raw(raw_rows: list[dict]) -> list[dict]:
    """Shape `_fetch_watchlist_rows_raw`'s rows into the `symbols_rows`
    convention: `tradingsymbol`/`exchange`/`last_price`/`day_change`/
    `day_change_percentage` (normalised to a true PERCENT, matching
    `routes/watchlist.py`'s movers `change_pct` — the raw watchlist row's
    own `day_change_percentage` is a FRACTION, see `grammar.py`'s
    `_WATCHLIST_COLUMNS` collision-guard note) plus `kind` — 'pinned' for
    the global Pinned list, 'watchlist' for every other list."""
    out: list[dict] = []
    for r in raw_rows:
        kind = 'pinned' if str(r.get('account', '')) == _SYMBOLS_PINNED_WATCHLIST_NAME else 'watchlist'
        frac = r.get('day_change_percentage')
        out.append({
            "tradingsymbol": r.get("tradingsymbol"),
            "exchange":      r.get("exchange"),
            "last_price":    r.get("last_price"),
            "day_change":    r.get("day_change"),
            "day_change_percentage": (frac * 100.0) if frac is not None else None,
            "kind":          kind,
        })
    return out


async def _symbols_rows_from_movers(kinds: "set[str]") -> list[dict]:
    """Fetch the real winners/losers computation
    (`routes/watchlist._get_movers_rows`) and split into 'gainers'/
    'losers' `symbols_rows`, returning only the kind(s) actually
    requested. `change_pct` from `MoverRow` is already a true percent —
    no normalisation needed (unlike the watchlist-sourced kinds above)."""
    from backend.api.routes.watchlist import _get_movers_rows

    try:
        resp = await _get_movers_rows(is_demo=False)
    except Exception as e:
        logger.warning(f"Background: symbols_rows movers fetch failed: {e}")
        return []

    out: list[dict] = []
    for m in resp.movers:
        kind = 'gainers' if m.change_pct > 0 else ('losers' if m.change_pct < 0 else None)
        if kind is None or kind not in kinds:
            continue
        out.append({
            "tradingsymbol": m.tradingsymbol,
            "exchange":      m.exchange,
            "last_price":    m.last_price,
            "day_change":    (m.last_price - m.previous_close) if m.previous_close else None,
            "day_change_percentage": m.change_pct,
            "kind":          kind,
        })
    return out


async def _perf_build_symbols_rows() -> list[dict]:
    """Live-path population for the unified `symbols.*` scope family
    (`agent_evaluator.Context.symbols_rows`). Gated on whether at least
    one active agent's condition references `symbols.*` at all
    (cheap pre-check); when it does, builds ONLY the kind(s) actually
    referenced (`_collect_symbols_kinds_from_conditions`) — an install
    with agents referencing only `kind:gainers` never pays for the
    watchlist DB fetch, and vice versa.
    """
    from backend.api.algo.agent_engine import _cycle_load_agents

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: symbols_rows — active agent load failed: {e}")
        return []

    kinds = _collect_symbols_kinds_from_conditions(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    )
    if not kinds:
        return []

    out: list[dict] = []
    if kinds & {'watchlist', 'pinned'}:
        try:
            raw = await _fetch_watchlist_rows_raw()
        except Exception as e:
            logger.warning(f"Background: symbols_rows watchlist fetch failed: {e}")
            raw = []
        out.extend(r for r in _symbols_rows_from_watchlist_raw(raw) if r['kind'] in kinds)
    if kinds & {'gainers', 'losers'}:
        out.extend(await _symbols_rows_from_movers(kinds))
    return out


def _broadcast_mcx_ce_pe_group_columns(position_rows: list) -> None:
    """DSL dataframe-access gaps, item 1 — group-derived columns.

    `is_unhedged`/`net_qty` are computed ONCE per MCX (root, expiry)
    CE/PE group — reusing `compute_mcx_ce_pe_net_groups` verbatim (the
    SAME helper `positions.expiring_today.mcx_unhedged`'s own scope
    resolver uses, lifted not duplicated — see that module's docstring
    for the parity guarantee this gives `positions.expiring_today
    (exchange == "MCX" & is_unhedged == 1)`) — and broadcast onto every
    row in the group, the same shape as pandas'
    `.groupby(key)[col].transform(...)`. Every row defaults to `None`
    (never a coerced 0/False) first; only rows that land in a real MCX
    CE/PE group get a real value. Computed over EVERY MCX row
    regardless of expiry — the group key already includes expiry, so
    this changes no group's membership or net_qty versus restricting
    to "expiring today" first, it just ALSO computes (harmless,
    informational) values for groups expiring on other days.

    Mutates `position_rows` in place. Never raises — a failure degrades
    every row to `is_unhedged=None`/`net_qty=None` (already the
    default), logged at debug, so a bug here can never abort the
    caller's own agent-engine cycle."""
    for _r in position_rows:
        _r["is_unhedged"] = None
        _r["net_qty"] = None
    try:
        mcx_rows = [
            _r for _r in position_rows
            if (_r.get("exchange") or "").upper() == "MCX"
        ]
        if not mcx_rows:
            return
        from backend.api.algo.grammar_tokens.scope_positions_expiring_today_mcx_unhedged import (
            compute_mcx_ce_pe_net_groups,
        )
        for g in compute_mcx_ce_pe_net_groups(mcx_rows).values():
            net = g["net_qty"]
            is_unhedged = None if net is None else (1.0 if net != 0 else 0.0)
            for gr in g["rows"]:
                gr["is_unhedged"] = is_unhedged
                gr["net_qty"] = net
    except Exception as ge:
        logger.debug(f"Background: position_rows is_unhedged/net_qty derivation failed: {ge}")


async def _perf_run_agent_engine(
    sim_active: bool,
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
    df_margins: pd.DataFrame,
    sum_holdings: pd.DataFrame,
    sum_positions: pd.DataFrame,
    ist_display: str,
    now,
    seg_state: dict,
    alert_state: dict,
    segments: list[dict],
) -> None:
    """Run the v2 agent engine cycle with the just-refreshed portfolio
    context. Skipped while the simulator is active (sim owns run_cycle);
    also skipped on non-prod branches (main-only per CLAUDE.md). Alert
    state dict is threaded through so the grammar evaluator can read
    rate history and write suppression entries."""
    from backend.shared.helpers.utils import is_prod_branch
    if sim_active:
        logger.info("Background: simulator active — skipping real run_cycle (performance cache still fresh)")
        return
    if not is_prod_branch():
        # Mode 1 (dev) — the live agent engine only runs on main.
        # Dev's agent testing happens through the simulator, which
        # owns its own run_cycle invocation. Keeping the live
        # engine off dev avoids cross-process Kite contention with
        # prod AND makes "paper trade without fill simulation"
        # impossible by construction.
        return
    try:
        from backend.api.algo.agent_engine import run_cycle
        from backend.api.routes.algo import _broadcast_event
        # Phase 25 — expiry-aware agents need per-symbol position
        # rows + underlying spots. One broker.ltp covers every
        # distinct underlying; helpers fall back to {} on
        # broker failure so the expiry leaves skip silently
        # rather than 500. Both populate from the same
        # df_positions fetch above, so no extra Kite hit on
        # the position side.
        position_rows = (
            df_positions.to_dict("records")
            if (df_positions is not None and not df_positions.empty)
            else []
        )
        # Sprint G, Task 2 — real `underlying` field on every position row,
        # derived via the SAME symbol-decomposition logic the MCX collar
        # detector already uses (`grammar._parsed_or_none` ->
        # `parsed['root']`), generalized into `grammar.underlying_of_symbol`
        # so this is the one place that logic runs, not a second
        # implementation. None for cash-equity/unparseable symbols — wires
        # the new `underlying:` qualifier (grammar.py's `_POSITION_ROW_
        # COLUMNS`) onto every positions.* scope sharing this row shape.
        if position_rows:
            try:
                from backend.api.algo.grammar import underlying_of_symbol
                for _r in position_rows:
                    _r["underlying"] = underlying_of_symbol(_r.get("tradingsymbol"))
            except Exception as ue:
                logger.debug(f"Background: position_rows underlying derivation failed: {ue}")
            # DSL dataframe-access gaps, item 1 — group-derived columns.
            # Extracted to a module-level helper (not inlined here) to
            # keep this function under the radon complexity gate.
            _broadcast_mcx_ce_pe_group_columns(position_rows)
            # Sprint 3 (auto-close-short-option plan) — stamp price_source
            # onto position_rows BEFORE they reach run_cycle, closing the
            # gap where metric_gain_from_entry_pct / metric_short_option_
            # gain_from_entry_pct's own degraded-price_source guard could
            # never fire in production (ctx.position_rows previously had
            # no price_source column at all — see tag_position_rows_
            # price_source's own docstring for exact scope/limitations).
            try:
                from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
                from backend.api.routes.positions import (
                    _resolve_pending_open_exchanges, tag_position_rows_price_source,
                )
                if 'exchange' in df_positions.columns:
                    await prewarm_pending_open_segments(
                        {str(e).upper() for e in df_positions['exchange'].dropna().unique()}
                    )
                _pending_exch_tag = _resolve_pending_open_exchanges(df_positions)
                tag_position_rows_price_source(position_rows, df_positions, _pending_exch_tag)
            except Exception as pte:
                logger.debug(f"Background: position_rows price_source tagging failed: {pte}")
        spot_prices = await _run(_resolve_spot_prices, df_positions)
        if not spot_prices:
            logger.warning(
                "agent_engine: spot_prices empty — expiry ITM agents will be skipped this tick"
            )
        # Sprint 21 — orders.* scope family + pre-tracked quote.* market
        # data. Each helper already swallows its own exceptions and
        # returns [] on failure; the extra try/except HERE is defense in
        # depth so an unforeseen bug in either one degrades to "no rows
        # this tick" rather than ever preventing run_cycle (and every
        # OTHER agent's unrelated condition) from running below.
        try:
            orders_rows = await _perf_fetch_orders_rows()
        except Exception as oe:
            logger.warning(f"Background: orders_rows unavailable this tick: {oe}")
            orders_rows = []
        try:
            quote_rows = await _perf_build_quote_rows()
        except Exception as qe:
            logger.warning(f"Background: quote_rows unavailable this tick: {qe}")
            quote_rows = []
        try:
            watchlist_rows = await _perf_fetch_watchlist_rows()
        except Exception as we:
            logger.warning(f"Background: watchlist_rows unavailable this tick: {we}")
            watchlist_rows = []
        try:
            symbols_rows = await _perf_build_symbols_rows()
        except Exception as se:
            logger.warning(f"Background: symbols_rows unavailable this tick: {se}")
            symbols_rows = []
        agent_context = {
            "sum_holdings": sum_holdings,
            "sum_positions": sum_positions,
            "df_margins": df_margins,
            "df_holdings": df_holdings,
            "df_positions": df_positions,
            "position_rows": position_rows,
            "spot_prices":   spot_prices,
            "orders_rows":   orders_rows,
            "quote_rows":    quote_rows,
            "watchlist_rows": watchlist_rows,
            "symbols_rows":  symbols_rows,
            "ist_display": ist_display,
            "now": now,
            "seg_state": seg_state,
            # alert_state is the long-lived dict owned here (pnl_history,
            # session_start, last_alert buckets, funds_*). Passed so the
            # v2 grammar evaluator in run_cycle can read rate history
            # and write its own suppression entries without needing a
            # parallel state store.
            "alert_state": alert_state,
            "segments":    segments,
        }
        await run_cycle(agent_context, broadcast_fn=_broadcast_event)
    except Exception as ae:
        logger.error(f"Background: agent engine failed: {ae}")


def _perf_collect_book_pairs(
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> tuple[list[tuple[str, str]], set[tuple[str, str]]]:
    """Walk both holdings + positions DataFrames and return unique
    (tradingsymbol, exchange) pairs found on either book, plus the seen
    set. Used to seed the KiteTicker subscription universe."""
    book_pairs: list[tuple[str, str]] = []
    book_seen: set[tuple[str, str]] = set()
    for _df, _default_exch in (
        (df_holdings, "NSE"),
        (df_positions, "NFO"),
    ):
        if _df is not None and not _df.empty:
            for _row in _df.itertuples(index=False):
                _sym  = str(getattr(_row, "tradingsymbol", None) or "").strip().upper()
                _exch = str(getattr(_row, "exchange", None) or _default_exch).strip().upper()
                if _sym:
                    _k = (_sym, _exch)
                    if _k not in book_seen:
                        book_seen.add(_k)
                        book_pairs.append(_k)
    return book_pairs, book_seen


async def _bg_resolve_tokens_chunked(
    need_resolve: list[tuple[str, str]],
    rts_fn,
) -> list[tuple[int, str]]:
    """Resolve ticker tokens for *need_resolve* (sym, exch) pairs in chunks
    of 50, returning a flat list of (token, sym) ready for subscribe_with_sym."""
    CHUNK = 50
    all_batch: list[tuple[int, str]] = []
    for i in range(0, len(need_resolve), CHUNK):
        chunk = need_resolve[i: i + CHUNK]
        try:
            toks = await asyncio.gather(
                *(rts_fn(s, e) for s, e in chunk),
                return_exceptions=True,
            )
            all_batch.extend(
                (tok, sym)
                for (sym, _exch), tok in zip(chunk, toks)
                if tok is not None and not isinstance(tok, BaseException)
            )
        except Exception:
            pass
    return all_batch


import re as _re_module


def _subscribe_mcx_real_anchor_contracts(
    mcx_opt_syms: list,
    book_pairs: list,
    book_seen: set,
) -> None:
    """Per-option REAL settlement-anchor subscription (2026-12-01) —
    extracted from `_add_mcx_spot_anchors` to keep that function's
    cyclomatic complexity under the CC gate (D/E/F blocks `/dprod`).

    A held option's real underlying-spot pricing partner, resolved by
    `option_underlying_quote_key()` (the SAME function
    positions.py:_enrich_position_greeks uses to stamp
    `underlying_ltp`/`underlying_anchor_contract`), can differ from the
    plain front-month future `_add_mcx_spot_anchors`'s own Pass 1
    subscribes, for bimonthly-cycle roots (GOLD/GOLDM/SILVER/SILVERM) —
    a December option's real partner is the February future, not
    December. Added as a PLAIN subscription pair, never into the
    caller's `aliases` dict: the virtual-root display symbol (e.g.
    "GOLD") must keep resolving to exactly one deterministic
    front-month token regardless of which contract a specific option's
    own Greeks are priced against (see the "MCX virtual-root alias"
    invariant, CLAUDE.md). This is the durable fix — it re-runs every
    cycle with no page open, so it survives the nightly ticker restart
    and a conn_service restart; `positions.py`'s own request-path
    subscribe only closes the gap before this next runs.

    Mutates `book_pairs`/`book_seen` in place, matching the caller's
    own convention. A single symbol's resolve failure is skipped, never
    aborting the batch.
    """
    from backend.api.algo.derivatives import option_underlying_quote_key as _oukq
    for _opt_sym in mcx_opt_syms:
        try:
            _u_key = _oukq(_opt_sym)
        except Exception:
            continue
        if not _u_key or not _u_key.startswith('MCX:'):
            continue
        _anchor_sym = _u_key.split(':', 1)[1]
        _anchor_key = (_anchor_sym, 'MCX')
        if _anchor_key not in book_seen:
            book_seen.add(_anchor_key)
            book_pairs.append(_anchor_key)


async def _add_mcx_spot_anchors(
    book_pairs: list,
    book_seen: set,
) -> dict[str, str]:
    """Subscribe MCX spot anchors for MCX options AND futures.
    Returns {futures_sym.upper(): root} for virtual root alias registration."""
    aliases: dict[str, str] = {}
    try:
        from backend.api.algo.symbol_resolver import list_active_futures as _laf
        mcx_opt_syms = [
            sym for sym, exch in book_pairs
            if exch == 'MCX' and sym and _re_module.search(r'(CE|PE)$', sym)
        ]
        mcx_roots = {
            _re_module.match(r'^([A-Z]+)', sym).group(1)
            for sym in mcx_opt_syms
            if _re_module.match(r'^([A-Z]+)', sym)
        }
        for root in mcx_roots:
            futs = await _laf(root, 'MCX', limit=1)
            if futs:
                key = (futs[0], 'MCX')
                if key not in book_seen:
                    book_seen.add(key)
                    book_pairs.append(key)
                aliases[futs[0].upper()] = root  # "CRUDEOIL26OCTFUT" → "CRUDEOIL"
        # Per-option REAL settlement-anchor subscription (2026-12-01) —
        # extracted to `_subscribe_mcx_real_anchor_contracts()` (above,
        # 2026-12-02 CC-gate fix) to keep this function's own cyclomatic
        # complexity under the D/E/F threshold. See that function's
        # docstring for the full rationale.
        _subscribe_mcx_real_anchor_contracts(mcx_opt_syms, book_pairs, book_seen)
        # Pass 2: alias MCX futures roots not already covered by Pass 1
        # (pure-futures positions with no CE/PE, so they never appeared
        # in mcx_roots above).
        #
        # 2026-09-28 audit fix — this used to alias whatever
        # specific-expiry symbol was already held, not necessarily the
        # front-month contract. _virtual_root_aliases (kite_ticker.py)
        # is keyed by TOKEN, not root, so a calendar spread (both legs
        # of the SAME root held at once, e.g. CRUDEOIL26OCTFUT AND
        # CRUDEOIL26NOVFUT) registered TWO tokens under the one virtual
        # root symbol "CRUDEOIL" — whichever leg ticked most recently
        # silently won the shared slot any SSE/getSnapshot("CRUDEOIL")
        # consumer reads, flipping unpredictably between the two legs'
        # genuinely different prices. Fixed by resolving the SAME
        # canonical front-month contract Pass 1 uses
        # (list_active_futures(root, limit=1)) for these roots too,
        # instead of aliasing whichever expiry happens to be held —
        # exactly one token per root, deterministically, matching Pass
        # 1's semantics.
        _re_fut_inner = _re_module.compile(r'^([A-Z]+)\d+[A-Z]+FUT$')
        _pass2_roots: set = set()
        for _sym, _exch in list(book_pairs):
            if _exch == 'MCX':
                _m = _re_fut_inner.match(str(_sym).upper())
                if _m:
                    _root = _m.group(1)
                    if _root not in mcx_roots:
                        _pass2_roots.add(_root)
        for _root in _pass2_roots:
            _futs2 = await _laf(_root, 'MCX', limit=1)
            if _futs2:
                _key2 = (_futs2[0], 'MCX')
                if _key2 not in book_seen:
                    book_seen.add(_key2)
                    book_pairs.append(_key2)
                aliases[_futs2[0].upper()] = _root
    except Exception as _e:
        logger.debug(f"Background: MCX spot-anchor subscribe skipped: {_e}")
    return aliases


def _add_nfo_spot_anchors(book_pairs: list) -> dict[str, str]:
    """Subscribe NSE equity/index underlyings as spot anchors for NFO/BFO options.
    Returns {tradingsymbol.upper(): root} for pairs where tradingsymbol != root
    (e.g. {"NIFTY 50": "NIFTY"}) so the caller can register virtual root aliases."""
    from backend.api.algo.derivatives import underlying_ltp_key as _ult_key
    aliases: dict[str, str] = {}
    try:
        already = {s.upper() for s, _ in book_pairs}
        nfo_roots = {
            m.group(1)
            for sym, exch in book_pairs
            if exch in ('NFO', 'BFO') and sym and _re_module.search(r'(CE|PE)$', sym)
            for m in [_re_module.match(r'^([A-Z]+)', sym)]
            if m
        }
        for root in nfo_roots:
            ltp_key = _ult_key(root)
            if ':' not in ltp_key:
                continue
            exch_part, sym_part = ltp_key.split(':', 1)
            if sym_part.upper() not in already:
                book_pairs.append((sym_part, exch_part))
            if sym_part.upper() != root.upper():
                aliases[sym_part.upper()] = root  # "NIFTY 50" → "NIFTY"
    except Exception as _e:
        logger.debug(f"Background: NFO/BFO spot-anchor subscribe skipped: {_e}")
    return aliases


async def _perf_subscribe_book_symbols(
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> None:
    """Phase 2 — union live positions + holdings + a daily_book DB
    snapshot backstop, resolve tokens for anything not yet subscribed,
    and hand the batch to the KiteTicker. Circuit-breaker-safe: the
    snapshot union keeps subscriptions warm for accounts whose broker
    is currently down."""
    try:
        from backend.brokers.kite_ticker import get_ticker as _get_ticker
        from backend.api.routes.quote import _resolve_token_for_sym as _rts
        _ticker = _get_ticker()
        _book_pairs, _book_seen = _perf_collect_book_pairs(df_holdings, df_positions)
        # Backstop: union daily_book snapshot for breaker-open accounts.
        try:
            _snap = await _snapshot_book_symbols(days=7)
            for _k in _snap:
                if _k not in _book_seen:
                    _book_seen.add(_k)
                    _book_pairs.append(_k)
        except Exception as _se:
            logger.debug(f"Background: snapshot book symbols skipped in perf: {_se}")
        # Subscribe underlying spot anchors (MCX futures + NFO/BFO equity/index)
        # so liveSpot in payoff runs from tick cadence, not the 30s batchQuote fallback.
        _mcx_aliases = await _add_mcx_spot_anchors(_book_pairs, _book_seen)
        _nfo_aliases = _add_nfo_spot_anchors(_book_pairs)
        # Resolve tokens for symbols not yet in the ticker.
        # O(1) check via has_sym() — avoids rebuilding the full set each cycle.
        _need_resolve = [
            (sym, exch) for sym, exch in _book_pairs
            if not _ticker.has_sym(sym)
        ]
        if _need_resolve:
            _all_batch = await _bg_resolve_tokens_chunked(_need_resolve, _rts)
            if _all_batch:
                _ticker.subscribe_with_sym(_all_batch)
        # Register virtual root aliases so SSE emits root sym alongside futures/index sym.
        # This lets frontend surfaces read getSnapshot("CRUDEOIL") at tick cadence.
        _all_aliases = {**_mcx_aliases, **_nfo_aliases}
        for _sym_upper, _root in _all_aliases.items():
            _tok = _ticker.get_token_for_sym(_sym_upper)
            if _tok is not None:
                _ticker.set_virtual_root_alias(_tok, _root)
    except Exception as _tke:
        logger.debug(f"Background: ticker book-subscribe skipped: {_tke}")


async def _bg_warm_holiday_cache(
    holiday_cache: dict,
    segments: list[dict],
    fetch_holidays,
) -> None:
    """Fill *holiday_cache* for any exchange not yet loaded this year."""
    for seg in segments:
        exch = seg['holiday_exchange']
        if exch not in holiday_cache:
            try:
                holiday_cache[exch] = await _run(fetch_holidays, exch)
            except Exception as e:
                logger.debug(f"Background: holiday load skipped for {exch}: {e}")
                holiday_cache[exch] = set()


def _bg_is_sim_active() -> bool:
    """Return True when a SimDriver is currently active (non-raising)."""
    try:
        from backend.api.algo.sim.driver import get_driver
        return bool(get_driver().active)
    except Exception:
        return False


async def _compute_lkg_stale_pairs(rows: "list") -> set:
    """Return the set of unique `(symbol, exchange)` pairs, among *rows*'
    `kind == 'positions'` entries, whose contract has already passed its
    own expiry freeze window (`expiry_freeze.is_live_row_past_freeze_window`).

    Extracted out of `_preload_db_lkg_cache` (pure extract-function
    refactor, 2026-09-29) — identical runtime behaviour, split into its
    own function purely to distribute cyclomatic complexity below the
    project's D-grade CC gate (the combined function had grown to grade E,
    CC=31, after the 2026-09-29 GOLDM expiry-freeze hardening was added).

    Checks run once per UNIQUE `(symbol, exchange)` pair (not once per raw
    row) via `asyncio.gather`. Non-F&O symbols (holdings — never passed in
    here — and any row that doesn't parse as an F&O contract) return False
    immediately with zero DB calls via the predicate's own fast path.
    Fails OPEN on any lookup error (e.g. a holiday-calendar DB hiccup):
    returns an empty set rather than losing the entire LKG preload, since
    this is a defensive hardening layer, not the confirmed-firing bug path
    (`positions.py:_fetch()` / `_filter_expired_live_rows` is).
    """
    from backend.api.algo.expiry_freeze import is_live_row_past_freeze_window as _is_past_freeze

    _now_ist = timestamp_indian()
    _pos_pairs = list({
        (str(row.symbol or ""), str(row.exchange or ""))
        for row in rows if str(row.kind or "") == "positions"
    })
    _stale_pairs: set = set()
    if not _pos_pairs:
        return _stale_pairs
    try:
        _results = await asyncio.gather(*(
            _is_past_freeze(sym, exch, _now_ist) for sym, exch in _pos_pairs
        ))
        _stale_pairs = {pair for pair, stale in zip(_pos_pairs, _results) if stale}
    except Exception as exc:
        logger.warning(f"[DB-LKG] expiry-freeze check failed, skipping filter: {exc}")
        return set()
    if _stale_pairs:
        logger.info(
            f"[DB-LKG] preload: excluding {len(_stale_pairs)} expired-past-"
            f"freeze-window (symbol, exchange) pair(s): {sorted(_stale_pairs)}"
        )
    return _stale_pairs


def _lkg_group_row(row: "object", grouped: dict, stale_pairs: set) -> None:
    """Classify and append one `daily_book` row into `grouped` (mutated
    in place), keyed `(account, cache_kind)` — the per-row body of
    `_preload_db_lkg_cache`'s grouping loop, extracted (pure
    extract-function refactor, 2026-11-20 F4 fix) to keep that function's
    own cyclomatic complexity below the project's D-grade CC gate — same
    rationale as `_compute_lkg_stale_pairs`/`_funds_row_to_margins_dict`
    above.

    A 'positions' row already past its own expiry-freeze window (per
    `stale_pairs`, see `_compute_lkg_stale_pairs`) and a row with no
    account/kind are both skipped. A 'funds' row is shaped by
    `_funds_row_to_margins_dict` and stored under the "margins" cache
    key (see that helper's docstring for why). Every other kind
    ('holdings'/'positions') keeps the original tradingsymbol/exchange
    shape, stored under its own literal `kind` string.
    """
    account = str(row.account or "")
    kind = str(row.kind or "")
    if not account or not kind:
        return
    if kind == "positions" and (str(row.symbol or ""), str(row.exchange or "")) in stale_pairs:
        return
    if kind == "funds":
        grouped[(account, "margins")].append(_funds_row_to_margins_dict(row, account))
        return
    _avg = float(row.avg_cost or 0.0)
    _ltp = float(row.ltp or 0.0)
    _qty = int(row.qty or 0)
    grouped[(account, kind)].append({
        "account":          account,
        "tradingsymbol":    str(row.symbol or ""),
        "exchange":         str(row.exchange or ""),
        "quantity":         _qty,
        "opening_quantity": _qty,
        "average_price":    _avg,
        "last_price":       _ltp,
        "prev_close":       _ltp,
        "day_change_val":   float(row.day_pnl or 0.0),
        "pnl":              float(row.total_pnl or 0.0),
        # Pre-compute derived value columns so downstream consumers
        # (_enrich_holdings / backfill_market_data) never see NaN/zero
        # on the DB-LKG path when the live broker is unavailable.
        "inv_val":          _avg * _qty,
        "cur_val":          _ltp * _qty,
    })


def _funds_row_to_margins_dict(row: "object", account: str) -> dict:
    """Shape one `daily_book` `kind='funds'` row into the flattened
    Kite-margins()-response column names `_fetch_margins_local` builds
    (via `json_normalize` + `add_prefix("util "/"avail ")`) and
    `routes/funds.py`'s `_COL_MAP` reads — NOT the tradingsymbol/exchange
    shape `_preload_db_lkg_cache`'s holdings/positions branch builds.

    Column mapping, per `daily_snapshot.py:_funds_rows`:
        qty       -> util.debits             avg_cost -> avail.cash
        ltp       -> avail.opening_balance    day_pnl  -> util.realised_m2m
        total_pnl -> net

    Extracted out of `_preload_db_lkg_cache` (pure extract-function
    refactor, 2026-11-20 F4 fix) to keep that function's own cyclomatic
    complexity below the project's D-grade CC gate — same rationale as
    `_compute_lkg_stale_pairs` above (that one already brought the
    function down once, from E/31 to C/20; this branch alone pushed it
    back up to D/26).

    Missing-vs-zero convention preserved: a genuinely absent numeric
    field stays `None`, never coerced to `0.0`.
    """
    return {
        "account": account,
        "type": "C",
        "net": float(row.total_pnl) if row.total_pnl is not None else None,
        "util debits": float(row.qty) if row.qty is not None else None,
        "avail cash": float(row.avg_cost) if row.avg_cost is not None else None,
        "avail opening_balance": float(row.ltp) if row.ltp is not None else None,
        "util realised_m2m": float(row.day_pnl) if row.day_pnl is not None else None,
    }


async def _preload_db_lkg_cache() -> None:
    """Preload the DB-backed LKG cache from daily_book at startup.

    Queries the most-recent batch of holdings + positions + funds rows
    per account (same batch-anchor logic as `_HOLDINGS_SNAPSHOT_SQL` in
    holdings.py) and seeds `broker_apis.set_db_lkg_frame` for each
    account.

    This ensures that after a cold restart where Dhan/Groww login is
    temporarily failing, `_stale_substitute_frame` can serve the previous
    session's data immediately — without waiting for a successful broker
    fetch to populate the in-memory LKG.

    F4 (2026-11-20 incident) — `kind='funds'` was added to this query.
    Margins/funds previously had NO last-known-good that survived a
    restart: ZG0790 had a real `daily_book` funds row sitting unused
    while both conn_service restarts during the incident left margins
    cold with zero substitution. `daily_book`'s funds rows (written by
    `daily_snapshot.py:_funds_rows`) are segment-level cash figures, not
    instrument rows, so they're shaped into the Kite-margins()-flattened
    frame `broker_apis._fetch_margins_local`/`_stale_substitute_frame`
    actually expect, in the per-row loop below — see the comment there
    for why the DB-LKG cache KEY for these rows is "margins", not
    "funds" ("funds" is only the daily_book row's own `kind` column
    value; `_fetch_margins_local` reads the in-memory LKG back out under
    the key "margins", the same string `_fetch_margins_local`'s own
    `_stale_substitute_frame("margins", account)` calls already use).

    Called once at the start of `_task_performance` before the main loop
    (and, since the 2026-11-20 `1115a7b4` fix, also once at conn_service
    startup via `_preload_db_lkg_on_startup` in
    `backend/brokers/service/app.py` — both call this same function, so
    extending it here covers both call sites with no second edit).
    Errors are swallowed — this is a best-effort preload; the in-memory
    LKG remains authoritative once the first successful fetch lands.

    Funds rows are restricted to `exchange='EQUITY'` only (see the SQL's
    WHERE clause below) — `_snap_fetch_funds` (`daily_snapshot.py`) writes
    ONE row per account PER SEGMENT it holds (`equity` AND `commodity`
    when both exist), but `_fetch_margins_local` only ever calls
    `broker.margins(segment="equity")`, never `"commodity"` — its live
    shape is always exactly one row per account. Including the commodity
    row too would silently double a 2-row account into the "margins" LKG
    frame, corrupting any downstream per-account aggregation that assumes
    one row per account (e.g. `routes/funds.py`'s TOTAL-row sum).

    KNOWN LIMITATION, confirmed live on prod (2026-11-20): `daily_book`'s
    unique constraint is `(date, account, kind, symbol)`, and `_funds_rows`
    writes BOTH segments under the SAME sentinel `symbol='__seg__'` — so
    an account with both segments collapses to ONE row per day, and
    whichever segment `_snap_fetch_funds` iterates LAST in its
    `("equity", "commodity")` loop wins the upsert. Confirmed via direct
    query: EVERY `kind='funds'` row in prod is `exchange='COMMODITY'` —
    zero `EQUITY` rows exist at all, for any account, on any day
    checked — so this EQUITY-only filter currently returns NOTHING for
    ZG0790 (or any other account), making this fix a no-op until
    `daily_snapshot.py`'s writer is fixed to stop colliding the two
    segments under one symbol key. This filter is still the right choice
    once that writer fix lands: mapping commodity figures onto an
    equity-shaped margins frame would display WRONG numbers, which is
    worse than showing nothing. Do not loosen this filter to "any
    segment" as a workaround — fix the writer collision instead.

    Funds rows are also exempted from the `db.ltp IS NOT NULL` /
    stale-heuristic filter the holdings/positions branch uses below —
    that heuristic was designed for instrument rows (ltp == avg_cost
    suggesting a stale token); a funds row's `ltp` (opening_balance) can
    legitimately be 0 or null for a Dhan/Groww account with no segment
    balance, and dropping it there would silently re-create the exact gap
    this fix closes.
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    _SQL = """
        WITH latest_batch AS (
            SELECT account, kind, MAX(captured_at) AS max_at
            FROM daily_book
            WHERE kind IN ('holdings', 'positions', 'funds')
            GROUP BY account, kind
        )
        SELECT db.account, db.kind, db.symbol, db.exchange,
               db.qty, db.avg_cost, db.ltp, db.day_pnl, db.total_pnl,
               db.captured_at
        FROM daily_book db
        JOIN latest_batch lb
          ON db.account = lb.account
         AND db.kind    = lb.kind
         AND db.captured_at = lb.max_at
        WHERE (
                db.kind != 'funds'
                AND db.ltp IS NOT NULL
                AND NOT (db.ltp = 0
                         AND (db.total_pnl = 0 OR db.total_pnl IS NULL)
                         AND db.avg_cost IS NOT NULL AND db.avg_cost > 0)
              )
           OR (db.kind = 'funds' AND db.exchange = 'EQUITY')
        ORDER BY db.account, db.kind, db.symbol
    """
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(_SQL))
            rows = result.all()
    except Exception as exc:
        logger.warning(f"[DB-LKG] preload query failed: {exc}")
        return

    if not rows:
        logger.debug("[DB-LKG] preload: no daily_book rows found")
        return

    # Defensive hardening (2026-09-29 GOLDM incident, expiry_freeze.py):
    # skip any 'positions' row whose contract has already passed its own
    # expiry freeze window so a future failed/skipped fetch interval can't
    # silently substitute an expired-past-freeze-window row into the LKG
    # fallback. No live evidence this path is currently firing the bug —
    # the confirmed defect was the live-fetch path (`positions.py:_fetch()`,
    # see `_filter_expired_live_rows`) — but this preload shares the
    # identical unfiltered-assumption gap, so it gets the same guard.
    # Non-F&O symbols (holdings rows, equity) return False immediately
    # with zero DB calls via `is_live_row_past_freeze_window`'s fast path.
    # Extracted into `_compute_lkg_stale_pairs` (pure extract-function
    # refactor, 2026-09-29) to keep this function's own cyclomatic
    # complexity below the project's D-grade CC gate — see that helper's
    # docstring for the full behavioural contract (unchanged).
    _stale_pairs = await _compute_lkg_stale_pairs(rows)

    # Group rows by (account, kind) and build DataFrames.
    from collections import defaultdict
    import pandas as pd
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        _lkg_group_row(row, grouped, _stale_pairs)

    from backend.brokers.broker_apis import set_db_lkg_frame
    n_loaded = 0
    for (account, kind), acct_rows in grouped.items():
        df = pd.DataFrame(acct_rows)
        set_db_lkg_frame(kind, account, df)
        n_loaded += 1

    logger.info(
        f"[DB-LKG] preloaded {n_loaded} (account, kind) pairs "
        f"from daily_book ({len(rows)} rows total)"
    )


async def _task_performance(state: dict) -> None:
    """Refresh performance data every N minutes during market hours."""
    from backend.brokers.broker_apis import fetch_holidays
    from backend.api.cache import invalidate
    from backend.api.routes.ws import broadcast
    import json

    # These used to read only from YAML; now pull live from the DB
    # settings cache (which reloads on every PATCH via /admin/settings),
    # falling back to YAML, then to the in-code default. That lets the
    # operator retune the performance cadence at runtime without a
    # redeploy. `interval` is picked up here once per task start; the
    # re-read happens each iteration so a settings change lands on the
    # next tick instead of after a service restart.
    from backend.shared.helpers.settings import get_int
    def _interval():
        return get_int("performance.refresh_interval",
                       config.get("performance_refresh_interval", 5))
    def _open_offset():
        return get_int("performance.open_summary_offset_min",
                       config.get("open_summary_offset_minutes", 15))

    seg_state       = _default_seg_state()
    alert_state     = {}
    holiday_cache: dict = {}

    # Preload the DB-backed LKG cache from daily_book so Dhan/Groww accounts
    # can serve their last-session data immediately after a cold restart,
    # before the first successful broker fetch populates the in-memory LKG.
    try:
        await _preload_db_lkg_cache()
    except Exception as _pre_exc:
        logger.warning(f"[DB-LKG] preload failed (non-fatal): {_pre_exc}")

    global _PERF_KICK_EVENT
    _PERF_KICK_EVENT = asyncio.Event()

    while True:
        # Re-read each iteration so a /admin/settings tweak lands on the
        # next cycle instead of after a service restart.
        interval     = _interval()
        open_offset  = _open_offset()
        # asyncio.wait_for instead of plain sleep so the sim driver can
        # signal an immediate kick via kick_performance() when it
        # auto-stops. Without this, an auto-stopped sim left up to 5 min
        # where the live engine wasn't running (still waiting for the
        # next 5-min cycle) AND the sim engine was already inactive.
        try:
            await asyncio.wait_for(_PERF_KICK_EVENT.wait(), timeout=interval * 60)
        except asyncio.TimeoutError:
            pass
        _PERF_KICK_EVENT.clear()

        # Dev-idle gate — on non-main branches, when execution.dev_active
        # is False AND no sim/replay driver is running, skip the broker
        # fetch entirely. Picking PAPER/SIM/REPLAY from the navbar flips
        # dev_active=True; picking IDLE flips it back. Prod (main) always
        # passes this check. Stops dev from hammering broker APIs when no
        # operator is actively trading.
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            continue

        now   = timestamp_indian()
        today = now.date()

        # Refresh holiday calendars at year boundary
        if not holiday_cache or state.get('_hol_year', None) != today.year:
            holiday_cache = {}
            state['_hol_year'] = today.year

        segments = _get_segments()
        await _bg_warm_holiday_cache(holiday_cache, segments, fetch_holidays)

        # Pass `exchange=` to is_market_open so the live-quote probe
        # can override the calendar verdict. Catches MCX evening
        # sessions on equity holidays (NSE's COM segment lists those
        # as closed but MCX is actually trading) and Muhurat days
        # the calendar doesn't list.
        #
        # Perf: offload to a thread because is_market_open → probe_market_active
        # → kite.quote() is a blocking HTTP call (requests/urllib3) inside the
        # asyncio main thread. py-spy caught a sample blocked in ssl.send.
        # Cache (60s TTL) usually short-circuits this, but on a cache miss the
        # loop stalls for ~100-200ms (longer on a Kite outage).
        open_segments = await _perf_probe_open_segments(segments, holiday_cache, now)

        # Market-closure report is owned entirely by `_run_close_once`
        # (polled every 30s from `_task_post_market_cron`, MCX-only — see
        # its docstring). No close-summary work happens on this task's own
        # (coarser, interval-gated) clock; when all segments are closed
        # there's nothing left for the performance-refresh cycle to do.
        if not open_segments:
            continue

        sim_active = _bg_is_sim_active()

        try:
            (df_holdings, sum_holdings, df_positions, sum_positions,
             df_margins) = await _perf_fetch_all_broker_data()

            ist_display = timestamp_display()
            perf_key    = get_nearest_time(interval=interval)

            # Full portfolio summaries — _fetch_holdings_direct /
            # _fetch_positions_direct already return (raw, summary) where
            # summary IS the per-account + TOTAL groupby aggregate with the
            # same columns that _summarise_holdings/positions would produce
            # from the unfiltered raw frame. Reuse them directly instead of
            # recomputing the same groupby.
            all_sum_h = sum_holdings
            all_sum_p = sum_positions

            # Intraday equity-curve — one point per tick during market hours.
            # Skipped while the simulator is active so fabricated P&L never
            # pollutes the real intraday history.
            if not sim_active:
                _perf_append_intraday_equity(all_sum_h, all_sum_p, now, today)

            await _perf_send_open_summaries(
                open_segments, seg_state, now, today, open_offset,
                all_sum_h, all_sum_p, ist_display, df_margins, df_positions,
            )

            # Loss alerts are now entirely owned by the v2 agent engine below
            # (loss-* BUILTIN_AGENTS). alert_utils.check_and_alert is retired.

            # Run agent engine with market data context — but skip entirely
            # while the simulator is active. The sim driver owns run_cycle
            # while it's running; mixing a live fire with a fabricated one
            # would corrupt rate history and spam the Telegram group.
            await _perf_run_agent_engine(
                sim_active, df_holdings, df_positions, df_margins,
                sum_holdings, sum_positions, ist_display, now, seg_state,
                alert_state, segments,
            )

            # Phase 2 — seed KiteTicker with any newly-discovered symbols
            # from the live positions + holdings book. The sparkline warm
            # task handles watchlist symbols; this covers the trading book
            # (F&O positions, held equities) which changes intraday.
            # subscribe() is idempotent — re-subscribing known tokens is a
            # no-op. We never unsubscribe stale symbols (Phase 2 simplicity).
            #
            # Backstop: when an account's circuit-breaker is open (e.g.
            # Dhan auth failure), its DataFrame is empty.  Union the live
            # pairs with the last-known symbols from daily_book so Kite
            # ticker subscriptions are maintained across breaker-open
            # periods.  _snapshot_book_symbols() is DB-backed and survives
            # conn_service restart + any unhealthy broker account.
            await _perf_subscribe_book_symbols(df_holdings, df_positions)

            # Invalidate only the caches this refresh actually renewed.
            # News / market / instruments have their own longer TTLs (days)
            # and don't change per tick — evicting them here used to force
            # a cold refetch on the next request for no benefit.
            for _k in ("holdings", "positions", "funds", "orders"):
                invalidate(_k)
            broadcast(json.dumps({
                "event":        "performance_updated",
                "refreshed_at": ist_display,
                "interval_key": perf_key,
            }))
            logger.info(f"Background: performance refreshed — {ist_display}")

        except Exception as e:
            logger.error(f"Background: performance refresh failed: {e}")


# ---------------------------------------------------------------------------
# Litestar lifecycle hooks
# ---------------------------------------------------------------------------

def _bg_parse_expiry_check_time(cfg_time: str) -> tuple[int, int]:
    """Parse 'HH:MM' string → (hh, mm). Falls back to (9, 20) on bad input."""
    try:
        hh_s, mm_s = cfg_time.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError("out of range")
        return hh, mm
    except Exception:
        logger.warning(f"Background: algo.expiry_check_time={cfg_time!r} invalid, defaulting to 09:20")
        return 9, 20


async def _task_expiry_check() -> None:
    """Check once daily at 09:20 IST whether today is an expiry day.

    2026-11-23 fix (Part C): this task NO LONGER calls `engine.run()` —
    the one actual close action, confirmed by grep, flagged by the
    commit that retires this call, and by CLAUDE.md's own "Expiry
    pre-close alert + auto-close" entry. It used to construct its own
    `ExpiryEngine` with no `agent_id` (`ExpiryEngine(on_event=...)`,
    no `agent_id=` kwarg), so any HELD row it staged could never be
    auto-released by `_task_agent_close_auto_release` (which requires
    a real `agent_id` to check the kill switch) — an unreleasable hold
    that sat forever until an operator noticed and clicked Release by
    hand. The real close path is now owned exclusively by the agent
    engine's `expiry-day-itm-auto-close` (`_action_live_expiry_auto_
    close`, `actions_live.py`), which always passes a real `agent_id`
    and wires a concrete auto-release deadline. `close_positions()`
    itself also now refuses outright to stage a HELD row with no
    `agent_id` (defense in depth — see its own docstring), so even a
    FUTURE caller that reintroduces this exact mistake is refused
    rather than silently reproducing the bug.

    2026-11-24 fix (audit finding #16): the morning detection scan
    itself is now removed too. It made a real daily broker round-trip
    (positions + instruments) solely to log/broadcast
    `expiry_day_detected` — confirmed via grep (and pinned by
    `test_expiry_day_detected_has_zero_consumers`) to have zero
    consumers in frontend or backend. Against this project's own
    closed-window/unnecessary-broker-call discipline, that cost was
    never justified by the information it produced: "do I hold
    anything expiring today" is already reported, far more usefully
    (with moneyness/position breakdown), by `expiry-day-preclose-
    alert` and the two morning-preview agents, which run on real
    agent-engine cycles rather than a second, independent broker call.
    This task is kept (not deleted outright) purely as the scheduling
    skeleton + prod-only safety gate, in case a future cheap, non-
    broker-touching daily check wants this time slot.

    SAFETY GATE — prod only. expiry.py → chase.py::_place_order calls
    broker.place_order() directly with NO paper_trading_mode / branch
    check, so without this gate dev would race prod to close the same
    Kite-account positions tomorrow (both environments share
    secrets.yaml::kite_accounts). The bg-expiry task itself runs on
    both, but exits immediately on non-main branches.
    """
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        logger.info("Background: bg-expiry inert on non-main branch "
                    "(expiry close orders are prod-only — see CLAUDE.md)")
        while not is_prod_branch():
            await asyncio.sleep(300)
        return

    from backend.shared.helpers.settings import get_string
    global _expiry_last_run_date
    while True:
        now = timestamp_indian()
        today = now.date()
        # Schedule for algo.expiry_check_time IST daily (default 09:20).
        # Operator can update via /admin/settings (e.g. "15:00" for an
        # EOD-only close window) — re-read each loop so changes apply
        # on the next cycle without a service restart.
        cfg_time = get_string("algo.expiry_check_time", "09:20") or "09:20"
        hh, mm = _bg_parse_expiry_check_time(cfg_time)
        check_time = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now >= check_time:
            if _expiry_last_run_date != today:
                delay_s = 0.0  # past scheduled time but haven't run today — fire immediately
            else:
                check_time += timedelta(days=1)
                delay_s = max(0.0, (check_time - now).total_seconds())
        else:
            delay_s = max(0.0, (check_time - now).total_seconds())
        if delay_s:
            logger.info(f"Background: expiry check sleeping {delay_s/3600:.1f}h until {check_time.strftime('%H:%M')} IST")
            await asyncio.sleep(delay_s)

        try:
            # 2026-11-24 fix (audit finding #16): no broker call here
            # any more — see this function's own docstring. Real
            # detection/alerting is owned by the expiry-day-{mcx,nse}-
            # preclose-alert pair (exchange-pure split 2026-11-26) and
            # the morning-preview agents, which already run on the
            # agent engine's own cycle.
            logger.info("Background: daily expiry-check tick — no broker call; "
                        "see expiry-day-mcx-preclose-alert / expiry-day-nse-preclose-alert "
                        "for real-time status")
            today = timestamp_indian().date()
            _expiry_last_run_date = today
        except Exception as e:
            logger.error(f"Background: expiry check failed: {e}")


async def _task_nav_compute() -> None:
    """
    Firm-level NAV snapshot daily at 16:00 IST (15 min after the
    per-strategy snapshot task; 30 min after NSE equity close so the
    day's MTM is settled). Writes one row per day into `nav_daily`
    via the idempotent upsert in `nav.write_nav_snapshot()`.

    On boot, if today's NAV row is missing AND it's already past
    16:00 IST AND markets are closed, fire one immediately so the
    /nav page doesn't show a stale curve. Otherwise sleep to the
    next 16:00 IST and tick from there.

    Per-day failures log + drop; the next day's run picks up the
    cadence on its own.
    """
    from backend.api.algo.nav import write_nav_snapshot
    from backend.shared.helpers.date_time_utils import timestamp_indian
    import asyncio as _asyncio

    while True:
        now_ist = timestamp_indian()
        target = now_ist.replace(hour=16, minute=0, second=0, microsecond=0)
        if now_ist >= target:
            target = target + timedelta(days=1)
        sleep_s = max(0, (target - now_ist).total_seconds())
        logger.info(
            f"_task_nav_compute: sleeping {sleep_s/3600:.2f}h "
            f"until {target.isoformat()}"
        )
        await _asyncio.sleep(sleep_s)
        try:
            snap = await write_nav_snapshot()
            logger.info(
                f"_task_nav_compute: wrote NAV ₹{snap['nav']:,.0f} for "
                f"{timestamp_indian().date().isoformat()}"
            )
            try:
                from backend.api.audit import write_audit_event
                write_audit_event(
                    category="system.nav",
                    action="NAV_SNAPSHOT",
                    actor_username="system",
                    actor_role="system",
                    target_type="nav_daily",
                    target_id=timestamp_indian().date().isoformat(),
                    summary=(f"₹{snap['nav']:,.0f} · cash=₹{snap.get('cash_total',0):,.0f}"
                             f" · pos=₹{snap.get('positions_mtm',0):,.0f}"
                             f" · hold=₹{snap.get('holdings_mtm',0):,.0f}")[:1000],
                )
            except Exception:
                pass
        except Exception as exc:
            logger.warning(f"_task_nav_compute: cycle failed: {exc}")
            try:
                from backend.api.audit import write_audit_event
                write_audit_event(
                    category="system.nav",
                    action="NAV_SNAPSHOT_FAILED",
                    actor_username="system",
                    actor_role="system",
                    target_type="nav_daily",
                    target_id=timestamp_indian().date().isoformat(),
                    summary=f"compute failed: {exc}"[:1000],
                    status_code=500,
                )
            except Exception:
                pass


async def _task_monthly_statement() -> None:
    """
    Auto-email LP monthly statements. Wakes daily at 02:00 IST and
    processes any (LP, prior-month) pair that doesn't yet have a
    `monthly_statements` row.

    Cadence rationale:
    - 02:00 IST is well outside the broker-quota window and gives
      `_task_nav_compute` (16:00 IST the prior day) ten hours to
      settle the period's closing NAV.
    - "Prior month" is derived from today's IST date, so the first
      wake on or after the 1st of any month fires. If the server is
      down on the 1st, the 2nd's wake catches up — same row, same
      unique-key, same idempotency guarantee.
    - The DB unique constraint on (user, year, month) is the actual
      lock; if two wakes race (operator manually triggers + cron
      fires), the second INSERT 23505s and we skip cleanly.

    Failures (PDF render, SMTP) land in `monthly_statements.error`
    so admin can inspect; manually deleting the row queues a retry
    on the next wake.

    Gated by `is_enabled('mail')` so dev branches don't blast LPs
    with statements.
    """
    import asyncio as _asyncio
    from datetime import date as _date
    from sqlalchemy import select as _select
    from backend.api.database import async_session
    from backend.api.models import MonthlyStatement, User
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from backend.shared.helpers.utils import is_enabled

    while True:
        now_ist = timestamp_indian()
        target = now_ist.replace(hour=2, minute=0, second=0, microsecond=0)
        if now_ist >= target:
            target = target + timedelta(days=1)
        sleep_s = max(0, (target - now_ist).total_seconds())
        logger.info(
            f"_task_monthly_statement: sleeping {sleep_s/3600:.2f}h "
            f"until {target.isoformat()}"
        )
        await _asyncio.sleep(sleep_s)

        # Two gates: branch-level mail capability (dev/prod) +
        # operator-opt-in setting. The setting defaults to False so
        # deploying this code doesn't auto-fire to every LP at the
        # next 02:00 IST — operator must flip it on from /admin/
        # settings after validating PDFs via the admin Preview
        # button.
        if not is_enabled("mail"):
            logger.info("_task_monthly_statement: mail capability off, skipping")
            continue
        from backend.shared.helpers.settings import get_bool as _get_bool
        if not _get_bool("notifications.monthly_statement_email", False):
            logger.info("_task_monthly_statement: setting opt-in off, skipping")
            continue

        # Prior-month period = (year, month) before today's IST.
        today = timestamp_indian().date()
        first_of_this_month = _date(today.year, today.month, 1)
        prior_period_end = first_of_this_month - timedelta(days=1)
        period_year  = prior_period_end.year
        period_month = prior_period_end.month

        try:
            async with async_session() as s:
                eligible = (await s.execute(
                    _select(User).where(
                        User.is_active.is_(True),
                        User.share_pct > 0,
                        User.email.is_not(None),
                        User.email != "",
                    )
                )).scalars().all()
                # IDs of users already sent this period — single query
                # to avoid one round-trip per LP. With <10 LPs this is
                # negligible either way, but keeps the pattern clean.
                already_sent = (await s.execute(
                    _select(MonthlyStatement.user_id).where(
                        MonthlyStatement.period_year  == period_year,
                        MonthlyStatement.period_month == period_month,
                    )
                )).scalars().all()
            sent_ids = set(already_sent)
            pending = [u for u in eligible if u.id not in sent_ids]
            if not pending:
                logger.info(
                    f"_task_monthly_statement: nothing to send for "
                    f"{period_year}-{period_month:02d} (eligible={len(eligible)})"
                )
                continue

            logger.info(
                f"_task_monthly_statement: processing {len(pending)} LPs "
                f"for period {period_year}-{period_month:02d}"
            )
            sent_ok = 0
            for user in pending:
                await _send_one_monthly_statement(user, period_year, period_month)
                sent_ok += 1
                # Gentle pacing so a burst of SMTP doesn't get
                # rate-limited by Hostinger. Even 10 LPs only costs
                # 10s total.
                await _asyncio.sleep(1)

            logger.info(
                f"_task_monthly_statement: done "
                f"({sent_ok}/{len(pending)} sent)"
            )

        except Exception as exc:
            logger.warning(f"_task_monthly_statement: cycle failed: {exc}")


async def _bg_compute_and_send_statement(
    user,
    period_year: int,
    period_month: int,
    compute_statement,
    render_statement_pdf,
    send_email,
) -> tuple[Optional[str], bytes, list[str]]:
    """Compute, render, and email one LP's monthly statement.

    Returns (error_str_or_None, pdf_bytes, recipients)."""
    import asyncio as _asyncio
    error: Optional[str] = None
    pdf_bytes: bytes = b""
    recipients: list[str] = []
    try:
        data = await compute_statement(user.id, period_year, period_month)
        if data is None:
            error = "No NAV data for this period"
        else:
            pdf_bytes = await _asyncio.to_thread(render_statement_pdf, data)
            recipients = [user.email]
            subject = f"RamboQuant statement — {data.period_start.strftime('%b %Y')}"
            html_body = _monthly_statement_html(user, data)
            ok, msg = await _asyncio.to_thread(
                send_email,
                user.display_name or user.username,
                user.email,
                subject,
                html_body,
                attachments=[(
                    pdf_bytes,
                    f"ramboquant_{period_year:04d}_{period_month:02d}.pdf",
                    "application/pdf",
                )],
            )
            if not ok:
                error = f"SMTP: {msg}"
    except Exception as exc:
        error = f"render/send: {exc}"
    return error, pdf_bytes, recipients


def _bg_statement_audit(
    user,
    period_year: int,
    period_month: int,
    error: Optional[str],
    pdf_bytes: bytes,
    recipients: list[str],
) -> None:
    """Write the monthly-statement audit row (non-raising)."""
    try:
        from backend.api.audit import write_audit_event
        write_audit_event(
            category="system.statement",
            action=("STATEMENT_SENT" if not error else "STATEMENT_FAILED"),
            actor_username="system",
            actor_role="system",
            target_type="user",
            target_id=str(user.id),
            summary=(f"{period_year}-{period_month:02d} → "
                     f"{', '.join(recipients) or '?'}"
                     + (f" · ERROR: {error}" if error else
                        f" · {len(pdf_bytes)} bytes"))[:1000],
            status_code=(200 if not error else 500),
        )
    except Exception as _aud_e:
        logger.debug(f"statement audit skipped: {_aud_e}")


async def _send_one_monthly_statement(user, period_year: int, period_month: int) -> None:
    """Helper: compute → render → email → audit for one LP. Each
    failure surface inserts a `monthly_statements` row with `error`
    set so the operator can see what went wrong; deleting the row
    requeues the LP for the next bg wake."""
    import asyncio as _asyncio
    from datetime import datetime as _datetime, timezone as _tz
    from sqlalchemy.exc import IntegrityError as _IntegrityError
    from backend.api.algo.investor_statement import (
        compute_statement, render_statement_pdf,
    )
    from backend.api.database import async_session
    from backend.api.models import MonthlyStatement
    from backend.shared.helpers.mail_utils import send_email

    error, pdf_bytes, recipients = await _bg_compute_and_send_statement(
        user, period_year, period_month,
        compute_statement, render_statement_pdf, send_email,
    )

    try:
        async with async_session() as s:
            row = MonthlyStatement(
                user_id=user.id,
                period_year=period_year,
                period_month=period_month,
                sent_at=(_datetime.now(_tz.utc) if not error else None),
                recipients_json=recipients,
                pdf_size_bytes=len(pdf_bytes) or None,
                error=error,
            )
            s.add(row)
            await s.commit()
    except _IntegrityError:
        # Concurrent run inserted first — fine. We've already sent
        # the email; the prior row is the source of truth.
        logger.info(
            f"_send_one_monthly_statement: dup row for u={user.id} "
            f"{period_year}-{period_month:02d} (race / catch-up)"
        )
    except Exception as exc:
        # Row insert failed but email may have gone out. Log loudly
        # — next day's run will re-fire (no row = LP gets a second
        # copy). Operator should manually delete + re-trigger
        # corrective action.
        logger.error(
            f"_send_one_monthly_statement: audit row insert failed for "
            f"u={user.id} {period_year}-{period_month:02d}: {exc}"
        )

    if error:
        logger.warning(
            f"_send_one_monthly_statement: u={user.id} "
            f"{period_year}-{period_month:02d}: {error}"
        )
    else:
        logger.info(
            f"_send_one_monthly_statement: u={user.id} "
            f"{period_year}-{period_month:02d}: sent ({len(pdf_bytes)} bytes)"
        )
    _bg_statement_audit(user, period_year, period_month, error, pdf_bytes, recipients)


def _monthly_statement_html(user, data) -> str:
    """Cream/champagne HTML body matching the LP portal palette.
    Plain inline-styled HTML so it renders consistently across
    Gmail / Outlook / Apple Mail without CSS class support."""
    period_label = data.period_start.strftime("%b %Y")
    fmt_inr = lambda v: _html_inr(v)
    fmt_pct = lambda v: "—" if v is None else f"{'+' if v >= 0 else ''}{v * 100:.2f}%"
    pnl_colour = lambda v: "#14653a" if (v or 0) > 0 else ("#962d2d" if (v or 0) < 0 else "#2a2418")

    return f"""\
<!DOCTYPE html>
<html><body style="margin:0; padding:0; background:#fdfaf2; color:#2a2418; font-family:-apple-system,BlinkMacSystemFont,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#fdfaf2; padding:20px 0;">
  <tr><td align="center">
    <table width="600" cellpadding="0" cellspacing="0" style="max-width:600px; background:#ffffff; border:1px solid #e7e0cf; border-radius:8px;">
      <tr><td style="background:#d4920c; padding:14px 22px;">
        <div style="color:#ffffff; font-weight:800; font-size:16px; letter-spacing:0.06em;">RAMBOQUANT ANALYTICS LLP</div>
        <div style="color:#fffaee; font-size:11px; margin-top:2px;">Statement of Account · {period_label}</div>
      </td></tr>
      <tr><td style="padding:22px 24px;">
        <p style="margin:0 0 14px; font-size:14px;">Hello {user.display_name or user.username},</p>
        <p style="margin:0 0 18px; font-size:13px; line-height:1.55;">
          Your RamboQuant statement for <strong>{period_label}</strong> is attached. A quick summary:
        </p>
        <table width="100%" cellpadding="0" cellspacing="0" style="font-size:13px; margin-bottom:18px;">
          <tr><td style="padding:4px 0; color:#8b7340;">Closing slice</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:#d4920c;">{fmt_inr(data.closing_share)}</td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Period P&L</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:{pnl_colour(data.share_period_delta)};">
                {fmt_inr(data.share_period_delta)} ({fmt_pct(data.share_period_pct)})
              </td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Since-inception P&L</td>
              <td align="right" style="padding:4px 0; font-weight:700; color:{pnl_colour(data.cumulative_pnl)};">
                {fmt_inr(data.cumulative_pnl)} ({fmt_pct(data.cumulative_pnl_pct)})
              </td></tr>
          <tr><td style="padding:4px 0; color:#8b7340;">Your share of fund</td>
              <td align="right" style="padding:4px 0; font-weight:700;">{data.share_pct:.2f}%</td></tr>
        </table>
        <p style="margin:0 0 14px; font-size:12px; color:#8b7340; line-height:1.55;">
          The attached PDF carries the full breakdown — daily NAV, opening / closing
          slice, and the firm's NAV movement for the period.
        </p>
        <p style="margin:0; font-size:12px; color:#8b7340; line-height:1.55;">
          For questions or to update your contact details, reply to this email.
        </p>
      </td></tr>
      <tr><td style="padding:16px 24px; border-top:1px solid #e7e0cf; font-size:11px; color:#8b7340;">
        RamboQuant Analytics LLP · <a href="https://ramboq.com" style="color:#d4920c; text-decoration:none;">ramboq.com</a>
      </td></tr>
    </table>
  </td></tr>
</table>
</body></html>"""


def _html_inr(v: Optional[float]) -> str:
    if v is None:
        return "—"
    abs_v = abs(v)
    sign = "-" if v < 0 else ""
    if abs_v >= 1e7:
        return f"{sign}₹{abs_v / 1e7:,.2f} Cr"
    if abs_v >= 1e5:
        return f"{sign}₹{abs_v / 1e5:,.2f} L"
    return f"{sign}₹{int(round(abs_v)):,}"


async def trigger_close_snapshot(gate: str) -> bool:
    """Fire the daily_book LTP close snapshot for *gate* (e.g. "NON-MCX" or "MCX").

    Called by ``_snapshot_probe_nse_mcx`` when a session's ``snapshot_time``
    matches the current IST minute and the session is a regular trading window
    (not a settlement pass).  Logs the gate label so incidents are traceable.

    Returns ``_snapshot_fire``'s own result — whether the caller's daily dedup
    sentinel should be marked "fired" (see that function's docstring).
    """
    label = f"{gate.lower()}-close"
    logger.info(f"Background: {gate} close-snapshot trigger — firing [{label}]")
    return await _snapshot_fire(label)


async def trigger_settlement_capture(gate: str) -> bool:
    """Fire the BHAV/settlement snapshot pass for *gate*.

    Called by ``_snapshot_probe_nse_mcx`` when the matched session's
    ``session_name`` equals ``"settlement"`` — e.g. NSE at 16:15 IST or
    MCX at 00:15 IST.  The ``market_open=False`` flag ensures ``snapshot_daily_book``
    captures settlement prices even if the time-of-day check would otherwise
    classify the exchange as still active.

    Returns ``_snapshot_fire``'s own result (see that function's docstring).
    """
    label = f"{gate.lower()}-settlement"
    logger.info(f"Background: {gate} settlement trigger — firing [{label}]")
    return await _snapshot_fire(label, market_open=False)


async def _snapshot_probe_nse_mcx() -> None:
    """Fire close-snapshot triggers keyed on the exchange_clock schedule.

    Called every 30 s from ``_task_daily_snapshot``. Delegates trigger detection
    to ``exchange_clock.sessions_with_snapshot_time_now()`` which returns sessions
    whose ``snapshot_time`` matches the current IST minute (±1 min tolerance).
    A per-gate daily dedup sentinel (``_snapshot_fired_today``) ensures each gate
    fires exactly once per calendar day even if multiple 30-second polls land in
    the ±1 min window — but ONLY once it actually succeeds cleanly for every
    account (2026-11-23 fix, see ``_snapshot_fire``'s own docstring). A run with
    per-account errors leaves the sentinel unset so the NEXT 30s tick inside the
    same window retries it, instead of silently never writing that account's
    EOD row for the day.

    Settlement snapshot sessions (session_name == "settlement") are intentionally
    skipped — previous_close is now set at 08:00 IST via fix_daily_book_prev_close
    using broker close_price, which provides the same settlement reference without
    a separate 16:15 / 00:15 snapshot pass.
    """
    from datetime import date as _date
    global _snapshot_fired_today
    today = _date.today()
    sessions = exchange_clock.sessions_with_snapshot_time_now()
    for session in sessions:
        if _snapshot_fired_today.get(session.gate) == today:
            continue  # already fired this gate today
        if session.session_name == "settlement":
            # Settlement snapshot passes removed — prev_close is updated at 08:00 IST
            # via fix_daily_book_prev_close(settlement_map=...). Skip silently.
            logger.debug(
                "Background: %s settlement session at snapshot_time — skipping "
                "(prev_close handled by 08:00 IST fix_daily_book_prev_close)",
                session.gate,
            )
            _snapshot_fired_today[session.gate] = today
        else:
            if await trigger_close_snapshot(session.gate):
                _snapshot_fired_today[session.gate] = today


async def _snapshot_fire(label: str, *, market_open: bool = True) -> bool:
    """Invoke ``snapshot_daily_book`` and log the result summary.

    Returns whether the caller should mark its daily dedup sentinel as
    "fired" (see ``_snapshot_fired_today``):

    - A raised exception (e.g. DB unreachable) always returns ``True`` —
      catches and logs it so the sentinel still gets marked, same as
      before this function returned a value at all. A systemic failure
      like this is unlikely to self-heal within the same ~1-2 minute
      snapshot_time window, so retrying it every 30s would just repeat
      the same failure noisily with no benefit (the original "no retry
      storm" rationale this function's docstring used to carry).
    - A clean run (``result["errors"]`` empty) returns ``True`` — the
      normal case.
    - A run with per-account errors (``result["errors"]`` non-empty, but
      ``snapshot_daily_book`` itself returned normally — e.g. one
      account's broker call threw a connection/server error at MCX close,
      caught per-account inside ``_fetch_account_data``) returns
      ``False``. 2026-11-23 fix (operator: "snapshot refresh ... when
      snapshot is not taken at the end of mcx because of server issue or
      connection issue with specific account") — this used to be
      indistinguishable from the clean case: the sentinel was marked
      "fired" either way, so that one account's EOD row for the day was
      never written and NOTHING ever retried it (not the next 30s tick,
      whose own dedup check saw "already fired"; not the restart
      catch-up path, which checks the identical sentinel). A per-account
      degradation is usually transient — allowing the caller to retry it
      within the same bounded ±1 min snapshot_time window (a handful of
      30s ticks, not an unbounded storm) gives it a real chance to
      self-heal same-night instead of silently staying stale until
      tomorrow.

    Also promotes the errors-present case from INFO to ERROR — logged
    through the generic ``logger.error`` call, ERROR_AGENT's existing
    blanket catch-all picks it up with no new alert wiring, same as
    every other unscoped error in this codebase.
    """
    from backend.api.algo.daily_snapshot import snapshot_daily_book

    try:
        result = await snapshot_daily_book(market_open=market_open)
        if result["errors"]:
            logger.error(
                f"Background: daily snapshot [{label}] had per-account "
                f"failures — accounts={result['accounts']} "
                f"h={result['holdings_rows']} p={result['positions_rows']} "
                f"t={result['trades_rows']} errors={result['errors']}"
            )
            return False
        logger.info(
            f"Background: daily snapshot [{label}] — "
            f"accounts={result['accounts']} "
            f"h={result['holdings_rows']} p={result['positions_rows']} "
            f"t={result['trades_rows']} errors={result['errors']}"
        )
        return True
    except Exception as e:
        logger.error(f"Background: daily snapshot [{label}] failed: {e}")
        return True


async def _snapshot_unsub_nonmcx() -> None:
    """Unsubscribe all non-MCX ticker tokens (called at NON-MCX close + 1 min).

    NSE/BSE close at 15:30; OFS/special sessions end by ~16:15.  Dropping
    the non-MCX subscriptions reduces WebSocket payload volume for the
    evening MCX session.  This is a direct-KiteTicker-mode-only concern
    (the socket/subscription list it trims lives on the real
    ``TickerManager``).  Under ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker
    object is a ``MmapTickReader`` that owns no socket of its own — the
    real subscription list lives in conn_service, so this is an
    intentional no-op here, not a missing-method skip.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        _ticker_obj = get_ticker()
        if is_cutover_on():
            logger.debug(
                "Background: unsubscribe_non_mcx — intentional no-op in "
                "conn-service mode (MmapTickReader owns no socket to trim)"
            )
            return
        await _ticker_obj.unsubscribe_non_mcx()
    except Exception as _unsub_exc:
        logger.warning(f"Background: unsubscribe_non_mcx failed: {_unsub_exc}")


def _snapshot_stop_ticker() -> None:
    """Stop the KiteTicker after MCX settlement.

    Fires at MCX close + 1 min (default 23:31 IST, 23:56 IST during the
    US-winter non-agri window — see `_ticker_window_end()`) via
    ``_ds_tick_mcx_stop``; SessionGuard's ``_sg_recover_mcx_close`` can
    also fire it post-midnight in [00:00, 02:00) after a restart that
    missed the original window.

    Frees the Twisted reactor and socket so the 08:00 restart begins from
    a clean state.  This is a direct-KiteTicker-mode-only concern.  Under
    ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker object is a
    ``MmapTickReader`` which owns no socket/reactor of its own (that
    lives in conn_service) — stopping its local poll task here would
    just kill the local tick-forwarder until the 08:00 restart, with no
    corresponding benefit, so this is an intentional no-op in that mode.

    2026-10-28 fix — also clears `_TICKER_CALENDAR_STATE`'s `connected`
    flag right here, in BOTH modes, instead of waiting for the IST
    calendar-date rollover at midnight. Before this fix,
    `ticker_connected_today()` (read by `_task_ticker_watchdog` to
    decide whether to skip broker/connection-inspection work entirely)
    kept reporting `True` for the ~29 minutes between this function's
    23:31 IST stop and the midnight rollover that used to be the only
    thing that could make `st.get("date") == timestamp_indian().date()`
    go False — during that window the ticker is genuinely stopped (by
    this same function), so the watchdog was skipping real checks
    against a connection that no longer exists.
    `get_ticker_calendar_status()` (the `/api/admin/broker-health`
    badge) was never affected by this gap — its own [08:00, window_end)
    clock-window check already reports idle regardless of this field's
    staleness; only `ticker_connected_today()`'s bare date-equality
    check had it. Uses the SAME `_ticker_calendar_mark()` idiom every
    other writer of this state uses — no parallel mechanism.

    2026-11 fix — the recorded `reason` string used to hardcode the
    literal text "23:31 IST" regardless of season. It now reflects the
    REAL resolved stop time for `today` (`_ticker_window_end(today) + 1
    min`, the same arithmetic `_ds_tick_mcx_stop()` itself uses to
    decide WHEN to call this function) — cosmetic only, since the real
    stop trigger was already DST-aware; this fixes only the displayed
    claim about it.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        _ticker_obj = get_ticker()
        if is_cutover_on():
            logger.debug(
                "Background: ticker stop — intentional no-op in "
                "conn-service mode (MmapTickReader owns no socket/reactor)"
            )
        else:
            _ticker_obj.stop()
    except Exception as _stop_exc:
        logger.warning(f"Background: ticker stop failed: {_stop_exc}")
    finally:
        try:
            today = timestamp_indian().date()
            try:
                stop_at = (
                    datetime.combine(today, _ticker_window_end(today))
                    + timedelta(minutes=1)
                ).time()
                reason = f"ticker stopped for the night at {stop_at:%H:%M} IST"
            except Exception:
                # Never let a resolver hiccup block the real mark below —
                # degrade to the pre-fix literal text.
                reason = "ticker stopped for the night at 23:31 IST"
            _ticker_calendar_mark(
                today, connected=False, idle=True, reason=reason,
            )
        except Exception as _mark_exc:
            logger.warning(
                f"Background: ticker-calendar stop mark failed: {_mark_exc}"
            )


def _snapshot_restart_ticker() -> None:
    """Restart the KiteTicker at 08:00 IST with the freshly-rotated daily token.

    ``_task_holiday_refresh`` refreshes tokens at 05:30; this restart fires
    well after that so the new ``access_token`` is already in place.
    Under ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker is a ``MmapTickReader``
    with no ``restart`` method — instead of skipping, this actively
    self-heals the local poll task via ``check_and_heal()``. This is a
    second, belt-and-suspenders layer on top of the continuous
    ``_task_ticker_watchdog`` supervision (which already calls
    ``check_and_heal()`` every 30s in conn-service mode) — cheap and
    idempotent, so running it here too costs nothing.

    Defensive ``set_loop()`` call (2026-10-24) — the calendar-gated
    connect (see "Calendar-gated ticker connect" above) can make THIS
    the very first interaction with the ticker singleton for a process
    that booted on a confirmed-closed day: ``_start_kite_ticker()``
    (app.py) — the one call site that normally wires the running loop
    at startup via ``get_ticker().set_loop(...)`` — is skipped entirely
    on such a day. Both ``TickerManager.restart()`` and
    ``MmapTickReader.check_and_heal()``/``start()`` rely on an earlier
    ``set_loop()`` call to wire ``BroadcastBus._loop``; without it,
    ``publish_many()`` silently drops every tick forever
    (``if not self._loop: return``) — the exact "LTP froze while Chg%
    moved" bug class documented in CLAUDE.md's "Conn-service tick
    forwarder killed nightly" entry, reachable here via a NEW path.
    Idempotent on both ticker classes — safe to call every time.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        from backend.brokers.connections import Connections

        _ticker_obj = get_ticker()
        try:
            import asyncio as _asyncio
            _ticker_obj.set_loop(_asyncio.get_running_loop())
        except Exception as _loop_exc:
            logger.warning(
                "Background: defensive ticker set_loop() failed: %s", _loop_exc,
            )
        if is_cutover_on():
            from backend.shared.helpers.utils import is_engine_idle
            if is_engine_idle():
                logger.debug(
                    "Background: 08:00 restart — skipped check_and_heal "
                    "(engine idle, conn-service mode)"
                )
                return
            _ticker_obj.check_and_heal()
            return
        _conn_map = Connections().conn
        _api_key = _access_token = _restart_account = ""
        for _acct, _conn in _conn_map.items():
            if hasattr(_conn, "kite") and getattr(_conn.kite, "access_token", None):
                _api_key         = _conn.kite.api_key
                _access_token    = _conn.kite.access_token
                _restart_account = _acct
                break
        if _api_key and _access_token:
            _ticker_obj.restart(_api_key, _access_token, _restart_account)
        else:
            logger.warning(
                "Background: 08:00 restart — no live Kite credentials found; "
                "ticker restart skipped"
            )
    except Exception as _restart_exc:
        logger.warning(f"Background: ticker restart failed: {_restart_exc}")


async def _build_settlement_map() -> "dict[tuple[str, str], float]":
    """Fetch broker holdings+positions and return (account, symbol) → prev_close map.

    Used at 08:00 IST to supply settlement prices to fix_daily_book_prev_close.
    Errors from either fetch are logged and skipped; an empty dict is safe (function falls back).
    """
    settlement_map: dict[tuple[str, str], float] = {}

    def _extract(df, update: bool) -> None:
        if df.empty:
            return
        if not {"account", "tradingsymbol", "prev_close"}.issubset(df.columns):
            return
        for row in df.itertuples(index=False):
            acct = str(getattr(row, "account", "") or "")
            sym  = str(getattr(row, "tradingsymbol", "") or "")
            cp   = float(getattr(row, "prev_close", 0) or 0)
            if acct and sym and cp > 0:
                if update:
                    settlement_map[(acct, sym)] = cp
                else:
                    settlement_map.setdefault((acct, sym), cp)

    try:
        (df_h, df_p) = await asyncio.wait_for(_run(_fetch_settlement_closes), timeout=30)
        _extract(df_h, update=True)
        _extract(df_p, update=False)
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] settlement_closes fetch failed: %s", exc)

    return settlement_map


async def _pcf_marker_date() -> "date | None":
    """DB-backed 'did today's prev-close-fix already run' marker.

    Shared by `_sg_recover_close_reset` (startup SessionGuard) and
    `_ds_tick_prev_close_fix` (the main `_task_daily_snapshot` loop's own
    30s tick) so whichever runs first on a given IST calendar day blocks
    the other from re-running later that same day — fixing a confirmed
    live bug: `_sg_recover_close_reset` previously ran unconditionally on
    every restart with `now_t >= 08:00` (no "already ran" check, no upper
    bound), and `fix_daily_book_prev_close`'s settlement-map UPDATE
    unconditionally sets `prev_close = ltp = close_price` for every
    today-dated holdings/positions row — so ANY restart after 08:00
    silently stomped `daily_book.ltp` back to the morning's settlement
    reference price, erasing that day's price movement. The loop's own
    local sentinel (`_prev_close_fix_done`, reset to `None` on every
    restart) could ALSO independently double-fire this same fix via the
    other call site — a single shared DB marker, consulted by both, is
    required; fixing only one leaves the double-fire possible via the
    other."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.prev_close_fix_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _pcf_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.prev_close_fix_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date fix_daily_book_prev_close's 08:00 new-session "
            "transition ran. Restart-safety marker consulted by both "
            "_sg_recover_close_reset and _ds_tick_prev_close_fix so a "
            "restart after 08:00 never re-runs (and re-stomps "
            "daily_book.ltp) for a day that already completed."
        ),
    )


async def _pcf_eod_already_fired_today(today: date) -> bool:
    """True when EITHER exchange's EOD close snapshot (NON-MCX ~15:45 IST,
    MCX ~23:45 IST) has already fired for *today*'s trading session.

    Restart-safety fix (2026-10-20, follow-up to the task_markers.*
    double-fire fix above): the marker above only ever protected against
    the morning transition RE-running once it had already succeeded —
    it did nothing for the opposite failure mode. If the 08:00 run is
    genuinely MISSED that day (server down through 08:00, or the job
    fails before the marker gets set) and the process restarts LATE —
    specifically AFTER that same day's own EOD snapshot has already
    fired — the catch-up path would still see "marker not set" and run
    `fix_daily_book_prev_close`'s settlement-map UPDATE, which sets
    `ltp = prev_close = close_price` UNCONDITIONALLY for every
    today-dated row. That stomps the EOD snapshot's already-correct,
    later `ltp` back down to the morning's settlement reference price —
    the same class of corruption this whole marker mechanism exists to
    prevent, just reached via a missed-then-late-catchup path instead of
    a duplicate-rerun path.

    Reuses `_snapshot_fired_today` — the SAME DB-backed-at-startup
    sentinel `_preload_snapshot_sentinels()` seeds and `a3a88aac` made
    session-boundary-aware — rather than adding a new signal. Checks
    BOTH gates: once EITHER has posted its EOD snapshot for today, the
    morning transition's entire reason to exist (seed a placeholder
    `ltp`/`prev_close` baseline before intraday polling begins) is moot
    for the whole row set it would touch — the UPDATE has no exchange
    scoping of its own, so a partial skip isn't meaningfully safer than
    skipping entirely.

    Sentinel-coverage gap (closed here): `_preload_snapshot_sentinels()`
    seeds `_snapshot_fired_today` only from `kind = 'positions'` rows,
    but `fix_daily_book_prev_close`'s UPDATE rewrites
    `kind IN ('holdings', 'positions')`. On a day where no account ever
    writes a `positions` row (holdings-only accounts, or every account's
    positions came back confirmed-empty via the `positions_empty`
    marker), the in-memory sentinel would never get seeded even though a
    genuine today-dated HOLDINGS EOD row exists — a late restart would
    then still stomp that holdings `ltp`. Falls back to a direct
    existence check against the UPDATE's own actual target set
    (`date = today AND kind IN ('holdings', 'positions')`) whenever the
    sentinel check alone comes back False, so this can never be fooled
    by the sentinel's narrower seeding source.
    """
    if (
        _snapshot_fired_today.get("NON-MCX") == today
        or _snapshot_fired_today.get("MCX") == today
    ):
        return True
    try:
        from backend.api.database import async_session
        from sqlalchemy import text as _sql
        async with async_session() as session:
            result = await session.execute(_sql(
                "SELECT 1 FROM daily_book "
                "WHERE date = :today AND kind IN ('holdings', 'positions') "
                "LIMIT 1"
            ), {"today": today})
            return result.first() is not None
    except Exception as e:
        logger.warning(
            "_pcf_eod_already_fired_today: fallback existence check "
            "failed — degrading to the pre-this-fix default (treat as "
            "not-yet-fired, let the caller proceed): %s", e,
        )
        return False


async def _sg_recover_close_reset(now: datetime, now_t: dtime) -> None:
    """a. CloseReset: prev_close new-session transition at ≥ 08:00 IST."""
    if now_t < dtime(8, 0):
        return
    today = now.date()
    if await _pcf_marker_date() == today:
        logger.info("SessionGuard: CloseReset already ran today — skip (restart-safe)")
        return
    if await _pcf_eod_already_fired_today(today):
        logger.warning(
            "SessionGuard: CloseReset SKIPPED — today's EOD snapshot "
            "already fired; the 08:00 morning transition was missed and "
            "running it now would stomp the fresher EOD ltp back to the "
            "morning settlement price. Marking done without running."
        )
        await _pcf_mark_done(today)
        return
    logger.info("SessionGuard: running CloseReset (prev_close transition)")
    _settlement_map = await _build_settlement_map()
    await fix_daily_book_prev_close(now, settlement_map=_settlement_map or None)
    await _pcf_mark_done(today)


async def _sg_recover_nonmcx_close(now_t: dtime, today: date) -> None:
    """b. NonMcxClose: non-MCX unsub at ≥ NON-MCX close_time + 1 min."""
    global _unsub_nonmcx_done_global
    from backend.api.helpers.exchange_clock import _effective_gate_rows
    rows = _effective_gate_rows("NON-MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    if now_t < thresh:
        return
    logger.info("SessionGuard: running NonMcxClose (non-MCX unsub)")
    await _snapshot_unsub_nonmcx()
    _unsub_nonmcx_done_global = today


async def _sg_recover_nonmcx_snapshot(non_mcx_rows: list, now_t: dtime, today: date) -> None:
    """c. NonMcxSnapshot: NON-MCX EOD daily_book write."""
    if not non_mcx_rows:
        return
    from backend.api.helpers.exchange_clock import _effective_snapshot_time
    snap_t = _effective_snapshot_time(non_mcx_rows[0])
    if snap_t is None or now_t < snap_t:
        return
    if _snapshot_fired_today.get("NON-MCX") == today:
        return
    logger.info("SessionGuard: running NonMcxSnapshot (NON-MCX EOD write)")
    await _snapshot_fire("nse", market_open=False)
    _snapshot_fired_today["NON-MCX"] = today


def _sg_recover_mcx_close(now_t: dtime, today: date) -> None:
    """d. McxClose: full ticker stop at ≥ MCX close_time + 1 min."""
    global _ticker_stop_done_global
    from backend.api.helpers.exchange_clock import _effective_gate_rows
    rows = _effective_gate_rows("MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    stop_t = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    # 00:30 IST crosses midnight — for times in [00:00, 02:00) treat as post-midnight.
    is_post_midnight = now_t < dtime(2, 0)
    stop_date = today - timedelta(days=1) if is_post_midnight else today
    if not (is_post_midnight or now_t >= stop_t):
        return
    if _ticker_stop_done_global == stop_date:
        return
    logger.info("SessionGuard: running McxClose (ticker stop)")
    _snapshot_stop_ticker()
    _ticker_stop_done_global = stop_date


async def _sg_recover_mcx_snapshot(mcx_rows: list, now: datetime, today: date) -> None:
    """e. McxSnapshot: MCX EOD daily_book write.

    `today` here is `sess_today` (session_date_of(now)) per the caller —
    see `_session_guard()`'s own comment on why this one sentinel check
    needs the session-aware date while sibling McxClose/NonMcxClose keep
    using bare calendar `today`.

    2026-11-21 fix — `now` is now the FULL real datetime (was previously
    just its bare `.time()`). MCX's winter non-agri close (23:55 IST)
    derives a close-snapshot trigger (`close_time + 15 min`) that wraps
    to 00:10 THE NEXT CALENDAR DAY. The old bare-time heuristic
    (`now_t >= snap_t or now_t < dtime(2, 0)`) could not represent that:
    `now_t >= time(0, 10)` is true at almost ANY time of day (e.g.
    10:00 AM), so a server restart at any point during the winter window
    — not just shortly after the real close — would wrongly fire a
    mid-session "EOD" write. Confirmed empirically before this fix.

    Resolved via `_anchor_snapshot_datetime(today, mcx_rows[0])` —
    anchored to the SESSION's own date (`today`/`sess_today`), rolling
    forward one day only when the derivation itself crosses midnight —
    compared against the real absolute `now`.

    An UPPER bound is also enforced:
    `[anchor_dt, datetime.combine(today + 1 day, time(2, 0)))`. The old
    heuristic's `now_t < dtime(2, 0)` term was not only a carve-out for
    a normal post-midnight restart — paired with the `now_t >= snap_t`
    term, it bounded the WHOLE catch-up window to end at 02:00 the day
    after the session (e.g. a restart several days later must NOT
    retroactively fire a now-ancient EOD write). A bare `now >=
    anchor_dt` with no upper bound would silently widen that window to
    UNBOUNDED — e.g. a Tuesday 05:00 restart recovering Monday's
    never-fired sentinel would wrongly fire, something the old code
    never did. The upper bound reproduces the old window exactly for a
    non-wrapping close (`[D 23:45, D+1 02:00)`) and extends it correctly
    for a wrapping one (`[D+1 00:10, D+1 02:00)`), since both share the
    identical `today + 1 day, 02:00` ceiling.
    """
    if not mcx_rows:
        return
    from backend.api.helpers.exchange_clock import _anchor_snapshot_datetime
    anchor_dt = _anchor_snapshot_datetime(today, mcx_rows[0])
    if anchor_dt is None:
        return
    catchup_deadline = datetime.combine(
        today + timedelta(days=1), dtime(2, 0), tzinfo=now.tzinfo,
    )
    in_window = anchor_dt <= now < catchup_deadline
    if not in_window or _snapshot_fired_today.get("MCX") == today:
        return
    logger.info("SessionGuard: running McxSnapshot (MCX EOD write)")
    # 2026-11-23 fix — only mark the sentinel on a clean run (see
    # _snapshot_fire's own docstring). SessionGuard itself only runs once
    # per process start, so this doesn't add a retry loop here directly —
    # but it keeps this sentinel's meaning consistent with
    # _snapshot_probe_nse_mcx's, and a later restart (e.g. the next
    # deploy) will correctly retry a day that never cleanly succeeded
    # instead of silently treating it as done.
    if await _snapshot_fire("mcx", market_open=False):
        _snapshot_fired_today["MCX"] = today


async def _sg_recover_ticker_connect(now_t: dtime, today: date) -> None:
    """f. TickerConnect: cold-start catch-up (2026-10-24, Part 2 item 4) —
    a server starting after 08:00 IST on a calendar-confirmed-open day
    connects the KiteTicker immediately rather than waiting for the next
    in-window 30s tick. Backstop only — `_start_kite_ticker()` (app.py,
    runs earlier in the on_startup chain, any time of day) already
    performs the same calendar-gated connect using the sparkline
    broker's own credential-resolution path; this step re-tries via
    `_snapshot_restart_ticker()`'s DIFFERENT credential path
    (`Connections().conn`, the first live Kite account found) when that
    one deferred (e.g. the sparkline account's token wasn't ready yet).
    `_ticker_restart_done_global` is checked (cheap, no DB) before any
    of this runs, so a successful `_start_kite_ticker()` connect makes
    this step an instant no-op.

    Window upper bound is `_ticker_window_end(today)` (2026-11 DST fix)
    — 23:30 for most of the year, 23:55 during the US-winter non-agri
    window — same resolver `get_ticker_calendar_status()` and
    `_ds_tick_ticker_restart()` already use, so this backstop never
    disagrees with either of them about when the connect window ends.
    """
    if not (dtime(8, 0) <= now_t < _ticker_window_end(today)):
        return
    if _ticker_restart_done_global == today:
        return
    await _ticker_calendar_decide_and_act(
        today, _snapshot_restart_ticker,
        label="SessionGuard cold-start catch-up", throttle=False,
    )


async def _session_guard() -> None:
    """Run at server startup to recover timed events missed during downtime.

    Works without DB persistence — all event functions are idempotent via
    the broker REST API (Kite returns correct settled prices regardless of
    how many times called). Recovers up to five events in time order:

      a. CloseReset     (≥ 08:00 IST) — prev_close new-session transition
      b. NonMcxClose    (≥ NON-MCX close_time) — gate flip + non-MCX unsub
      c. NonMcxSnapshot (≥ NON-MCX effective snapshot_time) — EOD daily_book write
      d. McxClose       (≥ MCX close_time) — gate flip + ticker stop
      e. McxSnapshot    (≥ MCX effective snapshot_time) — EOD daily_book write

    After recovery, checks if today is a market day. If not, returns early.
    If it is, future timed events are left to the _task_daily_snapshot main
    loop (already handles scheduling via exchange_clock + dedup sentinels).

    Module-scope sentinels (_unsub_nonmcx_done_global, _ticker_stop_done_global)
    are seeded here so the main loop does not double-fire events already
    handled during startup.
    """
    from backend.api.helpers.exchange_clock import (
        _is_market_day_today,
        _effective_gate_rows,
    )
    from backend.shared.helpers.date_time_utils import timestamp_indian

    now = timestamp_indian()
    now_t = now.time()
    today = now.date()
    # Session-boundary-aware date (2026-10-20 fix) — ONLY for the
    # _snapshot_fired_today sentinel checks (NonMcxSnapshot / McxSnapshot
    # below). A restart between 00:00 and 08:00 IST is still inside the
    # PRIOR trading session; comparing against bare calendar `today` here
    # would fail to recognise an already-settled EOD row from that prior
    # session and re-fire onto it. Every OTHER recovery step above/below
    # intentionally keeps using bare `today` — they key off different,
    # unrelated sentinels (_unsub_nonmcx_done_global / _ticker_stop_done_global)
    # that already implement their own post-midnight stop_date adjustment.
    from backend.api.algo.expiry_freeze import session_date_of
    sess_today = session_date_of(now)

    logger.info("SessionGuard: startup recovery — %s IST", now_t.strftime("%H:%M"))

    non_mcx_rows = _effective_gate_rows("NON-MCX")
    mcx_rows = _effective_gate_rows("MCX")

    # ── a. CloseReset ──────────────────────────────────────────────────────────
    try:
        await _sg_recover_close_reset(now, now_t)
    except Exception as _exc:
        logger.warning("SessionGuard: CloseReset failed — %s", _exc)

    # ── b. NonMcxClose ─────────────────────────────────────────────────────────
    try:
        await _sg_recover_nonmcx_close(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: NonMcxClose failed — %s", _exc)

    # ── c. NonMcxSnapshot ──────────────────────────────────────────────────────
    try:
        await _sg_recover_nonmcx_snapshot(non_mcx_rows, now_t, sess_today)
    except Exception as _exc:
        logger.warning("SessionGuard: NonMcxSnapshot failed — %s", _exc)

    # ── d. McxClose ────────────────────────────────────────────────────────────
    try:
        _sg_recover_mcx_close(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: McxClose failed — %s", _exc)

    # ── e. McxSnapshot ─────────────────────────────────────────────────────────
    try:
        await _sg_recover_mcx_snapshot(mcx_rows, now, sess_today)
    except Exception as _exc:
        logger.warning("SessionGuard: McxSnapshot failed — %s", _exc)

    # ── f. TickerConnect ───────────────────────────────────────────────────────
    try:
        await _sg_recover_ticker_connect(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: TickerConnect failed — %s", _exc)

    # ── market-day check ───────────────────────────────────────────────────────
    if not _is_market_day_today():
        logger.info("SessionGuard: not a trading day today — no future events scheduled")
        return

    logger.info("SessionGuard: trading day confirmed — future timed events handled by main loop")


def _mcx_eod_close_boundary_ist(sess_date: date) -> "datetime | None":
    """Resolve the absolute IST instant of MCX's real close for the
    trading SESSION dated *sess_date* (never bare today-anchored, unlike
    `_ticker_window_end`'s DB branch — a restart recovering a PRIOR
    session, e.g. at 03:00 IST, must resolve THAT session's own close,
    not today's).

    Prefers the session-date-aware DB resolver
    (`exchange_clock._effective_gate_rows_for_date("MCX", sess_date)`,
    the same mechanism line 4512's `_ds_tick_expiry_devolve_backfill`
    already uses for a session-anchored lookup), falling back to the
    DST-aware `mcx_non_agri_close_time(sess_date)` zoneinfo computation
    (no DB round-trip) when no row governs that date yet. Returns `None`
    only when BOTH paths fail — callers must treat `None` as "boundary
    unknown", never as "boundary is now", and must fail back to their
    own pre-existing (broader) condition rather than silently losing
    sentinel coverage.
    """
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
    try:
        rows = exchange_clock._effective_gate_rows_for_date("MCX", sess_date)
        for row in rows:
            if row.close_time is not None:
                return datetime.combine(sess_date, row.close_time, tzinfo=INDIAN_TIMEZONE)
    except Exception:
        pass
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        close_t = mcx_non_agri_close_time(sess_date)
        return datetime.combine(sess_date, close_t, tzinfo=INDIAN_TIMEZONE)
    except Exception:
        return None


async def _preload_snapshot_sentinels() -> None:
    """Restore _snapshot_fired_today from daily_book on startup.

    If today's EOD snapshots already exist (written by a prior process run),
    seed the sentinels so SessionGuard skips re-firing them and overwriting
    correct EOD data with stale BHAV values (close_price=0 before 08:00 IST).

    Session-boundary-aware window (2026-10-20 fix, amends the original
    bare-calendar-midnight version) — uses the SAME `session_date_of()`
    08:00 IST boundary convention `snapshot_daily_book`'s own target_date
    default now uses (D1a). A restart between 00:00 and 08:00 IST is
    still inside the PRIOR trading session's window (e.g. MCX's own EOD
    write landed ~23:45 the prior calendar day) — the bare-midnight window
    this replaces would miss that row entirely, leaving the sentinel
    unseeded and letting `_ds_startup_snapshot` / `_sg_recover_mcx_snapshot`
    / `_sg_recover_nonmcx_snapshot` re-fire onto the ALREADY-correct,
    already-settled row, clobbering its `settled` payload flag and `ltp`.

    `has_non_mcx` also counts any `kind='holdings'` row in the window
    (2026-11-05 live-incident fix). NSE/equity is normally carried as
    `holdings`, not intraday `positions` — on a day where every account's
    open `positions` rows happen to be MCX-only, the original query (which
    only ever looked at `kind='positions'`) could never see the real
    15:45 IST NON-MCX settlement write at all. The NON-MCX sentinel then
    stayed unseeded forever that day, so `_ds_startup_snapshot`'s `and`
    gate below never found both sentinels set and fell through to a REAL
    live broker fetch on every single restart between 00:00-08:00 IST —
    writing a fresh `daily_book` batch stamped with the restart's own
    wall-clock `captured_at`, which then outranks (via `MAX(captured_at)`
    per account) the correct frozen overnight settlement row everywhere
    positions/holdings are served. Live-confirmed 2026-11-05: a
    `ramboq_api` restart at 06:41 IST (well inside the 23:31→08:00 closed
    window) re-fired this exact fallback, momentarily serving a
    live-fetched batch instead of the snapshot. Holdings are never MCX,
    so this added signal cannot ever contaminate `has_mcx`.

    P1-A fix (2026-11-29 audit): `has_mcx` used to be satisfied by ANY
    `kind='positions' AND exchange='MCX'` row in the session window —
    including an ordinary mid-session intraday write, not just a real
    EOD close write. A restart landing anywhere between MCX close and
    next-session 08:00 IST would then wrongly seed the MCX sentinel from
    that earlier intraday row, causing every downstream recovery path
    that trusts this sentinel (the probe dedup guard, SessionGuard's
    `_sg_recover_mcx_snapshot`, and `_ds_startup_snapshot`'s own `and`
    gate) to believe the real EOD write already happened — even when the
    actual `<exch>:close`/`close_settled` lifecycle write never
    completed (e.g. the process was killed mid-close-handler, or the
    close transition was never observed across the restart at all).
    `has_mcx` now additionally requires `ltp > 0 AND captured_at >=`
    that SESSION's own resolved MCX close instant (`_mcx_eod_close_boundary_ist`,
    DST-aware via the same `exchange_schedule`/`mcx_non_agri_close_time`
    chain the ticker-stop/idle-badge resolvers already use — never a
    hardcoded time) — a row satisfying that can only be a close-or-later
    write, never an ordinary intraday one. When the boundary itself can't
    be resolved (cold cache, no DB row yet), this fails back to the PRIOR
    (broad) `has_mcx` condition rather than skipping the sentinel
    outright — a non-fatal startup preload must never regress existing
    MCX-sentinel coverage just because a DST-resolver dependency isn't
    warm yet.
    """
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.database import async_session
    from sqlalchemy import text as _sql
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from datetime import timedelta

    now = timestamp_indian()
    sess_date = session_date_of(now)
    session_start = now.replace(
        year=sess_date.year, month=sess_date.month, day=sess_date.day,
        hour=8, minute=0, second=0, microsecond=0,
    )
    session_end = session_start + timedelta(days=1)
    mcx_close_boundary = _mcx_eod_close_boundary_ist(sess_date)
    try:
        async with async_session() as session:
            if mcx_close_boundary is not None:
                mcx_condition = (
                    "kind = 'positions' AND exchange = 'MCX' "
                    "AND ltp > 0 AND captured_at >= :mcx_close_boundary"
                )
                params = {
                    "session_start": session_start, "session_end": session_end,
                    "mcx_close_boundary": mcx_close_boundary,
                }
            else:
                # Cold DST-resolver dependency — fall back to the prior
                # (broad) condition rather than regressing coverage.
                mcx_condition = "kind = 'positions' AND exchange = 'MCX'"
                params = {"session_start": session_start, "session_end": session_end}
            result = await session.execute(_sql(f"""
                SELECT
                  bool_or(
                    kind = 'holdings'
                    OR (kind = 'positions' AND exchange != 'MCX')
                  ) AS has_non_mcx,
                  bool_or({mcx_condition}) AS has_mcx
                FROM daily_book
                WHERE captured_at >= :session_start
                  AND captured_at <  :session_end
            """).bindparams(**params))
            row = result.one_or_none()
        if row:
            if row.has_non_mcx:
                _snapshot_fired_today["NON-MCX"] = sess_date
            if row.has_mcx:
                _snapshot_fired_today["MCX"] = sess_date
            logger.info("[STARTUP] snapshot sentinels restored from daily_book: %s", _snapshot_fired_today)
    except Exception as exc:
        logger.warning("[STARTUP] sentinel restore failed (non-fatal): %s", exc)


async def _ds_startup_snapshot(now_ist: datetime) -> None:
    """Fire startup EOD snapshot when markets are closed; skip if open or weekend/holiday.

    Caller MUST NOT return after this — fall through to the while loop so
    _supervised's tight-loop invariant is satisfied (park, don't return).
    """
    today_d = now_ist.date()
    nse_open = exchange_clock.is_exchange_open("NSE")
    mcx_open = exchange_clock.is_exchange_open("MCX")
    if today_d.weekday() >= 5:
        # Weekend (Saturday=5, Sunday=6): the prior trading day's EOD snapshot
        # already lives in daily_book. Writing today's date rows with stale prices
        # (LTP ≈ prior close, day_pnl ≈ 0) displaces the EOD rows in latest_batch
        # (positions route uses MAX(captured_at)), making Day P&L = 0 all weekend.
        # Muhurrat Saturdays have a date-specific override row in exchange_schedule
        # (open_time != None), so is_trading_day_today() correctly returns True
        # for those; fire the snapshot for Muhurrat, skip otherwise.
        if not is_trading_day_today():
            logger.info(
                "Background: skipping startup snapshot — weekend "
                "(existing EOD data serves closed-hours Pulse correctly)"
            )
            return  # fall-through handled by caller (no return in _task_daily_snapshot)
    elif not is_trading_day_today():
        # Non-weekend non-trading day (public holiday, exchange-closed day):
        # same reasoning — existing EOD snapshot serves correctly.
        logger.info(
            "Background: skipping startup snapshot — non-trading day "
            "(existing EOD data serves closed-hours Pulse correctly)"
        )
        return  # fall-through handled by caller
    elif nse_open or mcx_open:
        logger.info(
            "Background: skipping startup daily snapshot — markets open "
            "(NSE=%s, MCX=%s). Settlement passes still fire.", nse_open, mcx_open
        )
        return
    # Skip if both EOD snapshots were already written today.
    # _preload_snapshot_sentinels() runs before _session_guard() in on_startup
    # and seeds _snapshot_fired_today from daily_book, so this check is
    # DB-backed even after a process restart. Overwriting correct EOD data
    # with a midnight broker fetch would displace it in MAX(captured_at) —
    # Kite's BHAV close_price=0 before 08:00 makes day_pnl = ltp - 0 = ltp (wrong).
    #
    # Session-boundary-aware comparison (2026-10-20 fix) — this sentinel is
    # seeded by `_preload_snapshot_sentinels()` using the SAME `session_date_of()`
    # convention (D1a); comparing against bare `today_d` here would never
    # match for a restart between 00:00-08:00 IST recovering the PRIOR
    # session's already-settled EOD row, causing this startup snapshot to
    # re-fire onto it (with `settled=False`, clobbering the settled flag).
    from backend.api.algo.expiry_freeze import session_date_of
    sess_date = session_date_of(now_ist)
    if _snapshot_fired_today.get("NON-MCX") == sess_date and _snapshot_fired_today.get("MCX") == sess_date:
        logger.info(
            "Background: skipping startup snapshot — EOD snapshots already written today "
            "(existing EOD data serves closed-hours positions correctly)"
        )
        return
    # market_open=False: holiday or off-hours restart — force EOD mode so
    # _is_exchange_open_at's time-of-day check (which has no holiday
    # awareness) cannot suppress ltp capture for Dhan accounts.
    await _snapshot_fire("startup", market_open=False)


async def _ds_tick_prev_close_fix(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per day at session open: update prev_close to new-session baseline.

    done_ref is a mutable [Optional[date]] box so the helper can update the
    sentinel without needing to return a value.

    Also consults the shared DB-backed `_pcf_marker_date()` marker (see its
    docstring) — `_sg_recover_close_reset` (SessionGuard, startup-only) and
    this tick (every 30s, all day) both gate on the SAME marker so whichever
    runs first on a given IST day blocks the other for the rest of that day.
    """
    # Window is dynamic: [nse_open_time, ∞). Falls back to the hardcoded
    # 08:00 window when exchange_clock has no open time cached.
    open_t = exchange_clock.get_nse_open_time()
    if open_t is None or now.time() < open_t or done_ref[0] == today:
        return
    if await _pcf_marker_date() == today:
        # Already run today via the other call site (SessionGuard at
        # startup, or an earlier tick before a mid-day restart) — just
        # seed the local sentinel so this tick stops re-checking the DB.
        done_ref[0] = today
        return
    if await _pcf_eod_already_fired_today(today):
        # 08:00 was missed entirely and this tick landed AFTER today's own
        # EOD snapshot already fired — running the morning transition now
        # would stomp the fresher EOD ltp back to the morning settlement
        # price. See _pcf_eod_already_fired_today's docstring.
        logger.warning(
            "Background: prev_close new-session transition SKIPPED — "
            "today's EOD snapshot already fired (08:00 run was missed)."
        )
        await _pcf_mark_done(today)
        done_ref[0] = today
        return
    logger.info("Background: %s IST — daily prev_close new-session transition",
                open_t.strftime("%H:%M"))
    _settlement_map = await _build_settlement_map()
    await fix_daily_book_prev_close(now, settlement_map=_settlement_map or None)
    await _pcf_mark_done(today)
    done_ref[0] = today


async def _ds_tick_nonmcx_unsub(now: datetime, today: date) -> None:
    """Unsubscribe non-MCX tokens once per day at NON-MCX close + 1 min.

    Scheduled 1 minute after NON-MCX close_time (default 15:30 → 15:31).
    Derived from exchange_schedule so date-specific overrides shift the
    time automatically. Seeded by _session_guard at startup so a restart
    after the window does not re-fire.
    """
    global _unsub_nonmcx_done_global
    rows = exchange_clock._effective_gate_rows("NON-MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None or _unsub_nonmcx_done_global == today:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    if now.time() < thresh:
        return
    logger.info(
        "Background: %s IST — unsubscribing non-MCX tokens",
        thresh.strftime("%H:%M"),
    )
    await _snapshot_unsub_nonmcx()
    _unsub_nonmcx_done_global = today


def _ticker_window_end(today: date) -> dtime:
    """Resolve the upper bound of the ticker's daily connectivity window
    for `today` — the moment MCX's real non-agri close makes a further
    connect/restart pointless for the day.

    Prefers the SAME DB-backed source `_ds_tick_mcx_stop()` already uses
    to decide when to actually tear the WebSocket down
    (`exchange_clock._effective_gate_rows("MCX")[0].close_time`), so the
    restart tick / idle badge and the real stop trigger can never
    silently disagree — e.g. the `exchange_schedule` DST sync hasn't run
    yet for `today` while the computed value already reflects it, or a
    date-specific override row exists. Falls back to
    `mcx_non_agri_close_time(today)` (computed directly via `zoneinfo`,
    no DB round-trip) when the cache is empty, no row governs `today`
    (a plain weekend/holiday with no override row), or the governing
    row is a holiday override (`close_time=None`) — covers cold start
    (before the daily sync has ever populated the DB row) and tests
    that never warm the `exchange_clock` cache.

    DST season (US DST active, roughly March-November) resolves to the
    unchanged 23:30 either way, so this is a no-op for most of the year
    — only the winter window (23:55) changes behaviour. See CLAUDE.md's
    "MCX DST-aware non-agri close time" entry.
    """
    try:
        rows = exchange_clock._effective_gate_rows("MCX")
        if rows and rows[0].close_time is not None:
            return rows[0].close_time
    except Exception:
        pass
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        return mcx_non_agri_close_time(today)
    except Exception:
        # Last-resort fail-safe — never let a resolver hiccup (bad
        # import, zoneinfo failure) crash the background tick loop.
        # Matches the pre-fix literal, so a resolver failure degrades
        # to the old (non-DST-aware) behaviour rather than raising.
        return dtime(23, 30)


def _ds_tick_mcx_stop(now: datetime, today: date) -> None:
    """Stop KiteTicker once per day at MCX close + 1 min.

    Scheduled 1 minute after MCX close_time (default 23:30 → 23:31).
    MCX settles around 23:30; stopping 1 min later captures final ticks
    before WebSocket teardown. Post-midnight guard [00:00, 02:00) handles
    the date-rollover case where now_t < MCX close_t but the event is past.
    """
    global _ticker_stop_done_global
    rows = exchange_clock._effective_gate_rows("MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    is_post_midnight = now.time() < dtime(2, 0)
    stop_date = today - timedelta(days=1) if is_post_midnight else today
    if _ticker_stop_done_global == stop_date or not (is_post_midnight or now.time() >= thresh):
        return
    logger.info(
        "Background: %s IST — stopping KiteTicker (post-MCX-settlement)",
        thresh.strftime("%H:%M"),
    )
    _snapshot_stop_ticker()
    _ticker_stop_done_global = stop_date


# ---------------------------------------------------------------------------
# Expiry-devolvement delayed backfill (2026-11-28 live incident) — see
# `daily_snapshot.py:run_expiry_devolve_backfill()`'s own module comment
# for the full incident this exists to catch (an ITM MCX option
# devolving into a future at the broker a few minutes AFTER the main
# EOD close-snapshot already ran, leaving that future's first
# daily_book row missing for the whole next session).
# ---------------------------------------------------------------------------

async def _edb_marker_date() -> "date | None":
    """DB-backed 'did today's expiry-devolve backfill already run'
    marker — same restart-safety pattern as `_pcf_marker_date()` /
    `_msr_marker_date()` above. `done_ref` alone is an in-memory
    `[None]` box reset to `None` on every process restart; without this
    marker, a deploy landing inside the ~30-min-after-MCX-close firing
    window would re-run the backfill scan (and, if the on-disk gap
    somehow reappeared, re-send the alert) every time."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.expiry_devolve_backfill_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _edb_mark_done(fire_date: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.expiry_devolve_backfill_date", fire_date.isoformat(),
        category="task_markers",
        description=(
            "Last IST trading-session date the ~30-min-after-MCX-close "
            "expiry-devolvement daily_book backfill ran. Restart-safety "
            "marker so a process restart inside the firing window never "
            "re-runs the scan for a session that already completed."
        ),
    )


async def _ds_tick_expiry_devolve_backfill(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per day, ~30 minutes after MCX close: delayed re-check
    for an MCX option-devolvement daily_book gap the main EOD snapshot
    missed because the broker hadn't finished processing the
    devolvement yet. See `daily_snapshot.py:run_expiry_devolve_backfill`
    for the real work; this is scheduling only.

    Threshold math is deliberately NOT a bare `.time()` compare like
    `_ds_tick_mcx_stop`'s own +1-minute offset immediately above — MCX
    closes between 23:00 and 23:59 IST, so close_time + 30 minutes
    RELIABLY crosses the IST midnight boundary (unlike a +1-minute
    offset, which never does). Comparing bare times across that
    boundary is the exact "winter wrap" bug class documented in
    CLAUDE.md's "MCX DST-aware non-agri close time" entry — a 23:55
    `now` would read as ">= thresh" against a wrapped `00:00` bare time,
    firing 5 hours early. Anchoring the threshold to a full datetime on
    the SESSION's own calendar day and comparing full datetimes avoids
    this entirely.

    `done_ref` is a mutable `[Optional[date]]` box so the fast in-memory
    path never re-reads the DB marker once it's already fired today;
    `_edb_marker_date()` / `_edb_mark_done()` give the same guarantee
    across a process restart.

    2026-11-28 fix — `session_day` (the trading day this backfill
    belongs to) is now resolved BEFORE the gate-rows lookup, and that
    lookup calls `_effective_gate_rows_for_date("MCX", session_day)`
    instead of the bare, today-anchored `_effective_gate_rows("MCX")`.
    Since close_time + 30 minutes reliably crosses midnight (see above),
    this tick almost always runs on the CALENDAR day AFTER the session
    — e.g. a Friday MCX close is checked just after midnight on
    Saturday. The old `_effective_gate_rows("MCX")` call resolved rows
    for "today" at tick-run time (Saturday), whose Mon-Fri weekday
    filter (or a next-day MCX holiday override) returns `[]` — `close_t`
    then resolved to `None` and the function returned before the
    already-correct `is_post_midnight`/`session_day` adjustment below
    ever mattered, silently skipping the backfill for every Friday MCX
    session (or any session immediately followed by an MCX holiday).
    Same bug class as `_sg_recover_mcx_snapshot()`'s and
    `_run_nav_compute_once()`'s own midnight-wrap fixes (see CLAUDE.md's
    "`exchange_clock.py` weekday/midnight-wrap root cause" entry) —
    resolving a session's own governing rows must always use the
    SESSION's calendar date, never "now"'s real-clock date, once a
    derived post-close trigger crosses midnight.
    """
    # [00:00, 02:00) IST: `now` has already rolled past midnight, so the
    # close we're checking belongs to YESTERDAY's session (same
    # post-midnight catch-up window `_ds_tick_mcx_stop` uses, just
    # applied before building the threshold rather than after). Resolved
    # FIRST, before the gate-rows lookup below, so that lookup always
    # resolves the SESSION's own governing rows rather than "today"'s.
    is_post_midnight = now.time() < dtime(2, 0)
    session_day = today - timedelta(days=1) if is_post_midnight else today
    fire_date = session_day
    if done_ref[0] == fire_date:
        return
    rows = exchange_clock._effective_gate_rows_for_date("MCX", session_day)
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    thresh_dt = datetime.combine(session_day, close_t, tzinfo=now.tzinfo) + timedelta(minutes=30)
    if now < thresh_dt:
        return
    if await _edb_marker_date() == fire_date:
        # Already ran via an earlier tick before a mid-window restart —
        # just seed the local sentinel so this tick stops re-checking the DB.
        done_ref[0] = fire_date
        return
    # Mark BEFORE running — mirrors `_ds_tick_draft_sweep`'s own rule: a
    # mid-run exception must not retry on every subsequent 30s tick for
    # the rest of the day.
    done_ref[0] = fire_date
    try:
        from backend.api.algo.daily_snapshot import run_expiry_devolve_backfill
        await run_expiry_devolve_backfill()
    except Exception as e:
        logger.error(f"[EXPIRY-DEVOLVE-BACKFILL] tick failed: {e}")
    await _edb_mark_done(fire_date)


# ---------------------------------------------------------------------------
# Calendar-gated ticker connect (2026-10-24) — stop connecting to the
# broker WebSocket at all on a day nothing will trade, while never
# missing a genuinely open day (including a same-day special session
# discovered after the 05:30 calendar refresh). Three call sites share
# this machinery: `_start_kite_ticker()` (app.py, true process startup,
# any time of day), `_sg_recover_ticker_connect()` (SessionGuard
# cold-start catch-up), and `_ds_tick_ticker_restart()` (the main loop's
# own 08:00-23:30 tick, which also serves as the closed-day recheck
# loop). Fail-safe direction, per explicit operator instruction: any
# DB/config uncertainty during the check still connects — a wasted
# connection attempt is far cheaper than missing a real trading day.
# Only a cleanly-resolved CLOSED verdict (every configured segment
# confirms closed, no special-session override) skips the connect.
# ---------------------------------------------------------------------------

_CAL_OPEN = "open"
_CAL_CLOSED = "closed"
_CAL_UNKNOWN = "unknown"

# Throttles the closed-day DB recheck (item 5) — each recheck is a real
# `market_special_sessions` round-trip per configured segment; once
# today has been confirmed closed, re-verify every 5 min rather than
# every 30s tick for the rest of the 08:00-23:30 window.
_TICKER_RECHECK_INTERVAL_S = 300.0

# Shared in-process verdict for TODAY's ticker-connect decision.
#   date       — the IST calendar date this verdict applies to.
#   connected  — True once a connect has actually fired today.
#   idle       — True while today is CONFIRMED closed and nothing has
#                connected — surfaced by get_ticker_calendar_status()
#                as the `idle` broker-health state.
#   reason     — human-readable explanation for the current state.
#   checked_at — unix ts of the last verdict computation (throttle gate).
# Read by: ticker_connected_today() (both _task_ticker_watchdog loops —
# to skip ALL broker/connection-inspection work, not merely to no-op
# gracefully once it has) and get_ticker_calendar_status()
# (GET /api/admin/broker-health).
_TICKER_CALENDAR_STATE: dict = {
    "date": None, "connected": False, "idle": False, "reason": "", "checked_at": 0.0,
}

# Module sentinel mirroring `_ticker_stop_done_global` — set to `today`
# the moment ANY of the three connect call sites above successfully
# connects, so whichever runs first blocks the other two for the rest
# of the day.
_ticker_restart_done_global: "date | None" = None


def _ticker_calendar_mark(
    today: date, *, connected: bool, idle: bool, reason: str,
    seed_restart_sentinel: bool = True,
) -> None:
    """Record today's ticker-connect verdict.

    Setting connected=True normally ALSO seeds `_ticker_restart_done_global`
    so every other call site sees "today is done" and skips a redundant
    reconnect — this is correct for every call site except one.
    `_start_kite_ticker()` (app.py) runs at every process start, any time
    of day, including well before 08:00. If an early connect there seeded
    the sentinel unconditionally, the 08:00 fresh-token restart
    (`_ds_tick_ticker_restart`'s whole original purpose — binding the
    ticker to the token `_task_holiday_refresh` rotates at 05:30) would
    be silently skipped for the rest of the day. `seed_restart_sentinel`
    lets that one caller mark `connected=True` (so the watchdog still
    runs real checks) WITHOUT blocking the later in-window restart.
    """
    global _TICKER_CALENDAR_STATE, _ticker_restart_done_global
    _TICKER_CALENDAR_STATE = {
        "date": today, "connected": connected, "idle": idle,
        "reason": reason, "checked_at": _time.time(),
    }
    if connected and seed_restart_sentinel:
        _ticker_restart_done_global = today


def ticker_connected_today() -> bool:
    """True once today's calendar-gated ticker connect has actually
    fired. Used by `_task_ticker_watchdog` (both direct and
    conn-service-cutover loops) to skip ALL broker/connection-inspection
    work on a day with no established connection — the point is to do
    zero broker checks on a closed day, not merely to handle "nothing to
    heal" gracefully once inspected. False for any stale (not today, IST)
    or never-computed state, so a fresh process or a day whose verdict
    hasn't been decided yet defaults to running the real checks — this
    flag only ever SKIPS watchdog inspection, it never blocks the
    connect attempt itself."""
    st = _TICKER_CALENDAR_STATE
    return st.get("date") == timestamp_indian().date() and bool(st.get("connected"))


def get_ticker_calendar_status(now: "datetime | None" = None) -> dict:
    """Public accessor for `GET /api/admin/broker-health` — returns
    ``{"idle": bool, "reason": str}``.

    Two independent reasons an operator should see "idle", checked in
    this order:

    1. **Clock-window (2026-10-25 fix; DST-aware upper bound, 2026-11
       fix).** Outside [08:00, window_end) IST, the ticker is never
       expected to be connected — before today's connect window has
       started, OR after `_ds_tick_mcx_stop` has torn it down for the
       night — REGARDLESS of whether today is a trading day.
       `window_end` is resolved via `_ticker_window_end(today)` — 23:30
       for most of the year, 23:55 during the US-winter non-agri window
       (see CLAUDE.md's "MCX DST-aware non-agri close time"). Before the
       DST fix this was a hardcoded 23:30, so during the winter window
       the badge read idle for the ~25 minutes MCX genuinely still
       traded.
       `_TICKER_CALENDAR_STATE` only ever gets WRITTEN inside that same
       window (or by the CLOSED-day recheck loop, which also only runs
       inside it); nothing resets `connected`/`idle` back when the window
       ends, so without this clock check the badge fell through to each
       account's own REST auth-health state (green, since broker auth is
       genuinely fine) for the entire pre-8AM and post-market-close
       stretch of every single day — a real, operator-reported bug, not
       a cosmetic one, since this flag also underpins "treat the ticker
       as live right now" everywhere it's read.
    2. **Calendar verdict (pre-existing).** Inside the window, idle only
       when today is CONFIRMED closed (`_TICKER_CALENDAR_STATE["idle"]`,
       set by `_ticker_calendar_decide_and_act`/
       `_ticker_calendar_refresh_idle_status`) — unchanged.

    Reversing the 2026-10-24 design's own narrower stance (which
    deliberately did NOT mark idle before a trading day's connect window,
    reasoning "trading day, not yet connected" was a different state from
    "closed day, idle") — per explicit operator instruction: a stale
    `connected=True` reflecting an EARLIER successful connect that has
    since been torn down is not "connected now", and showing it as if it
    were is exactly the misleading state this flag exists to prevent.

    `now` is an injectable override (tests only) — production callers
    always use the default, which reads the real clock."""
    now = now if now is not None else timestamp_indian()
    st = _TICKER_CALENDAR_STATE
    same_day = st.get("date") == now.date()
    window_end = _ticker_window_end(now.date())
    if not (dtime(8, 0) <= now.time() < window_end):
        # Prefer the more specific calendar reason when today's own state
        # already explains it (e.g. a genuine holiday) — the generic
        # clock-window text is only the fallback, for the common case
        # (pre-8AM / post-close on an ordinary trading day) where the
        # stored reason is stale ("connected") rather than explanatory.
        if same_day and st.get("idle"):
            return {"idle": True, "reason": str(st.get("reason") or "")}
        return {
            "idle": True,
            "reason": (
                f"outside the 08:00–{window_end.strftime('%H:%M')} "
                "IST connectivity window"
            ),
        }
    if not same_day:
        return {"idle": False, "reason": ""}
    return {"idle": bool(st.get("idle")), "reason": str(st.get("reason") or "")}


async def _ticker_calendar_verdict(today: date) -> str:
    """Tri-state calendar verdict for "will any configured market
    segment trade at some point today" — the real-money-relevant gate
    for whether the KiteTicker WebSocket bothers connecting at all.

    Deliberately NOT `_segment_is_open()` / `is_market_open()`'s own
    "open right now" question — at the 08:00 decision point neither NSE
    (09:15) nor MCX (09:00) has opened its window yet, so that check
    would always read False and the ticker would never connect. This
    asks a different question: will EITHER segment trade AT ALL today.

    Reads `market_segments` directly (the same YAML block
    `_segment_is_open()`/`warm_special_sessions_cache()` use) rather than
    `_get_segments()`'s gate-shaped dicts — `_get_segments()`'s
    exchange_clock-warm branch sets `holiday_exchange` to the GATE name
    ("NON-MCX"/"MCX"), not a real exchange code, which would silently
    mis-key `fetch_holidays()`/`market_special_sessions` for the equity
    segment.

    Per segment:
      1. Today in `market.extra_trading_days` (operator override, e.g.
         Muhurat Diwali / SEBI special Saturday) → OPEN.
      2. Calendar (weekday + `fetch_holidays(holiday_exchange)`) says a
         trading day → OPEN. No probe — `is_trading_day()` is called
         with no `exchange=`/`now=`, so this stays DB/config-only, never
         a live broker call (this function can run every 30s for hours
         on a closed day's recheck loop).
      3. Calendar says closed — a FRESH (no per-IST-date cache; a
         same-day operator addition must be seen without a restart)
         `market_special_sessions` row for today on this exchange with a
         non-zero-width window (`start != end`) means OPEN (a
         late-announced/ad-hoc session).
      4. A zero-width override row (the auto-inserted "MCX evening
         closed" marker) means CLOSED for this segment and blocks the
         evening-open default below — it must never be treated as an
         open signal.
      5. No special-session row at all, `evening_open_on_holidays` is
         set for this segment (MCX's default), and today is a weekday
         → OPEN — mirrors `is_market_open()`'s own precedence for this
         exact case.
      6. Otherwise this segment is CLOSED.

    Returns `_CAL_OPEN` the moment any segment resolves OPEN (short-
    circuits — does not consult the remaining segments). Returns
    `_CAL_UNKNOWN` if any lookup actually consulted raised. Returns
    `_CAL_CLOSED` only when every segment cleanly resolved closed.
    `_CAL_UNKNOWN` is treated exactly like `_CAL_OPEN` by every caller
    (fail-safe-to-connect) — the three-way split exists so logging and
    `get_ticker_calendar_status()`'s reason text can tell the two apart.
    """
    try:
        from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
        from backend.brokers.broker_apis import fetch_holidays, _read_special_sessions_async

        extra = _parse_extra_trading_days()
        if today in extra:
            return _CAL_OPEN

        segments = config.get("market_segments", {}) or {}
        if not segments:
            segments = {
                "equity":    {"holiday_exchange": "NSE", "evening_open_on_holidays": False},
                "commodity": {"holiday_exchange": "MCX", "evening_open_on_holidays": True},
            }

        any_uncertain = False
        for seg_cfg in segments.values():
            exch = str((seg_cfg or {}).get("holiday_exchange", "NSE")).upper().strip()
            try:
                # Offloaded to a thread (matches `_watchdog_check_market_open`'s
                # own `await asyncio.to_thread(fetch_holidays, exch)`) — Tier
                # 1/2 are in-memory and effectively free, but a cold cache
                # falls through to a genuinely blocking Tier-3 DB read or
                # Tier-4 NSE HTTP call, which must never block the event
                # loop this function can run on every 30s for hours during
                # the closed-day recheck loop.
                holidays = await asyncio.to_thread(fetch_holidays, exch)
            except Exception as e:
                logger.warning("[TICKER-CALENDAR] fetch_holidays(%s) failed: %s", exch, e)
                any_uncertain = True
                continue
            if is_trading_day(today, holidays, extra_trading_days=extra):
                return _CAL_OPEN
            try:
                special = await _read_special_sessions_async(exch, today)
            except Exception as e:
                logger.warning("[TICKER-CALENDAR] special-sessions(%s) failed: %s", exch, e)
                any_uncertain = True
                continue
            if any(s.get("start") != s.get("end") for s in (special or [])):
                return _CAL_OPEN
            if special:
                # An explicit zero-width (closed) override row exists for
                # today on this exchange — blocks the evening-open
                # default below; do not fall through to it.
                continue
            evening = bool((seg_cfg or {}).get("evening_open_on_holidays", False))
            if evening and today.weekday() < 5:
                return _CAL_OPEN
        return _CAL_UNKNOWN if any_uncertain else _CAL_CLOSED
    except Exception as e:
        logger.warning(
            "[TICKER-CALENDAR] verdict computation failed — fail-safe to "
            "CONNECT: %s", e,
        )
        return _CAL_UNKNOWN


# Shared reason text for a CLOSED verdict — used by both the
# connect-and-mark path below and the status-only path
# (`_ticker_calendar_refresh_idle_status`) so the two can never drift
# into reporting different wording for the same state.
_TICKER_CALENDAR_CLOSED_REASON = (
    "market calendar confirms closed today — ticker not "
    "connected by design"
)


async def _ticker_calendar_decide_and_act(
    today: date, do_connect, *, label: str, throttle: bool,
) -> bool:
    """Shared decision+action body for the SessionGuard cold-start
    catch-up and the main-loop 08:00-23:30 tick (app.py's
    `_start_kite_ticker()` has its own inline copy of this logic — see
    its docstring — since its connect step branches on conn-service vs
    direct mode with different success semantics).

    Resolves the calendar verdict, calls the no-arg `do_connect()` on
    OPEN/UNKNOWN (fail-safe), marks the shared idle/connected status
    either way, and returns True iff it connected.
    """
    st = _TICKER_CALENDAR_STATE
    if throttle and st.get("date") == today and st.get("idle"):
        if _time.time() - float(st.get("checked_at") or 0.0) < _TICKER_RECHECK_INTERVAL_S:
            return False
    verdict = await _ticker_calendar_verdict(today)
    if verdict == _CAL_CLOSED:
        _ticker_calendar_mark(
            today, connected=False, idle=True,
            reason=_TICKER_CALENDAR_CLOSED_REASON,
        )
        return False
    logger.info(
        "Background: %s — calendar verdict=%s, connecting KiteTicker",
        label, verdict,
    )
    do_connect()
    _ticker_calendar_mark(today, connected=True, idle=False, reason="connected")
    return True


async def _ticker_calendar_refresh_idle_status(today: date) -> None:
    """Status-only calendar check (2026-10-24 bug fix) — safe to run at
    ANY time of day, including outside the 08:00-23:30 connect window.

    Bug this closes: `_TICKER_CALENDAR_STATE` was only ever marked by
    `_ticker_calendar_decide_and_act()`, and every call site of that
    function is gated to [08:00, 23:30) IST (or to a successful
    process-startup connect). Outside that window — e.g. any time on a
    confirmed-closed non-trading day like a Saturday, or any time
    before the first in-window tick after a restart — the state dict
    stayed stale/unset. `get_ticker_calendar_status()`'s own
    date-mismatch staleness check then silently defaulted to
    `{"idle": False}`, so `GET /api/admin/broker-health`'s `ticker_idle`
    field read False and the frontend fell back to its default
    per-account green/amber/red state instead of showing idle —
    misleadingly implying connectivity on a day nothing will ever
    connect.

    Structurally cannot connect anything — unlike
    `_ticker_calendar_decide_and_act()`, this function takes no
    `do_connect` callable at all, so "never calls a connect function"
    holds by construction, not by a runtime branch that could
    regress. On a CLOSED verdict it marks `_TICKER_CALENDAR_STATE`
    idle directly. On OPEN/UNKNOWN it leaves state untouched —
    "trading day, not yet connected" is a legitimately different
    state from "closed day, deliberately idle", and only the three
    real connect call sites (`_start_kite_ticker`,
    `_sg_recover_ticker_connect`, `_ds_tick_ticker_restart`) may mark
    either of those; conflating them here would show a misleading
    "idle" badge on a trading day that simply hasn't reached its
    connect window yet.

    Call this from a background loop that ticks at all hours — the
    ticker watchdog's two loop bodies (direct and conn-service/cutover)
    are the only current callers. Do NOT call this from anything
    already gated to the 08:00-23:30 connect window; that window's own
    idle-marking already happens via `_ticker_calendar_decide_and_act`.
    """
    st = _TICKER_CALENDAR_STATE
    if st.get("date") == today:
        # Already decided for today — by this function on an earlier
        # off-hours tick, or by one of the three real connect call
        # sites (which mark unconditionally, including a plain
        # idle=True CLOSED mark). A non-idle mark (connected, or a
        # same-day OPEN/UNKNOWN verdict already seen) needs no
        # re-check here — the in-window connect ticks own that. An
        # idle mark is re-verified, but only after the shared recheck
        # interval elapses, mirroring `_ticker_calendar_decide_and_act`'s
        # own throttle so an overnight closed window doesn't hit
        # `market_special_sessions` every 30s for hours.
        if not st.get("idle"):
            return
        if _time.time() - float(st.get("checked_at") or 0.0) < _TICKER_RECHECK_INTERVAL_S:
            return
    verdict = await _ticker_calendar_verdict(today)
    if verdict != _CAL_CLOSED:
        # OPEN/UNKNOWN outside the connect window — never mark state
        # here. The real connect call sites own that decision once
        # the window opens (or SessionGuard's cold-start catch-up
        # fires for a restart after 08:00).
        return
    _ticker_calendar_mark(
        today, connected=False, idle=True,
        reason=_TICKER_CALENDAR_CLOSED_REASON,
    )


async def _ds_tick_ticker_restart(now: datetime, today: date) -> None:
    """Restart KiteTicker once per trading day, calendar-gated (2026-10-24)
    instead of connecting unconditionally every day.

    Runs across the full active window [08:00, window_end) IST — widened
    from the original [08:00, 09:00) — so a confirmed-closed verdict keeps
    re-checking `market_special_sessions` for a same-day special session
    for the rest of the window (the "closed-day recheck loop", item 5).
    `window_end` is `_ticker_window_end(today)` (2026-11 DST fix) — 23:30
    for most of the year, 23:55 during the US-winter non-agri window.
    `_ticker_restart_done_global` (seeded by `_start_kite_ticker()` at
    true process startup or `_sg_recover_ticker_connect()`'s SessionGuard
    cold-start catch-up, same pattern as `_ticker_stop_done_global`)
    ensures whichever of the three call sites connects first blocks the
    others for the rest of the day.

    This is the FIRST-connect path for the day, not a continuous
    mid-session disconnect/reconnect mechanism — `_ticker_calendar_mark()`
    seeds `_ticker_restart_done_global` the moment `do_connect()` is
    called (regardless of whether that connect attempt itself actually
    succeeds), so after the first in-window tick that doesn't hit a
    CLOSED verdict, this function is a no-op for the rest of the day.
    A ticker that drops mid-session is recovered by the separate,
    continuously-running `_task_ticker_watchdog`, not here. The practical
    effect of widening `window_end` to 23:55 in winter is: (a) the
    closed-day recheck loop (a same-day special session discovered late)
    keeps running for the extra ~25 minutes instead of going silent at
    23:30, and (b) on a day that genuinely never connected (calendar
    verdict stayed CLOSED, or every earlier in-window tick was skipped —
    e.g. a cold process start after 23:30), the FIRST tick that can still
    attempt a connect is no longer refused 25 minutes early.
    """
    global _ticker_restart_done_global
    if _ticker_restart_done_global == today:
        return
    if not (dtime(8, 0) <= now.time() < _ticker_window_end(today)):
        return
    if await _ticker_calendar_decide_and_act(
        today, _snapshot_restart_ticker, label="08:00-23:30 tick", throttle=True,
    ):
        _ticker_restart_done_global = today


async def _sweep_stale_drafts() -> int:
    """Delete `AlgoOrder` draft rows (`mode='draft'`, `status='OPEN'`)
    whose `created_at` predates the CURRENT 08:00 IST trading-day boundary
    (Item 2, 2026-10-22).

    A draft's whole premise is "what if I enter *now*" — its `avg_cost` is
    frozen at creation-time LTP, so a day-old draft no longer answers that
    question. Reuses `orders.py:_draft_delete_by_id`'s own delete (the
    same guard the manual Clear button goes through) rather than a
    separate bulk-DELETE code path, so a row that somehow isn't actually
    a draft by the time this runs is still left untouched.

    Cutoff: `exchange_clock.settlement_cutoff_for("NON-MCX")` — the last
    passed 08:00 IST boundary, same convention `positions.py` /
    `holdings.py` use for the prev_close session boundary. A draft
    created on the SAME trading day this sweep runs (i.e. after today's
    08:00 boundary already passed) is NOT swept — `created_at` is after
    the cutoff, so it survives until the NEXT occurrence.

    Returns the number of rows actually deleted.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder

    cutoff = await exchange_clock.settlement_cutoff_for("NON-MCX")
    try:
        async with async_session() as s:
            ids = (await s.execute(
                select(AlgoOrder.id).where(
                    AlgoOrder.mode == "draft",
                    AlgoOrder.status == "OPEN",
                    AlgoOrder.created_at < cutoff,
                )
            )).scalars().all()
    except Exception as e:
        logger.warning(f"[DRAFT-SWEEP] query failed: {e}")
        return 0
    if not ids:
        return 0

    from backend.api.routes.orders import _draft_delete_by_id
    swept = 0
    for draft_id in ids:
        if await _draft_delete_by_id(draft_id):
            swept += 1
    return swept


async def _draft_sweep_is_trading_day(today: date) -> bool:
    """Calendar-only trading-day check for the draft sweep (Item 2,
    2026-10-22). Deliberately NOT `exchange_clock.get_nse_open_time()` —
    that function's `load_today_open_time()` falls back to
    `_TODAY_NSE_OPEN = time(8, 0)` (NOT None) whenever
    `_effective_gate_rows("NON-MCX")` returns an empty list, which is
    exactly what happens on a plain weekend with no explicit
    `exchange_schedule` override row — so `get_nse_open_time()` only
    returns None for an explicit holiday override row, never for a bare
    Saturday/Sunday. Using it here would have fired the sweep every
    Saturday/Sunday 08:00 and swept Friday's still-fresh drafts a full
    two days early.

    Uses the authoritative `is_trading_day()` SSOT instead, called WITHOUT
    `exchange=`/`now=` so it never probes the broker — pure calendar
    (weekday + holiday set + `extra_trading_days` operator overrides).
    """
    from backend.shared.helpers.date_time_utils import is_trading_day
    try:
        from backend.brokers.broker_apis import fetch_holidays
        holidays = fetch_holidays("NSE")
    except Exception:
        holidays = set()
    return is_trading_day(today, holidays)


async def _ds_tick_draft_sweep(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per trading day at 08:00 IST: sweep stale draft
    AlgoOrder rows (Item 2, 2026-10-22). See `_draft_sweep_is_trading_day`
    for why the gate is calendar-based rather than `exchange_clock`-based.
    Silently no-ops on a non-trading day; the next trading day's own
    firing naturally sweeps anything created since (drafts created the
    same day this tick fires are NOT swept — their `created_at` is after
    today's own 08:00 boundary).

    Lightweight notification only (per plan — "keep this lightweight, do
    not build new UI"): logs + an info-tier Telegram line when N > 0, so
    an operator with notifications on sees "N draft(s) cleared at market
    open" rather than a silent disappearance.

    2026-11 alert-agent audit fix — this used to call
    `alert_utils._send_telegram_info()` directly, bypassing the
    log-then-dispatch architecture every other alert in this codebase
    uses (no tags, no `alert_event`, no seeded agent, no routing-table
    entry). Now logs a single tagged record instead — a new seeded
    `draft-sweep-alert` agent (`event_agents.py`, `generic_notice`
    renderer, same shape as `GTT_ORPHAN_CANCELLED_AGENT`/
    `VISITOR_REPORT_AGENT`) picks it up and sends it on the dedicated
    `telegram_info` channel via `alert_routing.py`'s per-slug override —
    the exact channel the old direct call used. `source_type`/
    `source_name` follow the 2026-11-06 operator SSOT instruction: a
    literal process name, not a fake-agent lookup — this scheduled
    sweep has no known trigger.
    """
    if now.time() < dtime(8, 0) or done_ref[0] == today:
        return
    if not await _draft_sweep_is_trading_day(today):
        return
    # Mark done BEFORE the sweep so a mid-sweep exception can't retry on
    # every subsequent 30s tick for the rest of the day.
    done_ref[0] = today
    try:
        n = await _sweep_stale_drafts()
    except Exception as e:
        logger.warning(f"[DRAFT-SWEEP] failed: {e}")
        return
    if n > 0:
        body = f"{n} draft(s) cleared at market open (created before today's session)."
        logger.info(
            f"[DRAFT-SWEEP] {body}",
            extra={"tags": ["orders", "alert"], "alert_event": "draft_sweep",
                   "title": "Drafts cleared", "body": body,
                   "source_type": "process", "source_name": "Draft sweep"},
        )


async def _msr_marker_date() -> "date | None":
    """DB-backed 'did today's market-status report already fire' marker
    (Item 3, 2026-10-22) — same pattern as `_pcf_marker_date()` above.
    Required because `done_ref` is an in-memory `[None]` box reset to
    `None` on every process restart: without this marker, a deploy (or
    any restart) landing inside the firing window re-sends the Telegram
    + ntfy report, and a restart can happen several times a day."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.market_status_report_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _msr_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.market_status_report_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the 05:35 market-status report fired. "
            "Restart-safety marker so a process restart inside the "
            "firing window never re-sends the same day's report."
        ),
    )


def _market_status_window_end() -> "dtime":
    """Earliest configured `market_segments` session start across all
    segments (today: MCX 09:00, NSE 09:15 -> returns 09:00) — the upper
    bound of the market-status report's firing window. Falls back to
    09:00 on any config error.

    The window's purpose: `_ds_tick_market_status_report` must fire only
    in `[05:35, this)`, never later — a tick landing at, say, 10:00
    (process restart, long GC pause, clock skew) must NOT send a stale
    "market status" report hours into the trading session."""
    try:
        from backend.shared.helpers.utils import config as _cfg
        segments = _cfg.get("market_segments", {}) or {}
        starts: list[dtime] = []
        for seg_cfg in segments.values():
            sessions = (seg_cfg or {}).get("sessions") or []
            for sess in sessions:
                hh, mm = (int(x) for x in str(sess.get("start", "09:15")).split(":", 1))
                starts.append(dtime(hh, mm))
        return min(starts) if starts else dtime(9, 0)
    except Exception:
        return dtime(9, 0)


async def _market_status_agent_is_active() -> bool:
    """Best-effort read of the `market-status-report` Agent row's
    `status` column (Item 3, 2026-10-22) — lets the operator pause this
    report from the /agents page even though it is not actually triggered
    via `run_cycle()` (see `_ds_tick_market_status_report`'s docstring).

    Fails OPEN (returns True — fire) on any DB error, or when the row
    doesn't exist yet (e.g. the seed hasn't run on a fresh DB) — a
    transient DB hiccup must never silently suppress the report.
    """
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import Agent
        async with async_session() as s:
            row = (await s.execute(
                select(Agent.status).where(Agent.slug == "market-status-report")
            )).scalar_one_or_none()
        return row is None or row == "active"
    except Exception as e:
        logger.warning(f"[MARKET-STATUS] agent-status read failed (firing anyway): {e}")
        return True


async def _ds_tick_market_status_report(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per CALENDAR day (deliberately NOT trading-day gated —
    see below), inside the window `[05:35, _market_status_window_end())`
    IST: sends the daily NSE/MCX market-status report (Item 3,
    2026-10-22).

    Architecture note — this does NOT go through `run_cycle()` /
    BUILTIN_AGENTS evaluation, even though a `market-status-report` Agent
    row exists (for /agents-page visibility + the `status` pause toggle
    `_market_status_agent_is_active` reads). `_task_performance`'s loop
    (the sole caller of `run_cycle`) does `if not open_segments: continue`
    — it skips agent evaluation ENTIRELY whenever no configured segment
    is currently open. `_get_segments()`'s own hours are the broad
    exchange_schedule window (08:00 open), not each segment's real
    09:00/09:15 session start — `market-open-nse` (fire_at_time=09:15)
    and `market-preclose-mcx` (23:00) both fire because 09:15/23:00 are
    already PAST that 08:00 open, not because either literally coincides
    with MCX/NSE's own session boundary. 05:35 IST is still BEFORE that
    08:00 gate on every day, open or closed — on a fully-closed day
    (weekend, or a holiday with no MCX evening session) `run_cycle` is
    never called AT ALL that day. No `fire_at_time` choice within the
    existing agent-engine trigger mechanism can satisfy the plan's
    "fires whether the market is open or closed" requirement, so this
    dedicated tick (same pattern as `_ds_tick_draft_sweep` above — the
    existing 30s loop this function runs from is itself unconditional,
    unlike `_task_performance`) calls the action handler directly
    instead.

    A side effect of this correction: the Agent row's own `conditions`/
    `fire_at_time`/`schedule` fields are informational metadata only
    (`schedule="never"` so `run_cycle` never attempts to evaluate it) —
    the real trigger is this tick, gated on the clock alone.

    Restart safety: `done_ref` alone is an in-memory `[None]` box that
    resets on every process restart — without the DB-backed
    `_msr_marker_date()` check below, a deploy/restart landing inside
    the firing window would re-send the report (confirmed real risk:
    this app deploys multiple times a day). The window's own upper bound
    (`_market_status_window_end()`, ~09:15) additionally guards against a
    late tick (long restart, clock skew) sending an hours-stale "market
    status" message well into the trading session.

    Dev-idle gate: mirrors `_task_performance`'s own `is_engine_idle()`
    check — on a non-main dev branch with no operator-picked execution
    mode, no alert should fire (this tick is NOT gated by
    `_task_performance`'s loop at all, so it must apply the same check
    itself; `send_ntfy_alert` in particular has no idle-suppression of
    its own, unlike `_send_telegram`).
    """
    if now.time() < dtime(5, 35) or now.time() >= _market_status_window_end():
        return
    if done_ref[0] == today:
        return
    try:
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            done_ref[0] = today
            return
    except Exception:
        pass
    if await _msr_marker_date() == today:
        # Already fired today via an earlier process instance (restart
        # inside the window) — seed the local sentinel and stop.
        done_ref[0] = today
        return
    done_ref[0] = today
    try:
        await _msr_mark_done(today)
        if not await _market_status_agent_is_active():
            logger.debug("[MARKET-STATUS] agent paused (status != active) — skipping")
            return
        from backend.api.algo.actions_live import _action_live_send_market_status
        await _action_live_send_market_status({}, {})
    except Exception as e:
        logger.warning(f"[MARKET-STATUS] send failed: {e}")


async def _task_daily_snapshot() -> None:
    """
    Daily close snapshot task.

    Fires a close snapshot at the time configured in exchange_clock for each
    gate (NON-MCX ~15:45 IST, MCX ~23:45 IST). Settlement snapshot passes
    (session_name == "settlement") are intentionally skipped — previous_close
    is now set at 08:00 IST via fix_daily_book_prev_close(settlement_map=...)
    using broker close_price from BHAV, which Kite confirms by that time.

    Startup: fires once when both markets are closed so a service restart
    has data immediately.  Skipped during market hours to avoid polluting
    daily_book with mid-session LTPs (observed incident 2026-06-22).
    """
    # ── startup snapshot (closed hours only) ───────────────────────────
    _now_ist = timestamp_indian()
    # do NOT return after _ds_startup_snapshot — fall through to the while loop
    # so _supervised's tight-loop invariant is satisfied (park, don't return).
    await _ds_startup_snapshot(_now_ist)

    # Startup fix_daily_book_prev_close is intentionally removed.
    # prev_close is set once per day at 08:00 IST via the loop below,
    # using broker settlement prices from that morning's BHAV data.
    # Running it at startup (when broker data may not be ready or markets
    # are mid-session) can stamp wrong previous_close values.

    # ── ticker lifecycle dedup sentinels ──────────────────────────────
    # _unsub_nonmcx_done_global, _ticker_stop_done_global, and (2026-10-24)
    # _ticker_restart_done_global are module-scope so _session_guard /
    # _start_kite_ticker (app.py) can seed them at startup and the loop
    # respects any already-executed recovery/connect steps.
    # _prev_close_fix_done remains local — it only fires forward (no
    # recovery path needed).
    # Mutable [None] boxes allow helpers to update the sentinel in-place.
    global _unsub_nonmcx_done_global, _ticker_stop_done_global
    _prev_close_fix_done: list = [None]   # mutable box: Optional[date]
    _draft_sweep_done: list    = [None]   # mutable box: Optional[date] — Item 2, 2026-10-22
    _market_status_done: list = [None]   # mutable box: Optional[date] — Item 3, 2026-10-22
    _expiry_devolve_backfill_done: list = [None]   # mutable box: Optional[date] — 2026-11-28

    _POLL_INTERVAL_S = 30

    # ── main loop ──────────────────────────────────────────────────────
    while True:
        await asyncio.sleep(_POLL_INTERVAL_S)
        now   = timestamp_indian()
        today = now.date()

        # ---- Snapshot/settlement triggers: DB-driven via exchange_clock ----
        # exchange_clock.sessions_with_snapshot_time_now() returns sessions
        # whose snapshot_time column matches the current IST minute.
        # Minute-precision match guarantees each trigger fires at most once
        # per 30-second poll window (the poll sleeps 30 s between checks,
        # so any given minute is visited at most twice — the first visit
        # fires the trigger; the second visit within the same minute is a
        # no-op because snapshot_time still matches but _snapshot_fire is
        # idempotent for same-label same-day calls).
        await _snapshot_probe_nse_mcx()

        await _ds_tick_prev_close_fix(now, today, _prev_close_fix_done)
        await _ds_tick_nonmcx_unsub(now, today)
        _ds_tick_mcx_stop(now, today)
        await _ds_tick_ticker_restart(now, today)
        await _ds_tick_draft_sweep(now, today, _draft_sweep_done)
        await _ds_tick_market_status_report(now, today, _market_status_done)
        await _ds_tick_expiry_devolve_backfill(now, today, _expiry_devolve_backfill_done)


async def _task_instruments() -> None:
    """Warm the Kite instrument cache once at startup and daily at 08:00 IST."""
    from backend.api.routes.instruments import _fetch_instruments
    from backend.api.cache import _store
    import time as _time

    async def _warm():
        try:
            result = await _run(_fetch_instruments)
            _store["instruments"] = (_time.monotonic() + 86400, result)
            logger.info(f"Background: instruments cache warmed ({result.count} rows)")
            # Rebuild chain expiries index from the fresh dump (free filter — no broker call).
            from backend.api.routes.instruments import _build_expiries_index, InstrumentsResponse as _IR
            _chain_items = [i for i in result.items if i.e in {"NFO", "MCX"}]
            if _chain_items:
                _store["instruments_chain"] = (_time.monotonic() + 86400,
                    _IR(cycle_date=result.cycle_date, count=len(_chain_items), items=_chain_items))
                exp_idx = _build_expiries_index(_chain_items)
                _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
                logger.info(
                    "Background: instruments_chain_expiries rebuilt — %d NFO+MCX rows, %d underlyings — %s",
                    len(_chain_items), len(exp_idx),
                    {k: v for k, v in list(exp_idx.items())[:8]},
                )
        except Exception as e:
            logger.error(f"Background: instruments warm failed: {e}")

    # Delay startup warm by 120 s so _task_sparkline_warm's _qt_broker_token_map
    # (which downloads all 6 exchanges sequentially) can complete and release its
    # raw instrument lists before _fetch_instruments starts its own 5-exchange
    # download.  Overlapping these two downloads causes a double-NFO-peak OOM
    # (seen 2026-07-25 on expiry day with 300K+ NFO rows).
    await asyncio.sleep(120)
    await _warm()

    while True:
        now = timestamp_indian()
        # Refresh at 08:00 IST daily (Kite master updates ~07:30)
        next_warm = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if now >= next_warm:
            next_warm += timedelta(days=1)
        sleep_s = (next_warm - now).total_seconds()
        logger.info(f"Background: instruments task sleeping {sleep_s/3600:.1f}h until next warm")
        await asyncio.sleep(sleep_s)
        await _warm()


async def _task_chain_instruments() -> None:
    """Warm NFO+MCX instruments cache at T+30s, then refresh daily at 08:02 IST.

    Loads only NFO + MCX instruments (~35K rows) instead of the full 156K
    row dump, keeping memory pressure low and chain-quotes scans fast.
    Intentionally starts 30s after startup (well before _task_instruments at
    T+120s) so chain-quotes becomes responsive quickly after a restart.

    No timeout_seconds — OOM invariant from 2026-07-25 bans timeouts on
    instrument downloads. The while True loop is mandatory — supervised
    tasks must park, not return (returning triggers _supervised tight loop).
    """
    from backend.api.cache import _store
    from backend.api.routes.instruments import _fetch_chain_instruments

    async def _warm():
        from backend.api.routes.instruments import _build_expiries_index, InstrumentsResponse as _IR
        # Fast path: build from existing full instruments cache — no broker call.
        _full = _cache_peek_chain("instruments")
        if _full is not None:
            _chain_items = [i for i in _full.items if i.e in {"NFO", "MCX"}]
            logger.info("[bg-chain-instruments] instruments cache has %d total rows, %d NFO+MCX", len(_full.items), len(_chain_items))
            if _chain_items:
                _store["instruments_chain"] = (_time.monotonic() + 86400,
                    _IR(cycle_date=_full.cycle_date, count=len(_chain_items), items=_chain_items))
                exp_idx = _build_expiries_index(_chain_items)
                _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
                logger.info(
                    "[bg-chain-instruments] built from instruments cache: %d NFO+MCX, %d underlyings — %s",
                    len(_chain_items), len(exp_idx),
                    {k: v for k, v in list(exp_idx.items())[:8]},
                )
                return
            else:
                logger.warning("[bg-chain-instruments] instruments cache warm but no NFO+MCX rows — falling back to broker")
        # Fallback: download NFO+MCX from broker (T+10–220s before instruments warms).
        try:
            result = await _run(_fetch_chain_instruments)
            if result is not None:
                _store["instruments_chain"] = (_time.monotonic() + 86400, result)
                exp_idx = _build_expiries_index(result.items)
                _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
                logger.info(
                    "[bg-chain-instruments] broker fetch: %d NFO+MCX, %d underlyings — %s",
                    result.count, len(exp_idx),
                    {k: v for k, v in list(exp_idx.items())[:8]},
                )
        except Exception as exc:
            logger.warning(f"[bg-chain-instruments] fetch failed: {exc}")

    await asyncio.sleep(10)

    # Retry with backoff if Kite accounts aren't available yet — conn_service
    # may take ~90s after a deployment restart to restore tokens. Retries at
    # T+40s, T+100s, T+220s before giving up and waiting until 08:02 IST.
    await _warm()
    for _retry_delay in (30, 60, 120):
        if _cache_peek_chain("instruments_chain") is not None:
            break
        logger.info(
            "[bg-chain-instruments] cache cold after warm, retrying in %ds (conn_service may still be starting)",
            _retry_delay,
        )
        await asyncio.sleep(_retry_delay)
        await _warm()

    while True:
        now = timestamp_indian()
        # Refresh at 08:02 IST daily (2 minutes after Kite master at 08:00)
        next_run = now.replace(hour=8, minute=2, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"[bg-chain-instruments] sleeping {sleep_s/3600:.1f}h until next warm"
        )
        await asyncio.sleep(sleep_s)
        await _warm()


async def _task_sim_cleanup() -> None:
    """
    Prune sim_iterations + their related sim_mode agent_events and
    mode='sim' algo_orders older than `simulator.iteration_retention_days`
    (default 30). Runs once daily at 03:00 IST (markets closed; sim is
    blocked during market hours anyway so no risk of touching active state).
    Setting `simulator.iteration_retention_days = 0` disables auto-purge.
    """
    from backend.api.database import async_session
    from backend.api.models import SimIteration, AgentEvent, AlgoOrder
    from backend.shared.helpers.settings import get_int
    from sqlalchemy import delete as sql_delete, and_

    async def _purge_once():
        days = get_int("simulator.iteration_retention_days", 30)
        if days <= 0:
            logger.info("Background: sim cleanup disabled (retention_days=0)")
            return
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        try:
            async with async_session() as s:
                # Purge AlgoOrders + AgentEvents created BEFORE the cutoff
                # AND tagged with sim mode. Conservative: timestamp window
                # plus the mode/sim_mode predicate so we never touch a live
                # row even if its timestamp falls in the same window.
                ao = await s.execute(
                    sql_delete(AlgoOrder).where(
                        and_(AlgoOrder.mode == 'sim', AlgoOrder.created_at < cutoff)
                    )
                )
                ae = await s.execute(
                    sql_delete(AgentEvent).where(
                        and_(AgentEvent.sim_mode.is_(True), AgentEvent.timestamp < cutoff)
                    )
                )
                # Finally drop the SimIteration parent rows.
                si = await s.execute(
                    sql_delete(SimIteration).where(SimIteration.started_at < cutoff)
                )
                await s.commit()
                logger.info(
                    f"Background: sim cleanup purged "
                    f"{si.rowcount or 0} iterations, "
                    f"{ae.rowcount or 0} sim events, "
                    f"{ao.rowcount or 0} sim orders (older than {days} days)"
                )
        except Exception as e:
            logger.error(f"Background: sim cleanup failed: {e}")

    await asyncio.sleep(30)  # let the rest of startup settle first
    await _purge_once()

    while True:
        # Daily at 03:00 IST — well outside market hours.
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=0, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: sim cleanup sleeping {sleep_s/3600:.1f}h until 03:00 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_mcp_audit_cleanup() -> None:
    """
    Purge mcp_audit rows older than `mcp.audit_retention_days`
    (default 90). Runs once daily at 03:15 IST — markets closed,
    sim cleanup has finished, low-contention window.

    Setting `mcp.audit_retention_days = 0` disables the purge so
    the table can grow indefinitely (useful while debugging a
    long-running incident — flip back to 90 once done).

    Forensic note: keeping 90 days covers a full quarter's worth
    of LLM-initiated actions which is enough for most compliance
    asks (Composer.trade keeps 1 year, IBKR 7 — a 90-day default
    is the lightweight equivalent for an Indian retail setup).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("mcp.audit_retention_days", 90)
        if days <= 0:
            logger.info("Background: mcp_audit cleanup disabled (retention_days=0)")
            return
        try:
            async with async_session() as s:
                deleted = await _apply_retention(s, "mcp_audit", "created_at", days)
                await s.commit()
                logger.info(
                    f"Background: mcp_audit cleanup purged {deleted} rows older than {days} days"
                )
        except Exception as e:
            logger.error(f"Background: mcp_audit cleanup failed: {e}")

    await asyncio.sleep(45)  # let other startup tasks settle
    await _purge_once()

    while True:
        # Daily at 03:15 IST — 15 min after sim cleanup runs.
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=15, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: mcp_audit cleanup sleeping {sleep_s/3600:.1f}h until 03:15 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _hr_marker_date() -> "date | None":
    """DB-backed 'did today's holiday-refresh cron already run' marker.

    Restart-safety fix (2026-10-20): `_task_holiday_refresh`'s loop was
    previously a pure wall-clock sleep-until-next-05:30 cycle with no DB
    check at all. A restart landing AFTER 05:30 silently skipped that
    whole day's calendar refresh with no catch-up — masked most days by
    the Tier-3 DB holiday cache serving yesterday's data, but a same-day
    calendar change (e.g. an ad-hoc SEBI special-session announcement)
    would be missed entirely until the NEXT day's 05:30 wake-up. Module-
    level (not nested in `_task_holiday_refresh`) so it — and the
    catch-up decision below — are independently unit-testable without
    driving the task's own infinite loop.
    """
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.holiday_refresh_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _hr_mark_done(d: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.holiday_refresh_date", d.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the 05:30 holiday-refresh cron completed "
            "(restart-safety marker — gates both the restart catch-up "
            "check and the normal scheduled wake-up)."
        ),
    )


def _hr_needs_catchup(now_ist: datetime, marker_date: "date | None",
                       target_time: dtime) -> bool:
    """Pure decision: should a just-started process run the holiday
    refresh immediately instead of waiting for the next scheduled slot?

    True only when today's scheduled time has already passed AND today's
    run hasn't happened yet per the marker. Split out as a pure function
    (no I/O) so the restart-catch-up behaviour is directly testable."""
    return now_ist.time() >= target_time and marker_date != now_ist.date()


async def _task_holiday_refresh() -> None:
    """Daily early-morning cron — 05:30 IST (configurable via ``holiday_refresh_time``).

    Two responsibilities in a single wake-up:

    1. **NSE holiday calendar** — Fetches trading holidays from the NSE public
       API for every distinct ``holiday_exchange`` in ``market_segments``
       (NSE + MCX today) and UPSERTs them into the ``market_holidays`` DB
       table with ``source='nse_auto'``.

    2. **Best-effort token refresh** — Calls the broker connection's login
       helper for every account so that short-lived access tokens are renewed
       ahead of the 06:00 AM expiry window. No-op under
       ``RAMBOQ_USE_CONN_SERVICE=1`` (the conn service owns its own pre-warm).
       The ``@retry_kite_conn`` decorator auto-recovers on the next API call if
       this fails, so the block never raises.

    Retry cadence (holiday calendar only):
      • First attempt at ``holiday_refresh_time`` (default 05:30 IST) each day.
      • On failure (network error / empty response), retry every 30 min
        until 08:00 IST, then give up for the day. The prior day's rows
        remain in the table; `fetch_holidays` Tier 3 still serves them.

    Idempotent — the ON CONFLICT UPDATE path just refreshes `captured_at`.
    Zero-op when the NSE API is reachable and nothing changed.

    Ships as its own asyncio task so a stuck HTTP call (10 s timeout in
    `_fetch_holidays_from_nse`) does not block any other cron.
    """
    from backend.brokers.broker_apis import (
        _fetch_holidays_from_nse, _upsert_market_holidays_coro,
        _mirror_to_holidays_store,
    )
    from backend.shared.helpers.utils import config as _cfg

    def _next_run_at(now_ist: datetime) -> datetime:
        """Return the next 05:30 IST slot after `now_ist`."""
        target_str = str(_cfg.get("holiday_refresh_time", "05:30") or "05:30")
        try:
            hh, mm = (int(x) for x in target_str.split(":", 1))
        except Exception:
            hh, mm = 5, 30
        slot = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot <= now_ist:
            slot += timedelta(days=1)
        return slot

    def _exchanges_to_refresh() -> list[str]:
        """De-dup list of `holiday_exchange` values across configured segments."""
        segs = _cfg.get("market_segments", {}) or {}
        seen: list[str] = []
        for _name, seg in segs.items():
            exch = (seg or {}).get("holiday_exchange", "NSE").upper().strip()
            if exch and exch not in seen:
                seen.append(exch)
        return seen or ["NSE"]

    async def _refresh_once(exch: str) -> tuple[bool, int]:
        """Fetch → upsert for one exchange. Returns (success, count).

        A `success=False` return signals the caller to retry on the
        every-30-min schedule.
        """
        # Diff against prior known set for logging.
        prev: set = set()
        try:
            from backend.brokers.broker_apis import (
                _read_market_holidays_async as _read,
            )
            prev = await _read(exch)
        except Exception:
            prev = set()

        # Blocking NSE HTTP call — offload to a thread so the event loop
        # stays responsive (10 s timeout inside _fetch_holidays_from_nse).
        try:
            loop = asyncio.get_running_loop()
            got: set = await loop.run_in_executor(
                None, _fetch_holidays_from_nse, exch,
            )
        except Exception as e:
            logger.warning(f"[HOLIDAY-REFRESH] exchange={exch} NSE fetch raised: {e}")
            return False, 0
        if not got:
            logger.warning(
                f"[HOLIDAY-REFRESH] exchange={exch} NSE returned empty — "
                "will retry"
            )
            return False, 0

        try:
            n = await _upsert_market_holidays_coro(exch, got, "nse_auto")
        except Exception as e:
            logger.error(f"[HOLIDAY-REFRESH] exchange={exch} DB upsert failed: {e}")
            return False, 0

        # MCX evening-closed-holiday granularity (2026-10-20 fix) — the
        # blanket `evening_open_on_holidays: true` in backend_config.yaml
        # assumes MCX always reopens 17:00+ on a calendar-closed day, which
        # is wrong for ~8-9 of MCX's ~21 holidays/year. Auto-insert a
        # zero-width `market_special_sessions` row (exchange="MCX") for
        # each evening-closed date from the NSE feed's own per-segment
        # `evening_session` field, letting `is_market_open`'s existing
        # special-session precedence rule correctly read "closed all day"
        # for those specific dates instead. MCX-only by design — the NSE
        # feed's other segments don't carry an evening-session concept.
        if exch == "MCX":
            try:
                from backend.brokers.broker_apis import (
                    _fetch_mcx_evening_closed_dates,
                    _upsert_mcx_evening_closed_sessions_coro,
                )
                loop2 = asyncio.get_running_loop()
                evening_closed = await loop2.run_in_executor(
                    None, _fetch_mcx_evening_closed_dates,
                )
                # `is not None`, NOT a bare truthiness check (2026-10-20
                # fix) — `_fetch_mcx_evening_closed_dates()` now returns
                # `None` on a FAILED fetch, distinct from a genuinely
                # empty set ("nothing is evening-closed this year" per
                # the feed). A bare `if evening_closed:` would skip the
                # reconciliation delete on a real empty result too,
                # leaving stale rows from a prior year's closed dates
                # never cleared. `None` (fetch failed) still correctly
                # skips the whole block — we never want to reconcile
                # against data we don't actually have.
                if evening_closed is not None:
                    written = await _upsert_mcx_evening_closed_sessions_coro(evening_closed)
                    logger.info(
                        "[HOLIDAY-REFRESH] MCX evening-closed special sessions: "
                        "%d dates from feed, %d written (weekend dates excluded)",
                        len(evening_closed), written,
                    )
                else:
                    logger.warning(
                        "[HOLIDAY-REFRESH] MCX evening-closed special-session "
                        "fetch failed — skipping this cycle, leaving existing "
                        "rows untouched (not reconciling against no data)"
                    )
            except Exception as e:
                logger.warning(
                    f"[HOLIDAY-REFRESH] MCX evening-closed special-session "
                    f"ingestion failed (non-fatal): {e}"
                )

            # MCX non-agri DST-tracking close time (2026-11-21, THIRD
            # pass — re-wired live). MCX revises its bullion/energy/
            # base-metals evening close twice a year tracking US DST
            # (23:30 in-DST, 23:55 winter). Keeps exchange_schedule's
            # default MCX row in sync so every reader (this table
            # directly, exchange_clock, DTE/Greeks in options.py, the
            # ticker quiet-window) agrees. Was deliberately left unwired
            # across two earlier passes:
            #   1. exchange_clock.py's weekday/midnight-wrap bug in
            #      sessions_with_snapshot_time_now()/
            #      is_market_active_for_prev_close() — FIXED via
            #      _effective_gate_rows_for_date/_anchor_snapshot_datetime/
            #      _effective_snapshot_day_offset. SessionGuard's own
            #      copy (_sg_recover_mcx_snapshot) had the identical bug
            #      and is fixed too, with its catch-up window's upper
            #      bound restored.
            #   2. _run_nav_compute_once()'s identical bare-time bug
            #      (now.time() < target) — FIXED via an operator-chosen
            #      same-day clamp: when the resolved row's own
            #      close_time+15min derivation crosses midnight, target
            #      is pinned to 23:59 the SAME day instead of rolling
            #      to 00:10 tomorrow. NAV now fires ~4 min after the
            #      real close instead of ~15, and the force-write grace
            #      window collapses to near-zero on such a day — both
            #      accepted tradeoffs, documented in that function's own
            #      docstring.
            # See CLAUDE.md "MCX DST-aware non-agri close time" for the
            # full writeup and `test_exchange_clock_mcx_winter_snapshot_gap.py`
            # / `test_session_guard_mcx_winter_snapshot.py` /
            # `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed`
            # for the regression coverage. Piggybacked on this same
            # daily/restart-catch-up wake-up — never its own cron.
            try:
                from backend.brokers.broker_apis import _sync_mcx_dst_close_time_coro
                _resolved_close = await _sync_mcx_dst_close_time_coro()
                logger.debug(
                    "[HOLIDAY-REFRESH] MCX non-agri DST close_time check: %s IST",
                    _resolved_close.strftime("%H:%M") if _resolved_close else "unresolved (DB error)",
                )
            except Exception as e:
                logger.warning(
                    f"[HOLIDAY-REFRESH] MCX non-agri DST close_time sync "
                    f"failed (non-fatal): {e}"
                )

        _mirror_to_holidays_store(exch, got)
        added = sorted(d.isoformat() for d in (got - prev))
        removed = sorted(d.isoformat() for d in (prev - got))
        logger.info(
            f"[HOLIDAY-REFRESH] exchange={exch} prev={len(prev)} now={len(got)} "
            f"added={added} removed={removed}"
        )
        return True, n

    async def _do_all() -> dict:
        """Fire refresh for every exchange; retry pending ones every 30 min
        until 08:00 IST. Returns dict of outcomes."""
        exchanges = _exchanges_to_refresh()
        pending: set[str] = set(exchanges)
        outcomes: dict[str, tuple[bool, int]] = {}
        while pending:
            for exch in list(pending):
                ok, n = await _refresh_once(exch)
                outcomes[exch] = (ok, n)
                if ok:
                    pending.discard(exch)

            if not pending:
                break

            # Retry gate — 08:00 IST hard stop.
            now_ist = timestamp_indian()
            if now_ist.hour >= 8:
                logger.warning(
                    f"[HOLIDAY-REFRESH] give-up after 08:00 IST — still "
                    f"pending: {sorted(pending)}"
                )
                break
            await asyncio.sleep(30 * 60)
        return outcomes

    async def _hr_run_once(now_ist: datetime) -> None:
        """Run the full 05:30 wake-up body — market/news content-refresh
        spawn, holiday calendar refresh, best-effort token refresh — then
        mark today's run done. Shared by both the restart catch-up path
        (below, before the main loop starts) and the loop's own normal
        05:30 wake-up, so the same marker check protects both.
        """
        # Shared-clock spawn (2026-09 scheduling redesign) — fire the
        # market/news daily content refresh from this SAME wake-up, as its
        # own independent fire-and-forget task. Deliberately BEFORE
        # `_do_all()` (which has its own retry-until-08:00 loop that can
        # take hours to return) so a slow holiday-calendar retry can never
        # delay spawning market/news, and vice versa — the only thing
        # shared is this wake-up moment, not either task's outcome.
        _spawn_daily_content_refresh()

        # Same shared-clock piggyback (2026-12-01, operator instruction —
        # see `_spawn_daily_pnl_sync`'s own module comment above) — the
        # daily Kite/Dhan P&L+tradebook+ledger incremental sync. Also a
        # fully independent fire-and-forget task, for the identical reason.
        _spawn_daily_pnl_sync()

        try:
            await exchange_clock.load_today_open_time()
            logger.info("Background: 05:30 IST — NSE session open time loaded: %s",
                        exchange_clock.get_nse_open_time())
            outcomes = await _do_all()
            logger.info(f"Background: holiday refresh complete — {outcomes}")
        except Exception as e:
            logger.error(f"Background: holiday refresh crashed: {e}")

        # Re-warm the special-sessions cache for the new calendar day
        # (2026-10-20 fix) — direct await, no run_on_main_loop hop, so
        # the first sync caller of fetch_special_sessions() today (from
        # an async context already on the main loop) hits a warm cache
        # instead of the self-deadlock guard's uncached [] fallback.
        try:
            from backend.brokers.broker_apis import warm_special_sessions_cache
            await warm_special_sessions_cache()
        except Exception as e:
            logger.warning(f"Background: warm_special_sessions_cache failed: {e}")

        # Piggyback the daily market-status cache resolution onto this
        # same 05:30 wake-up (2026-10-28) — holiday + special-session
        # data for today is already warm at this point, so resolving
        # `_MARKET_STATUS_CACHE` here is free. `force=True` so a cache
        # entry left over from yesterday (a restart that skipped the
        # catch-up branch, or a process that never slept) is never
        # served into today. This is a pre-warm only, not the sole
        # resolution path — `_resolve_market_status_today()` also
        # resolves lazily on first call of the day for any process that
        # starts after 05:30 (the common case on a redeploy).
        try:
            await _resolve_market_status_today(force=True)
        except Exception as e:
            logger.warning(f"Background: market-status cache pre-warm failed: {e}")

        # Best-effort proactive token refresh — all broker types.
        # @retry_kite_conn auto-recovers on every subsequent API call if this
        # fails; do NOT raise so a login hiccup doesn't abort the loop.
        import os as _os
        if not _os.environ.get("RAMBOQ_USE_CONN_SERVICE"):
            from backend.brokers.connections import (
                Connections, KiteConnection, DhanConnection, GrowwConnection,
            )
            _conns = Connections()
            for _acct, _conn in (_conns.conn or {}).items():
                try:
                    if isinstance(_conn, KiteConnection):
                        _conn.get_kite_conn(test_conn=True)
                        logger.info("[TOKEN-REFRESH] Kite %s refreshed at 05:30", _acct)
                    elif isinstance(_conn, DhanConnection):
                        _conn.get_dhan_conn(test_conn=True)
                        logger.info("[TOKEN-REFRESH] Dhan %s refreshed at 05:30", _acct)
                    elif isinstance(_conn, GrowwConnection):
                        _conn.get_groww_conn()
                        logger.info("[TOKEN-REFRESH] Groww %s refreshed at 05:30", _acct)
                except Exception as _e:
                    logger.warning(
                        "[TOKEN-REFRESH] %s %s: best-effort refresh failed — "
                        "decorator will recover: %s",
                        type(_conn).__name__, _acct, _e,
                    )
        await _hr_mark_done(now_ist.date())

    # ── Restart catch-up ──────────────────────────────────────────────
    # If this process starts cold AFTER today's scheduled time has
    # already passed and today's run hasn't happened yet (per the DB
    # marker — survives the restart that caused this), run it immediately
    # instead of silently waiting until tomorrow's 05:30 slot.
    _now0 = timestamp_indian()
    _target_str0 = str(_cfg.get("holiday_refresh_time", "05:30") or "05:30")
    try:
        _hh0, _mm0 = (int(x) for x in _target_str0.split(":", 1))
    except Exception:
        _hh0, _mm0 = 5, 30
    if _hr_needs_catchup(_now0, await _hr_marker_date(), dtime(_hh0, _mm0)):
        logger.info(
            "Background: holiday-refresh restart catch-up — running "
            "immediately (today's scheduled run hasn't happened yet)"
        )
        await _hr_run_once(_now0)

    while True:
        now = timestamp_indian()
        nxt = _next_run_at(now)
        sleep_s = (nxt - now).total_seconds()
        logger.info(
            f"Background: holiday refresh sleeping {sleep_s/3600:.1f}h until "
            f"{nxt.strftime('%H:%M')} IST"
        )
        try:
            await asyncio.sleep(sleep_s)
        except asyncio.CancelledError:
            raise

        await _hr_run_once(timestamp_indian())


async def _task_hedge_proxy_regression() -> None:
    """Periodic β regression for every active hedge-proxy pair.

    Stage 4 of the proxy-hedge feature. Runs once a day at 02:30 IST
    — outside market hours, low broker-quota window, after the daily
    sparkline warm has settled. For each active row whose
    `regression_at` is older than `hedge_proxies.regression_max_age_days`
    (default 7) the task fetches 60 days of daily closes for the
    proxy + target and writes back β + R² + regression_at.

    Idempotent: a row regressed yesterday gets skipped today. Operators
    can still hit the "Compute β" button in /admin/settings for an
    immediate ad-hoc run.

    Disabled by setting `hedge_proxies.regression_enabled = False` — the
    operator-triggered button keeps working independently.
    """
    from backend.api.database import async_session
    from backend.api.models import HedgeProxy
    from backend.api.routes.hedge_proxies import _compute_regression
    from backend.shared.helpers.settings import get_bool, get_int
    from sqlalchemy import select as sql_select

    async def _run_once():
        if not get_bool("hedge_proxies.regression_enabled", True):
            logger.info("Background: hedge-proxy regression disabled")
            return
        max_age = get_int("hedge_proxies.regression_max_age_days", 7)
        window  = get_int("hedge_proxies.regression_window_days", 60)
        try:
            from backend.brokers.registry import get_market_data_broker
            broker = get_market_data_broker()
        except Exception as exc:
            logger.warning(f"hedge-proxy regression: no broker available: {exc}")
            return

        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age)
        try:
            async with async_session() as s:
                rows = (await s.execute(
                    sql_select(HedgeProxy).where(HedgeProxy.is_active.is_(True))
                )).scalars().all()
        except Exception as exc:
            logger.error(f"hedge-proxy regression: load failed: {exc}")
            return

        ran = 0
        skipped = 0
        failed = 0
        # Collect (row_id, patch_dict) from broker calls first, then
        # write all updates in ONE session.  Each broker call is an
        # asyncio.to_thread blocking operation followed by asyncio.sleep
        # for rate-pacing (1 s per row × Kite 3 req/s budget).  Holding
        # a pooled DB connection open across those sleeps wastes a pool
        # slot for no benefit; batch-writing avoids the per-row session
        # churn while keeping broker work fully paced.
        _pending_writes: list[tuple[int, dict]] = []  # (row.id, patch)
        for row in rows:
            # Skip rows that regressed within the freshness window —
            # daily firing should still hit a row's slot exactly once
            # per max_age window.
            if row.regression_at and row.regression_at >= cutoff:
                skipped += 1
                continue
            try:
                beta, r2, n, sigma_t, sigma_p = await asyncio.to_thread(
                    _compute_regression, broker, row.proxy_symbol, row.target_root, window,
                )
            except Exception as exc:
                # Sprint D — record the failure on the row so the UI
                # can flag it. Still stamps `regression_at` to enforce
                # the freshness gate; operator can clear by editing
                # the pair or hitting /compute manually.
                logger.warning(
                    f"hedge-proxy regression: {row.proxy_symbol}→{row.target_root} failed: {exc}"
                )
                _pending_writes.append((row.id, {
                    "regression_at": datetime.now(timezone.utc),
                    "regression_error": f"broker error: {str(exc)[:200]}",
                }))
                failed += 1
                await asyncio.sleep(1.0)
                continue
            if beta is None:
                # Resolution failure or not enough overlapping bars.
                # Stamp `regression_at` anyway so we don't retry the
                # same broken pair on every run — operator should
                # delete the row or fix the symbol.
                _pending_writes.append((row.id, {
                    "regression_at": datetime.now(timezone.utc),
                    "regression_error": f"too few overlapping bars (n={n}, need ≥ 15)",
                }))
                failed += 1
                await asyncio.sleep(1.0)
                continue
            _st = f"{sigma_t:.3f}" if sigma_t is not None else "—"
            logger.info(
                f"hedge-proxy regression: {row.proxy_symbol}→{row.target_root} "
                f"β={beta:.4f} R²={r2:.3f} σ_t={_st} n={n}"
            )
            _pending_writes.append((row.id, {
                "beta": float(beta),
                "correlation": float(r2 if r2 is not None else 1.0),
                "target_sigma": float(sigma_t) if sigma_t is not None else None,
                "proxy_sigma":  float(sigma_p) if sigma_p is not None else None,
                "regression_at": datetime.now(timezone.utc),
                "regression_error": None,
            }))
            ran += 1
            # Pace per-row work to stay within Kite's 3 req/s historical
            # budget (each row burns 2 historical_data calls).
            await asyncio.sleep(1.0)

        # Single write session — apply all collected patches in one commit.
        if _pending_writes:
            try:
                async with async_session() as s:
                    for _row_id, _patch in _pending_writes:
                        db_row = await s.get(HedgeProxy, _row_id)
                        if db_row:
                            for _k, _v in _patch.items():
                                setattr(db_row, _k, _v)
                    await s.commit()
            except Exception as exc:
                logger.warning(f"hedge-proxy regression: batch write-back failed: {exc}")

        logger.info(
            f"hedge-proxy regression: cycle complete — "
            f"ran={ran} skipped={skipped} failed={failed} of {len(rows)}"
        )

    await asyncio.sleep(120)  # let startup + broker rebuild settle
    await _run_once()

    while True:
        # Daily at 02:30 IST — markets closed, sparkline warm done at
        # 00:30, mcp_audit cleanup at 03:15 leaves a quiet slot.
        now = timestamp_indian()
        next_run = now.replace(hour=2, minute=30, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: hedge-proxy regression sleeping {sleep_s/3600:.1f}h until 02:30 IST")
        await asyncio.sleep(sleep_s)
        await _run_once()


async def _task_open_order_watchdog() -> None:
    """Reconcile stale OPEN live orders that were never chased.

    This is a safety-net backstop, not the primary fill-detection path
    (that's event-driven via postback + `_subscribe_filled_pairs`), so it
    defaults to the canonical SLOW cadence (`polling.slow_ms`, settings.py —
    60s by default, was a hardcoded 300s). `orders.open_order_watchdog_seconds`
    still overrides per-deploy if this task specifically needs a cadence
    different from the rest of SLOW.

    Cutoff: orders created more than 5 minutes ago.

    2026-10-23 (order-poll consolidation) — migrated off its own
    `_rco_reconcile_account`/`_rco_reconcile_one_row` logic (which
    unconditionally guessed UNFILLED on a missing/empty broker
    response — a real correctness hazard this migration removes) onto
    `backend/api/algo/order_poll.py:reconcile_row_and_followup`, the
    same canonical single-order-view accessor every other reconcile
    caller now shares. A row whose broker response is unavailable is
    simply left alone this cycle and retried next time — "unavailable,
    don't guess," never a guessed terminal status. FILLED rows still
    fire template-attach + ws-resubscribe (now via the shared
    wrapper's own post-processing); this path also now writes the FIFO
    ledger (via `apply_order_truth`) and fires the `order_correction`
    alert on a real correction, neither of which this watchdog did
    before.

    Known accepted consequence (reported, not newly invented): because
    the bulk broker order-book snapshot this accessor reads
    (`broker.orders()`) is day-scoped, a genuinely abandoned OPEN row
    from a PRIOR trading day that's no longer in today's snapshot will
    now sit as OPEN forever instead of eventually being flipped to
    UNFILLED — a UI/DB-noise cost, not a money-safety one:
    `recover_live_chases()` (this module) independently re-verifies
    via `chase.py`'s own per-order `_order_status` (Kite's targeted
    `order_history(order_id)`, not the day-scoped bulk list) before
    ever resuming a chase, and skips the restart outright
    ("skipping restart this cycle") whenever that targeted lookup
    can't confirm a live state — so an ancient, truly-gone order is
    never resurrected into placing a new real order.

    Failure shape: best-effort. Any single iteration error is logged at
    WARNING and retried next cycle.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.order_poll import reconcile_row_and_followup
    from backend.api.routes.orders_helpers import _broker_order_snapshot
    from sqlalchemy import select as _sel

    _slow_default_s = get_int("polling.slow_ms", 60000) // 1000
    interval = max(60, get_int("orders.open_order_watchdog_seconds", _slow_default_s))
    while True:
        await asyncio.sleep(interval)
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=5)
            async with async_session() as sess:
                result = await sess.execute(
                    _sel(AlgoOrder).where(
                        AlgoOrder.status == "OPEN",
                        AlgoOrder.mode == "live",
                        AlgoOrder.created_at < cutoff,
                    )
                )
                rows = result.scalars().all()
            if not rows:
                continue
            broker_status_by_id = await _broker_order_snapshot()
            for r in rows:
                await reconcile_row_and_followup(
                    r, broker_status_by_id, source="open-order-watchdog",
                )
        except Exception as exc:
            logger.warning("open_order_watchdog error: %s", exc)


async def _task_order_poll() -> None:
    """Thin `on_startup` wrapper — the real loop lives in
    `backend/api/algo/order_poll.py:_task_order_poll` (same lazy-import-
    the-real-work convention as `_task_market_lifecycle` above)."""
    from backend.api.algo.order_poll import _task_order_poll as _real_task_order_poll
    await _real_task_order_poll()


# Categories whose HELD rows this sweep may auto-release. 2026-11-23
# fix (Part C): widened from a hardcoded "agent_close" literal to cover
# "expiry_close" too — both fall through `order_release.get_release_
# handler()` to the same `_DEFAULT_RELEASE_HANDLER` (`release_held_
# order`), the correct shape for "close an existing position that was
# never attempted at the broker" (see `order_release.py`'s own module
# docstring for the registration contract any THIRD future category
# must follow). Plain string literals (not `HoldCategory.*.value`) —
# this file keeps its imports lazy/function-local throughout, and
# these two values are the exact, stable strings `order_hold.
# HoldCategory.AGENT_CLOSE`/`.EXPIRY_CLOSE` already serialise via
# `hold_record()`/`parse_hold_record()`.
#
# "agent_order" added (R3 audit fix, 2026-11-29): chase's own repeated-
# rejection secondary hold (`chase.py:_ch_hold_on_repeated_rejection`,
# registered to `release_repeated_rejection_hold` in `order_release.py`)
# previously had NO auto-release path at all — it sat forever until an
# operator clicked Release, even for an expiry-close chase with a real
# bounded deadline staged in its own `hold_json["auto_release_at"]`
# (`ChaseConfig.rejection_hold_policy`, set ONLY by `expiry.py`'s
# direct-chase branch and `order_release.py`'s EXPIRY_CLOSE-hold release
# path — see those sites' own comments). This does NOT retroactively
# make every `agent_order` hold auto-releasable: the existing `if not
# raw_deadline: continue` check a few lines below in this same sweep
# already refuses any row whose `hold_json` carries no
# `auto_release_at` at all — which is every `agent_order` hold OUTSIDE
# the two opt-in call sites above (manual chase, basket chase, a
# loss-agent's own chase, etc.), completely unaffected by this addition.
_AUTO_RELEASE_CATEGORIES = {"agent_close", "expiry_close", "agent_order"}

# In-process dedup for the failure alert below — keyed by AlgoOrder.id.
# One alert per row for the LIFETIME of the row (ids are never reused),
# not one per failed sweep tick, so a row stuck for hours doesn't page
# the operator every 30s. Resets on process restart — acceptable, same
# tradeoff as the pre-existing `_blocked_alert_sent` one-shot pattern
# elsewhere in this codebase.
_AUTO_RELEASE_FAILED_ALERTED: set[int] = set()


async def _agent_close_auto_release_sweep_once(now: "datetime | None" = None) -> int:
    """One iteration of the agent-close/expiry-close auto-release scan,
    extracted from `_task_agent_close_auto_release`'s infinite loop body
    so it is independently callable/testable with an injected `now`
    (same `_run_nav_compute_once`/`_task_nav_compute` convention used
    elsewhere in this file). Returns the number of rows released.

    See `_task_agent_close_auto_release`'s own docstring for the full
    design: the snapshotted-`auto_release_at` convention, the dispatch-
    through-`get_release_handler` reuse (no new release logic, no new
    lock), and the deliberate `agent.status != 'inactive'` kill switch.
    """
    from datetime import datetime as _dt, timezone as _tz
    from sqlalchemy import select as _sel
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder, Agent
    from backend.api.algo.order_hold import parse_hold_record
    from backend.api.algo.order_release import get_release_handler

    # 2026-11-24 fix (audit finding #13): a SQL-level category
    # pre-filter alongside the existing `LIMIT 500`, and an `ORDER BY`
    # so the oldest-staged rows are processed first. Without this, a
    # flood of `AGENT_ORDER` HELD rows (chase's own repeated-rejection
    # hold, most of which carry no `auto_release_at` at all — see
    # `_AUTO_RELEASE_CATEGORIES`'s own comment) could crowd out
    # genuinely due `AGENT_CLOSE`/`EXPIRY_CLOSE` rows within the
    # 500-row window; the Python-level category AND `auto_release_at`-
    # presence checks below still run too (defense in depth — this is
    # a substring match on `hold_record()`'s own `json.dumps(...,
    # sort_keys=True)` output, not a guaranteed-exact parse). R3 audit
    # fix (2026-11-29) added the `agent_order` clause — without it, an
    # `agent_order` row that DOES carry a real `auto_release_at` (the
    # two opt-in call sites' own rows) would never even be fetched by
    # this query, making the Python-level check downstream unreachable
    # for exactly the rows it exists to release.
    async with async_session() as s:
        rows = (await s.execute(
            _sel(AlgoOrder).where(
                AlgoOrder.status == "HELD",
                (AlgoOrder.hold_json.like('%"category": "agent_close"%')
                 | AlgoOrder.hold_json.like('%"category": "expiry_close"%')
                 | AlgoOrder.hold_json.like('%"category": "agent_order"%')),
            ).order_by(AlgoOrder.created_at.asc()).limit(500)
        )).scalars().all()
    if not rows:
        return 0
    now = now or _dt.now(_tz.utc)
    released = 0
    for row in rows:
        # 2026-11-24 fix (audit finding #13): one row's exception must
        # never abort the rest of this tick — including a genuinely
        # urgent due row that happens to sort after a malformed one.
        try:
            rec = parse_hold_record(row.hold_json) or {}
            category = rec.get("category")
            if category not in _AUTO_RELEASE_CATEGORIES:
                continue
            raw_deadline = rec.get("auto_release_at")
            if not raw_deadline:
                continue
            try:
                deadline = _dt.fromisoformat(raw_deadline)
            except (TypeError, ValueError):
                continue
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=_tz.utc)
            if now < deadline:
                continue

            agent_id = getattr(row, "agent_id", None)
            if agent_id is None:
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s has no agent_id — "
                    "skipping (kill switch needs a real agent to check)",
                    row.id,
                )
                continue
            async with async_session() as s2:
                agent = (await s2.execute(
                    _sel(Agent).where(Agent.id == agent_id)
                )).scalar_one_or_none()
            if agent is None:
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s: agent %s not found — "
                    "skipping auto-release", row.id, agent_id,
                )
                continue
            if agent.status == "inactive":
                logger.info(
                    "[AUTO-RELEASE] HELD order %s: agent %s is inactive — "
                    "kill switch blocks auto-release", row.id, agent_id,
                )
                continue

            handler = get_release_handler(category)
            result = await handler(row.id, actor="auto-release")

            # 2026-11-23 fix (confirmed before shipping: this loop used to
            # increment `released` and log "released" on ANY result dict,
            # including `{"ok": False, ...}` — e.g. a stale position/price
            # check failure, or the row genuinely not found. The row stays
            # HELD, gets retried every poll interval with no operator
            # alert, while the log line and this function's own return
            # value both claimed success. `ok` is the one field every
            # release handler's own docstring promises to set honestly.
            if not result.get("ok"):
                status_after = result.get("status")
                if status_after not in ("HELD", "", None):
                    # Benign race: the row is no longer HELD at all — an
                    # operator (or a concurrent manual click) already acted
                    # on it between this scan's deadline check and the
                    # handler call. Not a failure; nothing to alert.
                    logger.info(
                        "[AUTO-RELEASE] HELD order %s: no longer HELD by the "
                        "time the handler ran (status=%s) — someone else "
                        "already acted on it, not counted as a release",
                        row.id, status_after,
                    )
                    continue
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s: auto-release FAILED "
                    "(agent=%s, category=%s): %s — still HELD, will retry "
                    "next sweep", row.id, agent_id, category, result,
                )
                if row.id not in _AUTO_RELEASE_FAILED_ALERTED:
                    _AUTO_RELEASE_FAILED_ALERTED.add(row.id)
                    try:
                        from backend.shared.helpers.alert_utils import send_order_failure_alert
                        send_order_failure_alert(
                            account=row.account, symbol=row.symbol, exchange=row.exchange,
                            side=row.transaction_type, qty=int(row.quantity), mode="live",
                            source="auto-release",
                            error=(
                                f"auto-release could not act on HELD order {row.id} "
                                f"({category}): {result.get('reason', result)!r}. The "
                                f"position is NOT closed and remains HELD — requires "
                                f"manual review."
                            ),
                            agent_id=agent_id,
                            bypass_gates=True,
                        )
                    except Exception as alert_exc:
                        logger.warning(
                            "[AUTO-RELEASE] failure alert itself failed for order %s: %s",
                            row.id, alert_exc,
                        )
                continue

            released += 1
            logger.info(
                "[AUTO-RELEASE] HELD order %s released by auto-release "
                "(agent=%s, category=%s): %s", row.id, agent_id, category, result,
            )
        except Exception as e:
            logger.error(
                "[AUTO-RELEASE] sweep processing failed for HELD order %s: %s",
                getattr(row, "id", "?"), e,
            )
    if released:
        logger.info("[AUTO-RELEASE] sweep released=%s", released)
    return released


# In-process dedup for the stuck-OPEN recovery below, same lifetime
# convention as `_AUTO_RELEASE_FAILED_ALERTED` — one retry, then one
# alert, per row id for the process lifetime (ids are never reused).
_STUCK_OPEN_RETRIED: set[int] = set()
_STUCK_OPEN_ALERTED: set[int] = set()


async def _recover_stuck_open_agent_close_rows() -> int:
    """Audit finding #2 (2026-11-24): `release_held_order()` commits
    `status='OPEN'` then fire-and-forgets `_chase_released()` via a bare
    `asyncio.create_task`. If that task is refused, returns early (e.g.
    `_verify_close_still_valid` fails), or the process restarts in the
    gap, nothing ever resolves the row — `order-poll` skips it (no
    `broker_order_id` to query), `recover_live_chases` needs
    `next_attempt_at` (never set, since no chase ever actually ran),
    and `_exp_leg_in_flight_this_session`/the AGENT_CLOSE sibling then
    treat `OPEN` as unconditionally in-flight forever.

    Detector: `status='OPEN'`, `broker_order_id==''` (nothing was ever
    placed), `mode='live'`, and the row's own `detail` carries
    `release_held_order()`'s literal `"released by"` marker — scoping
    this to rows this exact mechanism produced, not any other OPEN row
    shape. `release_held_order()` clears `hold_json` on release, so the
    original category/price_policy are gone by the time this runs; the
    resumed chase falls back to the "med" tier, same as any other
    price_policy-less row (`_chase_level_from_price_policy`'s own
    fallback).

    Gated on `is_chase_active(row.id) is False` — the trap this fix
    must avoid: a chase genuinely still in progress must never be
    raced by a second placement attempt from here.

    Returns the number of rows for which a retry was (re-)fired this
    sweep. Never raises — a failure here must not prevent the sibling
    HELD-row sweep from running."""
    from sqlalchemy import select as _sel
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.chase import is_chase_active

    async with async_session() as s:
        rows = (await s.execute(
            _sel(AlgoOrder).where(
                AlgoOrder.status == "OPEN",
                AlgoOrder.broker_order_id == "",
                AlgoOrder.mode == "live",
                AlgoOrder.detail.like("%released by%"),
            ).order_by(AlgoOrder.created_at.asc()).limit(200)
        )).scalars().all()

    retried = 0
    for row in rows:
        try:
            if is_chase_active(row.id):
                continue  # a real chase is genuinely still working this row
            if row.id not in _STUCK_OPEN_RETRIED:
                _STUCK_OPEN_RETRIED.add(row.id)
                logger.warning(
                    "[AUTO-RELEASE] stuck-OPEN order %s (%s, acct=%s) — released "
                    "but no broker order was ever placed and no chase is active; "
                    "retrying the chase once", row.id, row.symbol, row.account,
                )
                from backend.api.algo.order_release import _chase_released
                asyncio.create_task(_chase_released(
                    row.id, row.account, row.symbol, row.exchange,
                    row.transaction_type, int(row.quantity), row.product,
                    "med", agent_id=row.agent_id,
                ))
                retried += 1
                continue
            if row.id in _STUCK_OPEN_ALERTED:
                continue
            _STUCK_OPEN_ALERTED.add(row.id)
            logger.critical(
                "[AUTO-RELEASE] stuck-OPEN order %s (%s, acct=%s) — retry also "
                "never placed a broker order; needs manual review", row.id,
                row.symbol, row.account,
            )
            try:
                from backend.shared.helpers.alert_utils import send_order_failure_alert
                send_order_failure_alert(
                    account=row.account, symbol=row.symbol, exchange=row.exchange,
                    side=row.transaction_type, qty=int(row.quantity), mode="live",
                    source="auto-release-stuck-open",
                    error=(
                        f"Released order {row.id} has been OPEN with no broker "
                        f"order placed since release, and a retry did not resolve "
                        f"it either. It is left OPEN rather than forced to a "
                        f"terminal status that could misrepresent broker reality "
                        f"— needs manual review."
                    ),
                    agent_id=getattr(row, "agent_id", None),
                    bypass_gates=True,
                )
            except Exception as alert_exc:
                logger.warning(
                    "[AUTO-RELEASE] stuck-OPEN alert itself failed for order %s: %s",
                    row.id, alert_exc,
                )
        except Exception as e:
            logger.error(
                "[AUTO-RELEASE] stuck-OPEN recovery failed for order %s: %s",
                row.id, e,
            )
    return retried


async def _task_agent_close_auto_release() -> None:
    """Sprint 3 (auto-close-short-option plan), piece 6 — auto-release
    scan for `HoldCategory.AGENT_CLOSE`/`HoldCategory.EXPIRY_CLOSE`
    holds past their snapshotted `auto_release_at` deadline. Generic
    infra, reused by any future `Agent.require_release` agent. Same
    30s-loop scheduling convention as `_task_oco_pair_watcher`/
    `_task_trail_stop` above.

    2026-11-23 fix (Part C): widened to also cover `expiry_close` holds
    (`expiry-day-itm-auto-close`'s own HELD rows) — see
    `_AUTO_RELEASE_CATEGORIES`'s own comment. The per-iteration body
    now lives in `_agent_close_auto_release_sweep_once()`, so this
    function is just the sleep/dispatch loop.

    Each HELD row's `auto_release_at` was snapshotted onto `hold_json`
    at STAGE time (`order_hold.hold_record`/`order_hold_gate.record_
    held_order`) — this scan never re-reads a live `Agent.release_
    timeout_minutes`, so a later edit to that setting can never
    retroactively move an already-staged hold's deadline.

    Dispatches through `get_release_handler(category)` — the IDENTICAL
    function the manual `/api/orders/held/{id}/release` route already
    calls. No new release logic, no new row-level claim, no new lock:
    `release_held_order`'s own `.with_for_update()` lock +
    `status != "HELD"` guard already makes a concurrent manual-click-
    vs-scan race resolve safely on its own.

    KILL SWITCH — deliberate deviation from a literal `agent.status ==
    'active'` check, documented here rather than shipped silently: a
    PERSISTENT agent's status transitions to `'cooldown'` immediately
    after every fire (`_cycle_compute_post_fire_status`, agent_engine.py)
    — by the time any plausible `release_timeout_minutes` deadline
    passes, the firing agent would almost always already be in
    `'cooldown'`, not `'active'`. A literal `== 'active'` check would
    therefore make auto-release essentially never fire for a normal
    persistent agent, defeating the whole feature. The kill switch this
    scan actually implements is `agent.status != 'inactive'` — the one
    status an operator reaches by an explicit, deliberate deactivation
    (`routes/agents.py:_age_set_status`). `'cooldown'` and `'completed'`
    are both ordinary engine-driven states, not operator intervention,
    and must not block a release the agent already decided to make when
    it fired. A missing agent row (deleted, or `agent_id` somehow unset)
    also blocks release — fail closed, no agent to check means no
    release.
    """
    import asyncio as _asyncio
    from backend.shared.helpers.settings import get_int

    while True:
        try:
            interval = max(30, get_int("hold.agent_close_auto_release_poll_seconds", 30))
        except Exception:
            interval = 30
        await _asyncio.sleep(interval)
        try:
            await _agent_close_auto_release_sweep_once()
        except Exception as exc:
            logger.warning("[AUTO-RELEASE] sweep iteration failed: %s", exc)
        # 2026-11-24 fix (audit finding #2): separate try/except so a
        # failure in either scan never blocks the other.
        try:
            await _recover_stuck_open_agent_close_rows()
        except Exception as exc:
            logger.warning("[AUTO-RELEASE] stuck-OPEN recovery iteration failed: %s", exc)


async def _snapshot_book_symbols(days: int = 7) -> list[tuple[str, str]]:
    """Return (tradingsymbol, exchange) pairs from recent daily_book rows.

    Queried from DB — survives conn_service restart, Dhan circuit-breaker
    open at boot, or any account being unhealthy. Acts as a cold-start
    backstop so Kite ticker subscriptions are seeded even when all live
    broker fetches return empty.

    ``days`` controls how far back to look. 7 days (the default) covers
    weekends + public holidays so a Monday-morning restart after a long
    weekend still picks up Friday's positions.  Symbols whose most recent
    row is older than ``days`` days are excluded — they represent stale
    closed/expired positions not worth subscribing.

    Exchange fallback per kind:
      * 'holdings'  → NSE  (equity default, matches broker_apis.fetch_holdings)
      * 'positions' → NFO  (F&O/commodity default, matches broker_apis.fetch_positions)
    """
    from backend.api.database import async_session
    from backend.api.models import DailyBook
    from sqlalchemy import select as _sa_select

    cutoff = (timestamp_indian().date() - timedelta(days=days))
    try:
        async with async_session() as session:
            stmt = (
                _sa_select(DailyBook.symbol, DailyBook.exchange, DailyBook.kind)
                .where(
                    DailyBook.kind.in_(["positions", "holdings"]),
                    DailyBook.date >= cutoff,
                )
                .distinct()
            )
            result = await session.execute(stmt)
            rows = result.fetchall()

        pairs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            sym  = str(row.symbol or "").upper().strip()
            exch = str(row.exchange or "").upper().strip()
            kind = str(row.kind or "").lower().strip()
            if not sym:
                continue
            if not exch:
                exch = "NSE" if kind == "holdings" else "NFO"
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
        return pairs
    except Exception as e:
        logger.warning(f"snapshot book symbols: DB query failed: {e}")
        return []


async def _sparkline_collect_watchlist(seen: set, pairs: list) -> None:
    """Collect (symbol, exchange) pairs from watchlist DB rows into *pairs*."""
    try:
        from backend.api.database import async_session
        from backend.api.models import WatchlistItem
        from sqlalchemy import select as sa_select
        from backend.api.routes.watchlist import (
            _resolve_mcx_commodity,
            _resolve_cds_currency,
        )
        async with async_session() as sess:
            rows = (await sess.execute(
                sa_select(WatchlistItem.tradingsymbol, WatchlistItem.exchange)
            )).all()
        for row in rows:
            sym  = (row.tradingsymbol or "").upper().strip()
            exch = (row.exchange or "NSE").upper().strip()
            if not sym:
                continue
            if exch == "MCX" and sym.isalpha() and len(sym) <= 12:
                resolved = await _resolve_mcx_commodity(sym)
                if resolved:
                    sym = resolved.upper().strip()
            elif exch == "CDS" and sym.isalpha() and len(sym) <= 12:
                resolved = await _resolve_cds_currency(sym)
                if resolved:
                    sym = resolved.upper().strip()
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: watchlist query failed: {e}")


def _sparkline_collect_holdings_cached(seen: set, pairs: list, cache_hit) -> None:
    """Collect holdings symbols from the in-process cache (fast path)."""
    try:
        cached_h = cache_hit("holdings")
        if cached_h is not None and getattr(cached_h, "rows", None):
            for row in cached_h.rows:
                sym  = str(getattr(row, "tradingsymbol", "") or "").upper().strip()
                exch = str(getattr(row, "exchange", "") or "NSE").upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: holdings (cached) collect failed: {e}")


def _sparkline_collect_holdings_live(seen: set, pairs: list) -> None:
    """Collect holdings symbols via live broker fetch (cold-start fallback)."""
    try:
        from backend.brokers import broker_apis
        import pandas as pd
        dfs = broker_apis.fetch_holdings()
        df_h = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        if not df_h.empty and "tradingsymbol" in df_h.columns:
            _h_exch = df_h["exchange"] if "exchange" in df_h.columns else pd.Series(["NSE"] * len(df_h))
            for sym_raw, exch_raw in zip(df_h["tradingsymbol"], _h_exch):
                sym  = str(sym_raw or "").upper().strip()
                exch = str(exch_raw or "NSE").upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: holdings (live) collect failed: {e}")


def _sparkline_collect_positions(seen: set, pairs: list, cache_hit) -> None:
    """Collect positions symbols — cached first, then live broker fallback."""
    try:
        cached_p = cache_hit("positions")
        if cached_p is not None and getattr(cached_p, "rows", None):
            for row in cached_p.rows:
                sym  = str(getattr(row, "tradingsymbol", "") or "").upper().strip()
                exch = str(getattr(row, "exchange", "") or "NFO").upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
        else:
            from backend.brokers import broker_apis
            import pandas as pd
            dfs = broker_apis.fetch_positions()
            df_p = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
            if not df_p.empty and "tradingsymbol" in df_p.columns:
                _p_exch = df_p["exchange"] if "exchange" in df_p.columns else pd.Series(["NFO"] * len(df_p))
                for sym_raw, exch_raw in zip(df_p["tradingsymbol"], _p_exch):
                    sym  = str(sym_raw or "").upper().strip()
                    exch = str(exch_raw or "NFO").upper().strip()
                    if sym:
                        key = (sym, exch)
                        if key not in seen:
                            seen.add(key)
                            pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: positions collect failed: {e}")


async def _sparkline_collect_snapshot(seen: set, pairs: list) -> None:
    """Collect symbols from daily_book DB backstop (7-day window)."""
    try:
        snap_pairs = await _snapshot_book_symbols(days=7)
        for key in snap_pairs:
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: snapshot book symbols failed: {e}")


def _sparkline_collect_movers(seen: set, pairs: list) -> None:
    """Collect the mover universe (indices + F&O largecap) into *pairs*."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs
        for key in mover_warm_pairs():
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: mover universe collect failed: {e}")


async def _task_sparkline_warm(state: dict) -> None:
    """
    Pre-populate the sparkline past-close cache at startup and at each
    market segment open so the operator's first Pulse load is free of
    historical_data calls.

    Symbol universe (capped at 300, deduped):
      1. All distinct tradingsymbols in watchlist_items (DB query).
      2. Live holdings tradingsymbols (one broker fetch; equity symbols
         for which sparklines are most commonly shown).
      3. Live positions tradingsymbols (F&O + commodities in the open book).
      4. Backstop: last-known symbols from daily_book (7-day window).
         Ensures Dhan / unhealthy-account symbols subscribe to Kite ticker
         even when the broker circuit-breaker is open at cold-start.

    Positions and holdings come from the same in-process broker call used
    by _task_performance — no extra Kite session or rate-limit budget is
    consumed. Errors (DB unavailable, broker unloaded) skip silently.

    Schedule:
      • Immediately at app startup (async, before sleeping).
      • Once per market-segment open (NSE 09:15 IST, MCX 09:00 IST).
        Waits for the earliest next-open boundary, fires, then waits for
        the next one. One warm per open boundary per day.
    """
    from backend.api.routes.quote import warm_sparkline_cache

    async def _collect_symbols() -> list[tuple[str, str]]:
        """Return deduplicated (tradingsymbol, exchange) pairs from watchlist + book."""
        pairs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        # 1. Watchlist — resolves bare MCX/CDS virtual roots to front-month futures.
        await _sparkline_collect_watchlist(seen, pairs)

        # 2. + 3. Holdings + Positions — prefer the in-process cache populated by
        # _task_performance + the /api/holdings, /api/positions endpoints. Falls
        # through to a direct broker_apis call only when the cache is cold.
        from backend.api.cache import _store as _cache_store
        import time as _t

        def _cache_hit(key: str):
            entry = _cache_store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at > _t.monotonic() and value is not None:
                return value
            return None

        cached_h = _cache_hit("holdings")
        if cached_h is not None and getattr(cached_h, "rows", None):
            _sparkline_collect_holdings_cached(seen, pairs, _cache_hit)
        else:
            # Run in a thread so the blocking broker.holdings() call doesn't
            # freeze the event loop and block on_startup from completing.
            # When Dhan accounts are rate-limited, this can block 60-120 s
            # and prevent uvicorn from binding port 8000 (seen 2026-07-25).
            await asyncio.to_thread(_sparkline_collect_holdings_live, seen, pairs)

        await asyncio.to_thread(_sparkline_collect_positions, seen, pairs, _cache_hit)

        # 4. Backstop: DB snapshot from daily_book (7-day window).
        await _sparkline_collect_snapshot(seen, pairs)

        # 5. Mover universe — indices + F&O largecap + NIFTY midcap + smallcap.
        _sparkline_collect_movers(seen, pairs)

        # Hard cap: operator's book is never truncated. Movers fill remaining
        # capacity up to the 300-symbol ceiling.
        from backend.shared.helpers.mover_universe import mover_warm_pairs as _mwp
        _mover_set = set(_mwp())
        book_pairs  = [p for p in pairs if p not in _mover_set]
        mover_pairs = [p for p in pairs if p in _mover_set]
        cap         = 300
        remaining   = max(0, cap - len(book_pairs))
        return book_pairs + mover_pairs[:remaining]

    async def _register_universe_with_ticker(
        symbols: list[tuple[str, str]],
        label: str,
    ) -> int:
        """Resolve tokens for all universe symbols and register them in the
        ticker's local sym→token map.  This ensures `_token_to_sym.get(tok)`
        returns a valid sym string in `_poll_loop`, so SSE tick payloads carry
        a non-empty `sym` field and the frontend never drops them.

        Processes all symbols in chunks of 50 (matching the per-tick cap) but
        runs ALL chunks sequentially at startup — no budget concern here since
        this is a one-time registration, not a hot path.

        Returns the count of newly-registered symbols."""
        try:
            from backend.brokers.kite_ticker import get_ticker as _gt
            from backend.api.routes.quote import _resolve_token_for_sym as _rts
            _tk = _gt()
            need = [
                (sym, exch) for sym, exch in symbols
                if not _tk.has_sym(sym)
            ]
            if not need:
                logger.info(
                    f"sparkline warm: ticker universe registration ({label}) — "
                    f"all {len(symbols)} symbols already registered"
                )
                return 0
            registered = 0
            chunk_size = 50
            for i in range(0, len(need), chunk_size):
                chunk = need[i : i + chunk_size]
                try:
                    toks = await asyncio.gather(
                        *(_rts(s, e) for s, e in chunk),
                        return_exceptions=True,
                    )
                    batch = [
                        (tok, sym)
                        for (sym, _exch), tok in zip(chunk, toks)
                        if tok is not None and not isinstance(tok, BaseException)
                    ]
                    if batch:
                        _tk.subscribe_with_sym(batch)
                        registered += len(batch)
                except Exception as _ce:
                    logger.debug(
                        f"sparkline warm: ticker register chunk {i} failed: {_ce}"
                    )
            logger.info(
                f"sparkline warm: ticker universe registration ({label}) — "
                f"{registered}/{len(need)} newly registered "
                f"(universe={len(symbols)})"
            )
            return registered
        except Exception as e:
            logger.warning(f"sparkline warm: ticker universe registration failed: {e}")
            return 0

    async def _do_warm(label: str) -> int:
        logger.info(f"sparkline warm: starting ({label})")
        # OOM guard: instruments_store Tier 1 must be warm before calling
        # warm_sparkline_cache. When Tier 1 is cold, _qt_warm_build_token_map
        # falls through to _qt_broker_token_map (Tier 3: 6-exchange sequential
        # broker download, 5-6GB peak RSS) → OOM kill. Skip the warm and return
        # 0 so the retry loop can decide whether to attempt again. Tier 1 is
        # populated when a user visits the options chain or when instruments_store
        # is seeded from DB after a prior-run write-back.
        try:
            from backend.api.routes.quote import _qt_read_instr_store_tier1
            today_str = timestamp_indian().strftime("%Y-%m-%d")
            if _qt_read_instr_store_tier1(today_str) is None:
                logger.info(
                    f"sparkline warm: {label} — instruments_store Tier 1 cold, "
                    "deferring to avoid OOM"
                )
                return 0
        except Exception:
            pass
        try:
            symbols = await _collect_symbols()
            # Register all universe symbols in the ticker's sym→token map
            # BEFORE warming the sparkline cache.  This closes the gap where
            # the mmap poller ships `sym: ""` for tokens not yet known to the
            # main API process, causing the frontend to drop tick payloads and
            # cells to flicker between live and close_price.
            await _register_universe_with_ticker(symbols, label)
            count = await warm_sparkline_cache(symbols, days=5)
            logger.info(f"sparkline warm: {label} complete — {count} symbols cached")
            return count
        except Exception as e:
            logger.error(f"sparkline warm: {label} failed: {e}")
            return 0

    async def _do_warm_with_retry(label: str) -> None:
        """Startup variant — if the first warm cycle returns 0 symbols
        (broker not loaded yet, DB unavailable, full rate-limit storm),
        schedule one retry after 60 s. Without this, a transient startup
        failure leaves the cache cold until the next segment-open boundary
        (up to ~12 hours away on a weekend deploy) and the first operator
        page-load pays the full cold-miss cost for every sparkline."""
        count = await _do_warm(label)
        if count > 0:
            return
        logger.warning(
            f"sparkline warm: {label} produced 0 cached symbols — "
            "retrying in 60s"
        )
        await asyncio.sleep(60)
        retry = await _do_warm(f"{label}-retry")
        if retry == 0:
            logger.warning(
                f"sparkline warm: {label}-retry also produced 0 cached "
                "symbols — leaving cache cold until next boundary"
            )

    # Startup warm removed 2026-08-12: fire-and-forget _do_warm_with_retry at T+0
    # triggered _qt_broker_token_map (6-exchange sequential broker download,
    # 5-6GB peak RSS) → OOM kill loop before on_startup completed and port bound.
    # Sparklines warm lazily: _do_warm guards on instruments_store Tier 1 so
    # the broker download only fires after a user visit populates the cache
    # from DB, never at raw process startup.
    logger.info("sparkline warm: startup warm disabled (OOM guard)")

    # ── Then at each market-segment open boundary + daily IST midnight ───────
    #
    # Three boundary types per day:
    #   - 00:30 IST  "midnight"   — fires right after the date rolls so the
    #                                next operator glance (overnight, pre-
    #                                market, weekend) reads from a hot
    #                                cache. Without this, the cache evicts
    #                                at midnight and stays empty until the
    #                                09:00 MCX-open warm — every
    #                                /api/quotes/sparkline call between
    #                                those hours triggers ~30-100 lazy
    #                                per-symbol historical_data fetches.
    #                                The 30-minute offset gives Kite a few
    #                                minutes to settle yesterday's final
    #                                daily aggregate (last bar reliably
    #                                shows YESTERDAY's close, not today
    #                                pre-market).
    #   - 09:00 IST  "commodity"  — MCX session open
    #   - 09:15 IST  "equity"     — NSE session open
    #
    # All three trigger warm_sparkline_cache which pre-fills ohlcv_store
    # (past daily closes) and intraday_store (today's 30-min bars) via the
    # persistence pipeline.
    segments = _get_segments()
    seg_warm_dates: dict[str, date | None] = {s['name']: None for s in segments}
    midnight_warm_date: date | None = None

    _MIDNIGHT_HH, _MIDNIGHT_MM = 0, 30

    while True:
        # Re-read segments on every loop iteration so config changes land.
        segments = _get_segments()
        now  = timestamp_indian()
        today = now.date()

        # Find the soonest next-warm boundary — earliest of all segment
        # opens AND the daily 00:30 IST midnight boundary. A boundary
        # fires once per day when the clock crosses it.
        next_fire: datetime | None = None
        for seg in segments:
            open_dt = now.replace(
                hour=seg['hours_start'].hour,
                minute=seg['hours_start'].minute,
                second=0, microsecond=0,
            )
            if now >= open_dt:
                open_dt = open_dt + timedelta(days=1)
            if next_fire is None or open_dt < next_fire:
                next_fire = open_dt

        midnight_dt = now.replace(
            hour=_MIDNIGHT_HH, minute=_MIDNIGHT_MM,
            second=0, microsecond=0,
        )
        if now >= midnight_dt:
            midnight_dt = midnight_dt + timedelta(days=1)
        if next_fire is None or midnight_dt < next_fire:
            next_fire = midnight_dt

        if next_fire is None:
            # No segments configured AND no midnight — sleep and retry.
            await asyncio.sleep(3600)
            continue

        sleep_s = (next_fire - now).total_seconds()
        logger.info(
            f"sparkline warm: sleeping {sleep_s / 3600:.1f}h until "
            f"next boundary at {next_fire.strftime('%H:%M')} IST"
        )
        await asyncio.sleep(max(sleep_s, 1))

        # Identify which boundary(ies) just fired. Warm once per
        # boundary per IST date.
        now   = timestamp_indian()
        today = now.date()

        # Daily midnight warm — only fires once per IST date and only
        # after 00:30. Doesn't depend on segments being configured.
        midnight_dt_now = now.replace(
            hour=_MIDNIGHT_HH, minute=_MIDNIGHT_MM,
            second=0, microsecond=0,
        )
        if now >= midnight_dt_now and midnight_warm_date != today:
            midnight_warm_date = today
            from backend.shared.helpers.utils import is_engine_idle
            if is_engine_idle():
                logger.info("sparkline warm: skipped daily-midnight — engine idle (dev)")
            else:
                await _do_warm("daily-midnight")

        # Per-segment opens — warm once per segment per IST date.
        for seg in segments:
            if seg_warm_dates[seg['name']] == today:
                continue
            open_dt = now.replace(
                hour=seg['hours_start'].hour,
                minute=seg['hours_start'].minute,
                second=0, microsecond=0,
            )
            if now >= open_dt:
                seg_warm_dates[seg['name']] = today
                if is_engine_idle():
                    logger.info(f"sparkline warm: skipped {seg['name']}-open — engine idle (dev)")
                    continue
                await _do_warm(f"{seg['name']}-open")


# ── Ticker watchdog ──────────────────────────────────────────────────────
#
# Failover for the KiteTicker WebSocket. Runs every 30s. If the ticker is
# started but has been disconnected for > FAILOVER_THRESHOLD seconds, picks
# the next eligible Kite account (historical_data_enabled = True, not the
# currently-bound account, not in a 5-min do-not-retry cool-off) and
# restarts the ticker against it. Previously-subscribed tokens carry over.
# When the failed account recovers + its cool-off expires, we don't bounce
# back automatically — the new account stays primary until ITS WebSocket
# breaks. Operator can force a re-assign by adjusting the
# connections.sparkline_account setting + restarting.
# Per-incident alert state for _task_ticker_watchdog.  Lives in-memory only —
# a process restart is itself a recovery event so resetting is correct.
_ticker_alert_state: dict = {
    "alert_active":    False,  # True while we are in a "no eligible account" incident
    "last_alerted_at": 0.0,   # unix ts of the most recent Telegram ping
    "incident_start":  0.0,   # unix ts when the current incident began
}


async def _watchdog_deferred_recycle() -> None:
    """Execute HARD-mode deferred ticker recycle if the flag is pending."""
    try:
        from backend.api.persistence.runtime_state import consume_ticker_reset_pending
        from backend.brokers.kite_ticker import get_ticker as _get_ticker
        if consume_ticker_reset_pending():
            try:
                _get_ticker().recycle()
                logger.info("ticker watchdog: ran deferred HARD-mode recycle")
            except Exception as e:
                logger.warning(f"ticker watchdog: deferred HARD-mode recycle failed: {e}")
    except Exception as e:
        logger.warning(f"ticker watchdog: pending-flag check failed: {e}")


async def _watchdog_check_market_open(
    holiday_cache: dict,
    holiday_year_ref: list,
    fetch_holidays: object,
) -> bool:
    """Refresh holiday cache if needed and return True if any segment is open."""
    now = timestamp_indian().replace(tzinfo=None)
    segments = _get_segments()
    if holiday_year_ref[0] != now.year:
        holiday_cache.clear()
        holiday_year_ref[0] = now.year
    for seg in segments:
        exch = seg['holiday_exchange']
        if exch not in holiday_cache:
            try:
                holiday_cache[exch] = await asyncio.to_thread(fetch_holidays, exch)  # type: ignore[operator]
            except Exception:
                holiday_cache[exch] = set()
    # Pre-fetch special sessions off the event loop before the generator runs.
    special_sessions: dict[str, list] = {}
    for seg in segments:
        exch = seg['holiday_exchange']
        if exch not in special_sessions:
            try:
                special_sessions[exch] = await asyncio.to_thread(
                    _fetch_special_sessions_safe, exch
                )
            except Exception:
                special_sessions[exch] = []
    # 2026-10-20 fix (Defect 2 unification) — thread evening_open_on_holidays=
    # from the real market_segments YAML block (via _yaml_segment_for_gate)
    # through to is_market_open. Previously missing entirely, so an MCX
    # evening session on an equity holiday always read closed regardless
    # of the pre-fetched special_sessions. Deliberately does NOT pass
    # the sessions kwarg — `seg['hours_start']`/`seg['hours_end']` are this gate's
    # own `exchange_schedule`-sourced window (today the recurring default,
    # but a future per-date override row — e.g. a DST-adjusted MCX close,
    # or a Muhurat session — is read from the SAME source); overriding
    # with the YAML's static sessions list would silently discard that
    # per-date accuracy.
    return any(
        is_market_open(
            now,
            holiday_cache.get(seg['holiday_exchange'], set()),
            seg['hours_start'],
            seg['hours_end'],
            exchange=seg['holiday_exchange'],
            evening_open_on_holidays=bool(
                _yaml_segment_for_gate(seg['holiday_exchange']).get("evening_open_on_holidays", False)
            ),
            special_sessions=special_sessions.get(seg['holiday_exchange'], []),
        )
        for seg in segments
    )


async def _watchdog_handle_recovery(ticker: object, status: dict) -> None:
    """Send a recovery alert when a previously-degraded ticker reconnects.

    2026-11 alert-identity audit fix — the body used to add its own
    "TickerWatchdog{branch_tag} — recovered" title line and a
    "Time: {ts}" line on top of the shared header's own
    "Source: Ticker watchdog" identity + timestamp
    (`_render_deploy_sync`/`format_notification_header()`, called by the
    renderer, never by this producer) — duplicating both. The body now
    carries only the actual message content, matching the established
    `_ds_tick_draft_sweep` precedent (its body also carries no
    branch_tag — verified: `format_notification_header()` itself has no
    branch concept at all; only `dispatch_payload()`'s separate
    rich-alert/summary flow computes one). A non-main branch therefore
    no longer shows a `[branch]` marker on this specific alert, same as
    `draft-sweep-alert` already doesn't — flagged here, not silently
    dropped, in case an operator wants it back as body content later.
    """
    _ticker_alert_state["alert_active"] = False
    now_ts = _time.time()
    duration_min = int((now_ts - _ticker_alert_state["incident_start"]) / 60)
    from backend.shared.helpers.utils import mask_account
    raw_acct = status.get("account", ticker.current_account() or "?")  # type: ignore[union-attr]
    connected_acct = mask_account(raw_acct) if raw_acct and raw_acct != "?" else "?"
    msg = (
        f"Ticker connected on {connected_acct}\n"
        f"Duration of incident: {duration_min} min"
    )
    logger.info(f"ticker watchdog: recovered on {connected_acct} after {duration_min} min")
    try:
        # 2026-10 audit fix: `_alert_route()` (the old config-driven
        # alert dispatcher) was deleted (commit 83dfd346) and this call
        # site was missed. Routed through the log-record + event-agent
        # pipeline (TICKER_RECOVERED_AGENT). Previously had NO try/except
        # at all — a failure here (e.g. a future alert-pipeline change)
        # would have propagated straight into the ticker watchdog loop.
        logger.info(
            "[TICKER-RECOVERED] %s", msg,
            # "alert" added additively (2026-10-25 tag-unification) so
            # TICKER_RECOVERED_AGENT's condition (now tag="alert") matches.
            # 2026-11-06 (operator SSOT instruction) — a literal process
            # name, not a fake-agent lookup: no known trigger.
            extra={"tags": ["broker", "alert"], "alert_event": "ticker_recovered",
                   "title": "Ticker recovered", "body": msg,
                   "source_type": "process", "source_name": "Ticker watchdog"},
        )
    except Exception as _alert_err:
        logger.debug(f"ticker-recovered alert record failed: {_alert_err}")


def _watchdog_select_failover(
    eligible: list,
    current: Optional[str],
    ticker: object,
    failover_cooloff_s: float,
) -> Optional[tuple[str, str, str]]:
    """Return (acct, api_key, access_token) for the next eligible failover account, or None."""
    for b in eligible:
        acct = getattr(b, "account", "") or ""
        if not acct or acct == current:
            continue
        if ticker.is_account_in_failover_cooloff(acct, failover_cooloff_s):  # type: ignore[union-attr]
            continue
        kc = getattr(b, "_conn", None) or getattr(b, "kite", None)
        api_key = getattr(kc, "api_key", None)
        access_token = (
            getattr(kc, "_access_token", None)
            or getattr(kc, "access_token", None)
        )
        if api_key and access_token:
            return (acct, api_key, access_token)
    return None


def _bg_build_degraded_msg(
    ticker: object,
    eligible: list,
    current: Optional[str],
    is_refire: bool,
) -> str:
    """Build the alert body for a ticker-degraded incident.

    2026-11 alert-identity audit fix — this used to add its own
    "TickerWatchdog{branch_tag} — degraded" title line and a
    "Time: {ts}" line on top of the shared header's own
    "Source: Ticker watchdog" identity + timestamp
    (`_render_deploy_sync`/`format_notification_header()`, called by the
    renderer, never by this producer) — duplicating both. The body now
    carries only the actual message content, matching the established
    `_ds_tick_draft_sweep` precedent (its body also carries no
    branch_tag — verified: `format_notification_header()` itself has no
    branch concept at all; only `dispatch_payload()`'s separate
    rich-alert/summary flow computes one). A non-main branch therefore
    no longer shows a `[branch]` marker on this specific alert, same as
    `draft-sweep-alert` already doesn't — flagged here, not silently
    dropped, in case an operator wants it back as body content later.
    """
    from backend.shared.helpers.utils import mask_account
    disconnected_s = ticker.seconds_since_disconnect()  # type: ignore[union-attr]
    acct_list = ", ".join(
        mask_account(b_acct) for b in eligible
        if (b_acct := getattr(b, "account", "") or "")
    ) or "?"
    current_masked = mask_account(current) if current else "?"
    refire_note = " (re-alert)" if is_refire else ""
    return (
        f"Degraded{refire_note}: both Kite accounts in failover cool-off.\n"
        f"Disconnect: {current_masked} → {acct_list} (all blocked)\n"
        f"Sparkline degrading to broker.ltp() polling.\n"
        f"Disconnected for: {disconnected_s:.0f}s"
    )


async def _watchdog_alert_degraded(
    ticker: object,
    eligible: list,
    current: Optional[str],
    alert_refire_s: float,
) -> None:
    """Fire (or re-fire) the degraded alert when all accounts are blocked."""
    now_ts = _time.time()
    should_alert = (
        not _ticker_alert_state["alert_active"]
        or (now_ts - _ticker_alert_state["last_alerted_at"]) > alert_refire_s
    )
    if not should_alert:
        return
    if not _ticker_alert_state["alert_active"]:
        _ticker_alert_state["alert_active"] = True
        _ticker_alert_state["incident_start"] = now_ts
    _ticker_alert_state["last_alerted_at"] = now_ts
    is_refire = _ticker_alert_state["last_alerted_at"] != _ticker_alert_state["incident_start"]
    msg = _bg_build_degraded_msg(ticker, eligible, current, is_refire)
    disconnected_s = ticker.seconds_since_disconnect()  # type: ignore[union-attr]
    logger.warning(
        f"ticker watchdog: no eligible failover account "
        f"(current={current or '?'}, disconnected_s={disconnected_s:.0f}) — "
        f"continuing to wait for primary to recover"
    )
    try:
        # 2026-10 audit fix: `_alert_route()` (the old config-driven
        # alert dispatcher) was deleted (commit 83dfd346) and this call
        # site was missed. Routed through the log-record + event-agent
        # pipeline (TICKER_DEGRADED_AGENT). Previously had NO try/except
        # at all — a failure here would have propagated straight into
        # the ticker watchdog loop.
        logger.warning(
            "[TICKER-DEGRADED] %s", msg,
            # "alert" added additively (2026-10-25 tag-unification) so
            # TICKER_DEGRADED_AGENT's condition (now tag="alert") matches.
            # 2026-11-06 (operator SSOT instruction) — a literal process
            # name, not a fake-agent lookup: no known trigger.
            extra={"tags": ["broker", "alert"], "alert_event": "ticker_degraded",
                   "title": "Ticker degraded", "body": msg,
                   "source_type": "process", "source_name": "Ticker watchdog"},
        )
    except Exception as _alert_err:
        logger.debug(f"ticker-degraded alert record failed: {_alert_err}")


def _bg_watchdog_reset_alert_state() -> None:
    """Clear the ticker-alert incident state when markets are closed."""
    if _ticker_alert_state["alert_active"]:
        _ticker_alert_state["alert_active"] = False
        _ticker_alert_state["incident_start"] = 0.0
        _ticker_alert_state["last_alerted_at"] = 0.0


async def _bg_watchdog_failover_or_alert(
    ticker: object,
    get_brokers,
    failover_cooloff_s: float,
    alert_refire_s: float,
) -> None:
    """Attempt ticker failover; fall back to degraded alert if no account available."""
    try:
        eligible = get_brokers()
    except Exception as e:
        logger.warning(f"ticker watchdog: eligible-broker lookup failed: {e}")
        return
    current = ticker.current_account()  # type: ignore[union-attr]
    next_kc = _watchdog_select_failover(eligible, current, ticker, failover_cooloff_s)
    if not next_kc:
        await _watchdog_alert_degraded(ticker, eligible, current, alert_refire_s)
        return
    acct, api_key, access_token = next_kc
    ok = ticker.restart_with_account(api_key, access_token, acct)  # type: ignore[union-attr]
    if ok:
        logger.info(f"ticker watchdog: failover OK → {acct}")
    else:
        logger.warning(f"ticker watchdog: failover to {acct} did not start")


async def _bg_watchdog_one_cycle(
    get_ticker,
    get_historical_brokers,
    failover_threshold_s: float,
    failover_cooloff_s: float,
    alert_refire_s: float,
) -> None:
    """Single watchdog poll: check ticker health and act if disconnected too long."""
    ticker = get_ticker()
    status = ticker.status()
    # Watchdog applies only to a ticker that's STARTED but has
    # been disconnected longer than the threshold. A ticker that
    # never started is the warm task's job to recover.
    if not status.get("started"):
        return
    if status.get("connected"):
        if _ticker_alert_state["alert_active"]:
            await _watchdog_handle_recovery(ticker, status)
        return  # healthy
    if ticker.seconds_since_disconnect() < failover_threshold_s:
        return  # within KiteTicker's own retry window
    await _bg_watchdog_failover_or_alert(
        ticker, get_historical_brokers,
        failover_cooloff_s, alert_refire_s,
    )


async def _watchdog_cutover_heal_loop(get_ticker, interval_s: float) -> None:
    """Conn-service-mode body of ``_task_ticker_watchdog``.

    Every ``interval_s`` seconds, heal the local ``MmapTickReader`` poll
    task via ``check_and_heal()``. Sleeps first (matching the direct-mode
    loop) so startup gets a full interval before the first check. Runs
    until cancelled — never returns on its own, since `_supervised`
    restarts a coroutine that returns with no delay, which would starve
    the event loop and prevent on_startup from completing (port 8000
    never binds).

    Skips the heal while the engine is idle (dev, no active mode picked)
    — ``_start_kite_ticker`` deliberately never calls ``start()`` in that
    state (see its own ``is_engine_idle()`` gate), so a poll task that's
    `None` there is the INTENDED state, not a failure to heal. Without
    this gate, this loop would resurrect a reader the app chose not to
    start, firing a false CRITICAL on every idle dev boot.

    Also skips the heal entirely on a day with no calendar-gated connect
    established yet (2026-10-24, ``ticker_connected_today()`` — a pure
    in-process flag read, zero I/O) — "if you don't have a connection,
    you don't need to test for its health". This is a LOCAL-only
    decision: the real upstream KiteTicker WebSocket in conn-service mode
    lives in `conn_service` (`backend/brokers/service/`), a separate
    process this file does not control and does not gate — the residual
    risk is that conn_service connects on a day this process's own
    calendar verdict reads closed (a genuine calendar/DB disagreement,
    which the fail-safe-to-connect design keeps narrow and bounded to
    days with no real trading anyway). `ticker_connected_today()` flips
    True the instant any of the three connect call sites (app.py startup,
    SessionGuard catch-up, or the main loop's own recheck tick) actually
    connects, so this loop resumes healing within one `interval_s` cycle.
    """
    from backend.shared.helpers.utils import is_engine_idle
    while True:
        try:
            await asyncio.sleep(interval_s)
            if not is_cutover_on():
                return
            if not ticker_connected_today():
                # Status-only calendar refresh (2026-10-24 bug fix) —
                # this loop ticks at all hours, unlike the 08:00-23:30
                # connect ticks, so it's the right place to keep the
                # broker-health `idle` badge accurate on a confirmed
                # non-trading day. Never connects anything — see the
                # function's own docstring.
                try:
                    await _ticker_calendar_refresh_idle_status(timestamp_indian().date())
                except Exception:
                    logger.exception("ticker watchdog: calendar idle-status refresh failed")
                continue
            if is_engine_idle():
                continue
            get_ticker().check_and_heal()
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("ticker watchdog: mmap heal check failed")


async def _task_ticker_watchdog(state: dict) -> None:
    CHECK_INTERVAL_S    = 30.0   # how often to poll ticker.status()
    # Raised from 60s in BG to absorb one full Twisted reconnect cycle.
    # KiteTicker's internal exponential backoff can reach 60–120s; with
    # the old 60s window, the second watchdog tick could trigger a
    # failover stop() exactly as Twisted was about to reconnect, killing
    # the recovery and pointlessly restarting on a different account.
    FAILOVER_THRESHOLD_S = 90.0  # how long disconnected before we fail over
    FAILOVER_COOLOFF_S  = 300.0  # don't retry a failed account for 5 min
    ALERT_REFIRE_S      = 1800.0  # re-alert after 30 min of sustained degradation

    from backend.brokers.kite_ticker import get_ticker
    from backend.brokers.registry import get_historical_brokers
    from backend.brokers.broker_apis import fetch_holidays

    # Per-watchdog holiday cache keyed by year so off-hours gating doesn't
    # hammer nseindia.com every 30 s. Refreshes naturally at year rollover.
    _wd_holiday_cache: dict = {}
    _wd_holiday_year_ref: list = [None]  # mutable container for year tracking

    # Cutover branch — when KiteTicker lives in conn_service:
    #   • upstream WS health (the real KiteTicker connection to the
    #     broker) is conn_service's job — it has its own watchdog, and
    #     failover-stop / restart-with-account calls on a MmapTickReader
    #     would be no-ops anyway; get_historical_brokers() would also
    #     return the conn_service account list, which would emit false
    #     "degraded" Telegram alerts every 30min during market hours.
    #     None of that is checked here — deliberately not dead code,
    #     just not this process's concern.
    #   • local forwarder health (the MmapTickReader poll task that
    #     tails /dev/shm/ramboq_ticks and republishes to the local SSE
    #     bus) IS this process's concern — nothing else supervises it —
    #     so it IS checked here, every cycle, via check_and_heal().
    if is_cutover_on():
        await _watchdog_cutover_heal_loop(get_ticker, CHECK_INTERVAL_S)
        return

    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_S)

            # Calendar-gated skip (2026-10-24) — the very first, cheapest
            # step: a pure in-process flag read, zero I/O, zero broker
            # call. "If you don't have a connection, you don't need to
            # test for its health" — on a day nothing has connected yet
            # (calendar-closed, or simply not yet 08:00), this tick does
            # NO broker/connection-inspection work at all, not even the
            # deferred-recycle consumption or the market-open probe below
            # (which can itself trigger a live `probe_market_active` call
            # via `is_trading_day()` on a calendar-closed day — exactly
            # the broker-check work this skip exists to eliminate).
            # `ticker_connected_today()` flips True the instant a connect
            # actually happens, so this loop resumes real checks within
            # one 30s cycle of that.
            if not ticker_connected_today():
                # Status-only calendar refresh (2026-10-24 bug fix) —
                # keeps the broker-health `idle` badge accurate on a
                # confirmed non-trading day even though this tick
                # otherwise does zero broker/connection-inspection work
                # here (see the comment block above). The verdict
                # lookup itself is DB/config-only (holidays + special
                # sessions), never a live broker call — see
                # `_ticker_calendar_verdict()`'s own docstring — so this
                # does not reintroduce the broker-check work the skip
                # above exists to eliminate. Never connects anything —
                # see `_ticker_calendar_refresh_idle_status()`'s own
                # docstring.
                try:
                    await _ticker_calendar_refresh_idle_status(timestamp_indian().date())
                except Exception:
                    logger.exception("ticker watchdog: calendar idle-status refresh failed")
                continue

            await _watchdog_deferred_recycle()

            from backend.shared.helpers.utils import is_engine_idle
            if is_engine_idle():
                continue

            any_open = await _watchdog_check_market_open(
                _wd_holiday_cache, _wd_holiday_year_ref, fetch_holidays
            )
            if not any_open:
                _bg_watchdog_reset_alert_state()
                continue

            await _bg_watchdog_one_cycle(
                get_ticker, get_historical_brokers,
                FAILOVER_THRESHOLD_S, FAILOVER_COOLOFF_S, ALERT_REFIRE_S,
            )

        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("ticker watchdog: unexpected error")


def _visitor_report_send_telegram_today(weekday: int) -> bool:
    """True exactly once per week — operator: "the visitor alert should
    happen once in a week on weekend". `weekday` is Python's
    `date.weekday()` convention (Monday=0 ... Sunday=6). Sunday was
    chosen as the single firing day (end of the traffic week); the
    underlying daily report-write/upsert is unaffected by this gate —
    see `_task_visitor_log_daily`'s own call site comment."""
    return weekday == 6


async def _task_visitor_log_daily() -> None:
    """
    Parse the day's nginx access.log once per day at 23:35 IST — five
    minutes after MCX closure (23:30 IST). Reporting at end-of-trading-day
    aligns the visitor digest with the operator's mental model of a
    trading session rather than the UTC calendar day.

    Upserts visitor_log, writes a markdown report, and sends the
    summary block to Telegram (gated by is_enabled('telegram')).
    The task fires immediately on startup with a 60-second delay to let
    DB init complete, then sleeps until the next 23:35 IST.
    """
    from backend.shared.helpers.utils import is_enabled

    await asyncio.sleep(60)  # let DB init settle

    async def _run_once(send_telegram: bool = True) -> None:
        from backend.shared.helpers.utils import is_enabled
        if not is_enabled('visitor_report'):
            return
        try:
            # Use `arun_daily` (the async variant) directly so the
            # call runs on this task's event loop — asyncpg's pool is
            # bound to this loop. The prior path `await _run(run_daily)`
            # offloaded to a worker thread which then created its own
            # loop via asyncio.run; the resulting connection was on a
            # different loop than the upsert futures expected, producing
            # the chronic "Future attached to a different loop" errors
            # py-spy + log review caught.
            from backend.scripts.visitor_report import arun_daily
            report_path = await arun_daily()
            logger.info(f"Background: visitor log report → {report_path}")

            branch = config.get("deploy_branch", "main")
            branch_tag = f" [{branch}]" if branch != "main" else ""

            if send_telegram:
                try:
                    # 2026-10 audit fix: `_alert_route()` (the old config-driven
                    # alert dispatcher) was deleted (commit 83dfd346) and
                    # this call site was missed. Routed through the
                    # log-record + event-agent pipeline
                    # (VISITOR_REPORT_AGENT, "telegram_info" channel —
                    # same dedicated RamboQuant-alerts channel the old
                    # `telegram: info` routing config used).
                    # 2026-10 plain-text reversal: `summary_for_telegram()`
                    # builds real HTML (<b> labels, &amp;/&lt;/&gt;
                    # entity-escaped values) — that was fine while
                    # Telegram used parse_mode=HTML, but with no parse
                    # mode it would show the literal tags/entities.
                    # `_summary_text()` is the pre-existing plain-text
                    # sibling (previously only "telegram fallback when
                    # the HTML build fails" — now the primary path here).
                    from backend.scripts.visitor_report import _summary_text
                    tg_body = _summary_text(report_path)
                    msg = f"Visitors{branch_tag}\n{tg_body}"
                    logger.info(
                        "[VISITOR-REPORT] %s", msg,
                        # "alert" added additively (2026-10-25 tag-unification)
                        # so VISITOR_REPORT_AGENT's condition (now
                        # tag="alert") matches.
                        # 2026-11-06 (operator SSOT instruction) — a
                        # literal process name, not a fake-agent lookup:
                        # no known trigger.
                        extra={"tags": ["visitor", "alert"], "alert_event": "visitor_report",
                               "title": "Visitor report", "body": msg,
                               "source_type": "process", "source_name": "Visitor report"},
                    )
                except Exception as tg_err:
                    logger.warning(f"Background: visitor log alert failed: {tg_err}")
            # Operator request (Jun 2026): visitor reports ship to the
            # RamboQuant alerts Telegram channel only — no email. The
            # full markdown report stays on disk at .log/visitors-<date>.md
            # for any audit needs.
        except Exception as e:
            logger.error(f"Background: visitor log daily run failed: {e}")

    # Startup catch-up — refresh the markdown report on disk so an
    # operator who SSHs in mid-day sees today's data. The Telegram
    # dispatch is SUPPRESSED here so every redeploy doesn't fire a
    # visitor alert (operator: "why every deployment is creating
    # visitor alert"). The Telegram dispatch happens only on the
    # scheduled 23:35 IST run below.
    await _run_once(send_telegram=False)

    while True:
        # Daily at visitors.report_time_ist (default 23:35 IST — five min
        # after MCX closes at 23:30 IST so the day's commodity-session
        # traffic is fully captured). Re-read the setting on every
        # iteration so live edits via /admin/settings take effect on the
        # next scheduling cycle.
        from backend.shared.helpers.settings import get_string
        time_str = get_string("visitors.report_time_ist", "23:35")
        try:
            hh_s, mm_s = time_str.split(":", 1)
            hh, mm = int(hh_s), int(mm_s)
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ValueError(f"out-of-range: {time_str}")
        except (ValueError, AttributeError) as parse_err:
            logger.warning(
                f"Background: visitor log report_time_ist={time_str!r} is "
                f"invalid ({parse_err}); falling back to 23:35"
            )
            hh, mm = 23, 35
        now = timestamp_indian()
        next_run = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"Background: visitor log task sleeping {sleep_s/3600:.1f}h "
            f"until {hh:02d}:{mm:02d} IST"
        )
        await asyncio.sleep(sleep_s)
        # 2026-10-31 — operator: "the visitor alert should happen once
        # in a week on weekend". The underlying report (markdown on
        # disk + visitor_log upsert) still runs every day — it is real,
        # ongoing audit data, not alert noise, and the pre-existing
        # comment above already established that rationale. Only the
        # TELEGRAM send is now gated to once a week, via
        # `_visitor_report_send_telegram_today`. `next_run` (the real
        # fire instant, not a fresh `.now()` re-read that could have
        # drifted past midnight during the sleep above) decides the day.
        await _run_once(send_telegram=_visitor_report_send_telegram_today(next_run.weekday()))


async def _apply_retention(
    session,
    table: str,
    ts_col: str,
    days: int,
    extra_where: str = "",
) -> int:
    """Single-statement DELETE with a time-based cutoff.

    Canonical helper used by every daily retention task so the
    pattern stays consistent and adding a new table is one line.

    Args:
        session:     Active async SQLAlchemy session (already open).
        table:       Bare table name (e.g. ``"audit_log"``).
        ts_col:      Timestamp column name (e.g. ``"created_at"``).
        days:        Rows older than this many days are deleted.
        extra_where: Optional additional SQL predicate (AND-joined),
                     e.g. ``"AND sim_mode = true"``.  Caller is
                     responsible for safe values (no user input here).

    Returns:
        Number of rows deleted (≥ 0).
    """
    from sqlalchemy import text as _text
    where = f"{ts_col} < now() - interval '{days} days'"
    if extra_where:
        where = f"{where} {extra_where}"
    res = await session.execute(_text(f"DELETE FROM {table} WHERE {where}"))
    return res.rowcount if res.rowcount >= 0 else 0


async def _task_purge_persistence_caches() -> None:
    """Daily 03:10 IST — purge stale rows from persistence-layer and
    operational tables.

    Scheduled 10 minutes after `_task_sim_cleanup` (which runs at 03:00 IST)
    so the two DELETE-heavy tasks don't compete for the connection pool at
    the same instant. mcp_audit cleanup at 03:15 stays clear of both.

    Persistence-layer tables
    ────────────────────────
    ohlcv_daily:          rows older than 5 years (immutable; 5y covers all UI ranges).
    instruments_snapshot: rows older than 7 days (latest snapshot sufficient;
                          anything older can be re-fetched if needed — keeps table tiny).
    holidays_snapshot:    no purge (years are tiny + useful for backtest of any year).
    intraday_bars:        rows older than 90 days (intraday rarely queried beyond 3 months).
    movers_snapshots:     rows older than 7 days (off-hours fallback; one row per day).

    Operational tables added in retention-audit sweep (Jun 2026)
    ────────────────────────────────────────────────────────────
    algo_events:          write-only diagnostic journal; rows older than
                          ``retention.algo_events_days`` (default 30) dropped.
                          184K rows at audit time → first run reclaims ~25 MB.
    algo_order_events:    per-order timeline; rows older than
                          ``retention.algo_order_events_days`` (default 90)
                          dropped.  Covers every UI query window.
    auth_tokens:          one-time verify/reset tokens; expired rows older than
                          ``retention.auth_tokens_days`` (default 7) beyond
                          their expiry are dropped.  Active tokens are untouched
                          regardless of created_at.
    """
    from sqlalchemy import text
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _run_once():
        # Fixed-horizon persistence tables (not configurable — these are
        # cache layers with well-understood TTLs that never need operator
        # adjustment).
        ohlcv_days    = 5 * 365   # 5 years
        instr_days    = 7
        intraday_days = 90
        movers_days   = 7         # keep last week of winners/losers snapshots

        # Configurable operational tables.
        algo_events_days       = get_int("retention.algo_events_days",       30)
        algo_oe_days           = get_int("retention.algo_order_events_days",  90)
        auth_tokens_days       = get_int("retention.auth_tokens_days",         7)

        try:
            async with async_session() as session:
                # ── Persistence-layer ──────────────────────────────────
                ohlcv_del    = await _apply_retention(
                    session, "ohlcv_daily",          "date",       ohlcv_days)
                instr_del    = await _apply_retention(
                    session, "instruments_snapshot", "date",       instr_days)
                intraday_del = await _apply_retention(
                    session, "intraday_bars",        "date",       intraday_days)
                movers_del   = await _apply_retention(
                    session, "movers_snapshots",     "date",       movers_days)

                # ── Operational tables ────────────────────────────────
                ae_del = 0
                if algo_events_days > 0:
                    ae_del = await _apply_retention(
                        session, "algo_events", "timestamp", algo_events_days)

                aoe_del = 0
                if algo_oe_days > 0:
                    aoe_del = await _apply_retention(
                        session, "algo_order_events", "ts", algo_oe_days)

                # auth_tokens: drop only expired rows whose expiry is
                # older than `auth_tokens_days` so an operator who is
                # mid-reset doesn't lose their token early.
                at_del = 0
                if auth_tokens_days > 0:
                    res = await session.execute(text(
                        f"DELETE FROM auth_tokens "
                        f"WHERE expires_at < now() - interval '{auth_tokens_days} days'"
                    ))
                    at_del = res.rowcount if res.rowcount >= 0 else 0

                await session.commit()

            logger.info(
                f"Background: persistence cache purge complete — "
                f"ohlcv_daily: {ohlcv_del} row(s), "
                f"instruments_snapshot: {instr_del} row(s), "
                f"intraday_bars: {intraday_del} row(s), "
                f"movers_snapshots: {movers_del} row(s), "
                f"algo_events: {ae_del} row(s), "
                f"algo_order_events: {aoe_del} row(s), "
                f"auth_tokens: {at_del} row(s)"
            )
        except Exception as exc:
            logger.warning(f"Background: persistence cache purge failed: {exc}")

    await asyncio.sleep(180)   # let startup settle

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=10, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: persistence cache purge sleeping {sleep_s/3600:.1f}h until 03:10 IST")
        await asyncio.sleep(sleep_s)
        await _run_once()


async def _task_purge_audit_log() -> None:
    """Daily 03:20 IST — purge old audit_log rows.

    Scheduled 5 minutes after `_task_purge_persistence_caches` (03:10)
    and 5 minutes after `_task_mcp_audit_cleanup` (03:15) so heavy
    DELETE operations stay staggered across the quiet overnight window.

    audit_log is NOT a compliance log in the SEBI Cat-III sense (that
    role belongs to nav_daily + daily_book which are kept forever).
    It IS a forensic trail for operator investigation windows — 365
    days covers a full calendar year of action history which is more
    than enough for any incident postmortem. Operator can extend via
    /admin/settings → retention.audit_log_days.

    Setting ``retention.audit_log_days = 0`` disables the purge so
    the table can grow indefinitely during extended debugging periods.
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.audit_log_days", 365)
        if days <= 0:
            logger.info("Background: audit_log retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "audit_log", "created_at", days)
                await session.commit()
            logger.info(
                f"Background: audit_log purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: audit_log purge failed: {exc}")

    await asyncio.sleep(210)  # startup settle — runs after persistence purge

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=20, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: audit_log purge sleeping {sleep_s/3600:.1f}h until 03:20 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_purge_visitor_log() -> None:
    """Daily 03:25 IST — purge old visitor_log rows.

    visitor_log holds one row per unique (ip, UTC-date).  Row-level
    detail beyond 90 days is rarely needed — page-level aggregates are
    more useful at that horizon and take a fraction of the space.

    Scheduled 5 minutes after ``_task_purge_audit_log`` (03:20) to
    keep DELETE-heavy tasks staggered across the quiet overnight window.

    Setting ``retention.visitor_log_days = 0`` disables the purge so
    the table can grow indefinitely (useful during traffic investigations
    that span more than the default window).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.visitor_log_days", 90)
        if days <= 0:
            logger.info("Background: visitor_log retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "visitor_log", "created_at", days)
                await session.commit()
            logger.info(
                f"Background: visitor_log purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: visitor_log purge failed: {exc}")

    await asyncio.sleep(240)  # startup settle — runs after audit_log purge

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=25, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: visitor_log purge sleeping {sleep_s/3600:.1f}h until 03:25 IST")
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_purge_impersonation_events() -> None:
    """Daily 03:30 IST — purge old impersonation_events rows.

    impersonation_events is a forensic surface — one row per sudo
    session (admin/designated views platform as partner).  365 days
    matches the audit_log horizon so the two trails are co-extensive.

    Scheduled 5 minutes after ``_task_purge_visitor_log`` (03:25).

    Setting ``retention.impersonation_events_days = 0`` disables the
    purge (useful during extended compliance investigations).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.impersonation_events_days", 365)
        if days <= 0:
            logger.info("Background: impersonation_events retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(
                    session, "impersonation_events", "started_at", days
                )
                await session.commit()
            logger.info(
                f"Background: impersonation_events purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: impersonation_events purge failed: {exc}")

    await asyncio.sleep(270)  # startup settle

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=30, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"Background: impersonation_events purge sleeping "
            f"{sleep_s/3600:.1f}h until 03:30 IST"
        )
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_purge_admin_email_events() -> None:
    """Daily 03:35 IST — purge old admin_email_events rows.

    admin_email_events records every /api/admin/email-partners POST —
    who sent what to whom.  Delivery-status audit beyond 90 days is
    rarely investigated; 90 days covers two full monthly-statement
    cycles and the most likely incident-response window.

    Scheduled 5 minutes after ``_task_purge_impersonation_events``
    (03:30).

    Setting ``retention.admin_email_events_days = 0`` disables the
    purge so the table can grow indefinitely.
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.admin_email_events_days", 90)
        if days <= 0:
            logger.info("Background: admin_email_events retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(
                    session, "admin_email_events", "created_at", days
                )
                await session.commit()
            logger.info(
                f"Background: admin_email_events purged {deleted} row(s) older than {days} days"
            )
        except Exception as exc:
            logger.error(f"Background: admin_email_events purge failed: {exc}")

    await asyncio.sleep(300)  # startup settle

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=3, minute=35, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"Background: admin_email_events purge sleeping "
            f"{sleep_s/3600:.1f}h until 03:35 IST"
        )
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _task_market_lifecycle() -> None:
    """Poll the MarketLifecycle singleton every 30s.

    Detects per-exchange open/close transitions (and the 45-min
    `close_settled` follow-up window) and fires registered handlers.
    The handlers themselves live in
    `backend/api/algo/market_lifecycle_handlers.py`; this task is just
    the heartbeat that drives `market_lifecycle.poll()`.

    Exception-safe: a transient poll failure logs + retries on the
    next 30s tick. The lifecycle's internal state holds across the
    error so a one-off broker probe glitch does not turn a real
    transition into a missed event.
    """
    from backend.api.algo.market_lifecycle import market_lifecycle
    from backend.api.algo.market_lifecycle_handlers import register_default_handlers

    # Wire default handlers once at task start so the singleton is ready
    # for the very first poll. Idempotent.
    register_default_handlers()

    # Brief startup settle — give the broker singleton a chance to
    # rebuild from DB so the first poll's `fetch_holidays` calls hit a
    # warm cache instead of forcing a cold KiteHTTP fetch.
    await asyncio.sleep(8)

    while True:
        try:
            result = await market_lifecycle.poll()
            events = result.get("events", [])
            if events:
                summary = ", ".join(
                    f"{e['exchange']}:{e['event_type']}({e['handlers_run']}/{e['handlers_failed']}f)"
                    for e in events
                )
                logger.info(f"Background: market_lifecycle fired — {summary}")
        except Exception as e:
            logger.warning(f"Background: market_lifecycle poll failed: {e}")
        await asyncio.sleep(30)


async def _task_funds_offhours() -> None:
    """No-op during closed-market hours — REVERSED 2026-10-28 per explicit
    operator instruction.

    Original design (kept here verbatim so a future reader isn't
    confused by the apparent mismatch between this function's name and
    its now-empty body): "Low-cadence funds refresh during closed-market
    hours. Operator may transfer money during off-hours; the funds-cache
    must still update so /performance + NavCard reflect the new balance
    without waiting until the next session. Runs every 30 min when NO
    segment is open." That design deliberately called the broker every
    30 min specifically BECAUSE the market was closed — the opposite of
    this change's goal of reducing real broker calls during the closed
    window (23:31→08:00 IST and weekends/holidays).

    The real broker fetch is removed entirely. `/api/funds` is
    unaffected: it already serves the frozen `daily_book`/`nav_daily`
    snapshot during closed hours via `closed_hours_or_broker()`
    (`routes/funds.py`) — same "freeze to last-known-good" invariant as
    every other closed-hours display route (see CLAUDE.md "Staleness
    indicator freeze rule" / "Market-close snapshot — frozen state
    visible until next market open"). The only behavior change is that
    an operator's off-hours money transfer will no longer be reflected
    in that frozen snapshot until the next normal `_task_performance`
    cycle after the market reopens — the funds view does not go blank or
    stale-beyond-its-existing-freeze; it simply stays frozen to whatever
    was last fetched before close, instead of being refreshed again
    overnight.

    This function is kept (rather than deleted and unregistered from the
    supervisor) purely so a future reversal doesn't need to re-plumb a
    new task from scratch — see `on_startup`'s
    `bg-funds-offhours` registration.
    """
    # Startup settle — unchanged even though the body below is now a
    # no-op, so a future re-enable doesn't also need to re-add this.
    await asyncio.sleep(60)

    while True:
        await asyncio.sleep(30 * 60)


async def _task_closed_hours_refresh() -> None:
    """Bust broker and API caches every 30 min while all market segments are closed.

    Invalidates the 30s broker raw cache (positions/holdings/margins) and the
    API-side TTL cache (positions/holdings/funds) so the next inbound request
    gets fresh data rather than a stale memoised response.

    Intentionally does NOT call snapshot_daily_book().  Closed-hours snapshot
    writes caused Saturday refresh rows to become the latest_batch in
    _positions_snapshot(), which made (Saturday LTP − Friday LTP) = 0 and
    collapsed NavStrip P1 to zero.  Settlement writes belong exclusively to
    _task_daily_snapshot.

    Complements ``_task_funds_offhours`` (funds-only, 30 min) and
    ``_task_daily_snapshot`` (settlement pass at 16:15 / 00:15).
    When any segment opens the iteration is skipped; the live
    ``_task_performance`` poller resumes its 5-min cadence.
    """
    from backend.shared.helpers.date_time_utils import is_any_segment_open
    from backend.api.cache import invalidate
    from backend.brokers.broker_apis import _raw_cache_invalidate

    logger.info("Background: closed-hours refresh loop started")

    # Startup settle — let the daily-snapshot startup pass fire first so
    # we don't duplicate the immediate post-boot write.
    await asyncio.sleep(120)

    while True:
        try:
            now_ist = timestamp_indian()
            if not await asyncio.to_thread(is_any_segment_open, now_ist):
                # Bust the 30s broker raw cache and API-side TTL cache so
                # routes serve fresh data on the next inbound request.
                # snapshot_daily_book() is intentionally NOT called here —
                # writing closed-hours snapshots caused Saturday refresh rows
                # to appear as the latest_batch in _positions_snapshot(), which
                # set (Saturday LTP − Friday LTP) = 0 for NavStrip P1.
                # Settlement writes belong exclusively to _task_daily_snapshot.
                try:
                    _raw_cache_invalidate("positions")
                    _raw_cache_invalidate("holdings")
                    _raw_cache_invalidate("margins")
                except Exception as _ce:
                    logger.debug(f"Background: closed-hours cache invalidate warning: {_ce}")

                invalidate("positions")
                invalidate("holdings")
                invalidate("funds")
                logger.info(f"Background: closed-hours cache bust at {now_ist.isoformat()}")
        except asyncio.CancelledError:
            logger.info("Background: closed-hours refresh loop exiting (cancelled)")
            raise
        except Exception as e:
            logger.warning(f"Background: _task_closed_hours_refresh iteration failed: {e}")

        await asyncio.sleep(30 * 60)


async def _bg_resolve_watchlist_sym(
    sym: str,
    exch: str,
    resolve_mcx,
    resolve_cds,
) -> str:
    """Resolve a virtual MCX/CDS root to its front-month contract symbol."""
    if exch == "MCX" and sym.isalpha() and len(sym) <= 12:
        resolved = await resolve_mcx(sym)
        if resolved:
            return resolved.upper().strip()
    elif exch == "CDS" and sym.isalpha() and len(sym) <= 12:
        resolved = await resolve_cds(sym)
        if resolved:
            return resolved.upper().strip()
    return sym


async def _backfill_collect_watchlist(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append watchlist symbols (with MCX/CDS resolution) into symbols/seen in place."""
    try:
        from backend.api.database import async_session
        from backend.api.models import WatchlistItem
        from sqlalchemy import select as sa_select
        from backend.api.routes.watchlist import _resolve_mcx_commodity, _resolve_cds_currency

        async with async_session() as sess:
            rows = (await sess.execute(
                sa_select(WatchlistItem.tradingsymbol, WatchlistItem.exchange)
            )).all()
        for row in rows:
            sym  = (row.tradingsymbol or "").upper().strip()
            exch = (row.exchange or "NSE").upper().strip()
            if not sym:
                continue
            sym = await _bg_resolve_watchlist_sym(sym, exch, _resolve_mcx_commodity, _resolve_cds_currency)
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                symbols.append(key)
    except Exception as exc:
        logger.warning(f"backfill warm: watchlist collect failed: {exc}")


def _bg_append_book_symbols(
    df: "pd.DataFrame",
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
    default_exch: str,
) -> None:
    """Drain a broker DataFrame into symbols/seen in place (no IO)."""
    if df.empty or "tradingsymbol" not in df.columns:
        return
    exchanges = (
        df["exchange"] if "exchange" in df.columns
        else pd.Series([default_exch] * len(df))
    )
    for sym_raw, exch_raw in zip(df["tradingsymbol"], exchanges):
        sym  = str(sym_raw or "").upper().strip()
        exch = str(exch_raw or default_exch).upper().strip()
        if sym:
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                symbols.append(key)


async def _backfill_collect_holdings(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append holding symbols from broker API into symbols/seen in place."""
    try:
        import pandas as pd
        from backend.brokers import broker_apis
        dfs = await asyncio.to_thread(broker_apis.fetch_holdings)
        df_h = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        _bg_append_book_symbols(df_h, symbols, seen, "NSE")
    except Exception as exc:
        logger.warning(f"backfill warm: holdings collect failed: {exc}")


async def _backfill_collect_positions(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append position symbols from broker API into symbols/seen in place."""
    try:
        import pandas as pd
        from backend.brokers import broker_apis
        dfs = await asyncio.to_thread(broker_apis.fetch_positions)
        df_p = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        _bg_append_book_symbols(df_p, symbols, seen, "NFO")
    except Exception as exc:
        logger.warning(f"backfill warm: positions collect failed: {exc}")


def _backfill_collect_movers(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append mover-universe symbols into symbols/seen in place."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs
        for key in mover_warm_pairs():
            if key not in seen:
                seen.add(key)
                symbols.append(key)
    except Exception as exc:
        logger.warning(f"backfill warm: mover universe collect failed: {exc}")


def _backfill_apply_cap(symbols: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Apply the 300-symbol cap (book pairs first, then movers)."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs as _mwp
        _mover_set  = set(_mwp())
        book_pairs  = [p for p in symbols if p not in _mover_set]
        mover_pairs = [p for p in symbols if p in _mover_set]
        cap         = 300
        remaining   = max(0, cap - len(book_pairs))
        return book_pairs + mover_pairs[:remaining]
    except Exception:
        return symbols[:300]


async def _backfill_run_ohlcv(symbols: list[tuple[str, str]]) -> None:
    """Run the OHLCV daily backfill and log the result."""
    from backend.api.persistence.backfill import backfill_ohlcv_daily
    try:
        result = await backfill_ohlcv_daily(symbols, target_days=365, max_concurrent=3)
        logger.info(
            f"backfill warm: ohlcv_daily done — "
            f"filled={result['filled']}, skipped_cooloff={result['skipped_cooloff']}, "
            f"errors={len(result['errors'])}"
        )
    except Exception as exc:
        logger.error(f"backfill warm: ohlcv_daily failed: {exc}")


async def _backfill_run_intraday(symbols: list[tuple[str, str]]) -> None:
    """Run today's intraday backfill (deferred when no segment is open)."""
    from backend.api.persistence.backfill import backfill_intraday_today
    from backend.shared.helpers.date_time_utils import is_any_segment_open
    try:
        now_ist = timestamp_indian()
        if await asyncio.to_thread(is_any_segment_open, now_ist):
            result2 = await backfill_intraday_today(symbols, interval="30minute", max_concurrent=3)
            logger.info(
                f"backfill warm: intraday_today done — "
                f"filled={result2['filled']}, skipped_cooloff={result2['skipped_cooloff']}, "
                f"errors={len(result2['errors'])}"
            )
        else:
            logger.info(
                "backfill warm: intraday_today deferred — no segment open "
                "(today's bars already in DB from prior session write-back)"
            )
    except Exception as exc:
        logger.error(f"backfill warm: intraday_today failed: {exc}")


async def _task_warm_backfill() -> None:
    """One-shot startup backfill for ohlcv_daily and intraday_bars.

    Fires 60 s after process start to give the conn_service time to mint
    fresh broker tokens.  Runs exactly once per process lifetime.

    OHLCV backfill (historical — broker serves even when markets closed):
    always runs on startup regardless of market hours.  Checks coverage for
    every symbol in the warm universe (watchlist + holdings + positions +
    movers, 300-symbol cap) and force-fetches any symbol with fewer than
    target_days × 0.7 bars.

    Intraday backfill (today's bars — broker only during open hours):
    deferred when no segment is open because today's intraday bars are still
    accumulating during the session.  When markets are closed the intraday
    bars from the prior session are already in intraday_bars via the
    persistence pipeline's regular write-back.
    """
    # Guard: only fire once per process (idempotent against module reloads).
    if getattr(_task_warm_backfill, "_fired", False):
        # Park indefinitely — _supervised restarts any returning coroutine with
        # zero delay, creating a tight loop that starves the event loop.
        await asyncio.sleep(86400)
        return

    # Startup settle — wait for conn_service token mint.
    await asyncio.sleep(60)

    # OOM guard: backfill_ohlcv_daily calls ohlcv_store.get_or_fetch_daily →
    # _get_today_token_map. When instruments_store Tier 1 is cold this falls
    # through to Tier 3 (6-exchange broker download, 5-6GB peak) → OOM kill.
    # Skip the backfill if Tier 1 is not yet warm; historical bars are already
    # in DB from prior-session writes, so skipping causes no data loss.
    try:
        from backend.api.routes.quote import _qt_read_instr_store_tier1
        today_str = timestamp_indian().strftime("%Y-%m-%d")
        if _qt_read_instr_store_tier1(today_str) is None:
            logger.info(
                "backfill warm: instruments_store Tier 1 cold — "
                "skipping to prevent OOM (bars already in DB from prior session)"
            )
            await asyncio.sleep(86400)
            return
    except Exception:
        pass

    # Build the same symbol universe as _task_sparkline_warm (300-symbol cap).
    symbols: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    await _backfill_collect_watchlist(symbols, seen)
    await _backfill_collect_holdings(symbols, seen)
    await _backfill_collect_positions(symbols, seen)
    _backfill_collect_movers(symbols, seen)
    symbols = _backfill_apply_cap(symbols)

    if not symbols:
        logger.warning("backfill warm: empty symbol universe — nothing to backfill")
        await asyncio.sleep(3600)
        return

    # Mark as fired only after we've confirmed a non-empty symbol universe.
    # Setting this flag before collection would cause the backfill to silently
    # skip for the rest of the process lifetime if the awaits above raised or
    # the universe came back empty on first attempt.
    _task_warm_backfill._fired = True   # type: ignore[attr-defined]

    logger.info(f"backfill warm: universe={len(symbols)} symbols")

    await _backfill_run_ohlcv(symbols)
    await _backfill_run_intraday(symbols)


def _parse_perf_snapshot_rows(snap: dict) -> list:
    """Convert a perf_baseline JSON dict to a list of PerfSnapshot ORM rows.

    Module-level so it can be imported directly by tests and other callers
    without pulling in the full background-task machinery.

    Args:
        snap: Parsed JSON from ``scripts/perf_baseline.py``. Expected shape::

            {
                "captured_at": "2026-07-01T04:00:00Z",
                "commit": "<sha>",
                "frontend": {"pages": {"<route>": {...}}},
                "backend":  {"routes": {"<label>": {...}}},
            }

    Returns:
        List of unsaved ``PerfSnapshot`` instances ready for
        ``session.add_all(...)``.
    """
    from backend.api.models import PerfSnapshot

    rows: list[PerfSnapshot] = []
    try:
        raw_ts = snap.get("captured_at", "")
        # Normalise trailing Z → +00:00 for fromisoformat on Python ≤ 3.10
        captured_at = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        captured_at = datetime.now(timezone.utc)

    commit_sha: Optional[str] = snap.get("commit") or None
    if commit_sha and len(commit_sha) > 40:
        commit_sha = commit_sha[:40]

    # Frontend pages + lib components
    for route, row in snap.get("frontend", {}).get("pages", {}).items():
        cc_avg: Optional[float] = row.get("cyclomatic_avg")
        cc_max: Optional[int]   = row.get("cyclomatic_max")
        hotspots = row.get("cyclomatic_hotspots") or None
        # Runtime block (present only when _merge_runtime_into_rows() was called)
        rt = row.get("runtime") or {}
        lcp_ms:  Optional[int]   = rt.get("lcp_ms")
        tbt_ms:  Optional[int]   = rt.get("tbt_ms")
        heap_mb: Optional[float] = rt.get("heap_mb")
        rows.append(PerfSnapshot(
            captured_at=captured_at,
            commit_sha=commit_sha,
            side="FE",
            page_or_route=route,
            loc=row.get("loc"),
            effect_count=row.get("effect_count"),
            state_count=row.get("state_count"),
            derived_count=row.get("derived_count"),
            cc_max=cc_max,
            cc_avg=cc_avg,
            hotspots_json=hotspots,
            lcp_ms=lcp_ms,
            tbt_ms=tbt_ms,
            heap_mb=heap_mb,
        ))

    # Backend routes
    for route, row in snap.get("backend", {}).get("routes", {}).items():
        rows.append(PerfSnapshot(
            captured_at=captured_at,
            commit_sha=commit_sha,
            side="BE",
            page_or_route=route,
            loc=row.get("loc"),
            cc_max=row.get("cyclomatic_max"),
            cc_avg=row.get("cyclomatic_avg"),
            hotspots_json=row.get("cyclomatic_hotspots") or None,
        ))
    return rows


def _merge_runtime_into_rows(rows: list, capture_json: dict) -> int:
    """Patch LCP/TBT/heap from a ``perf_capture_latest.json`` blob into the
    already-parsed PerfSnapshot ORM row list.

    Module-level so tests can import and exercise it directly.

    The capture JSON has the same ``frontend.pages.<route>.runtime.*`` shape
    as ``perf_baseline.py``'s ``--with-runtime`` merge step.  We match by
    ``page_or_route`` (FE side only) and set the three runtime fields in
    place.

    Args:
        rows:         List of ``PerfSnapshot`` instances from
                      :func:`_parse_perf_snapshot_rows`.
        capture_json: Parsed ``.log/perf_capture_latest.json``.

    Returns:
        Number of FE rows that received at least one non-None runtime field.
    """
    cap_pages: dict = (
        capture_json.get("frontend", {}).get("pages", {})
    )
    patched = 0
    for row in rows:
        if row.side != "FE":
            continue
        rt = cap_pages.get(row.page_or_route, {}).get("runtime") or {}
        if not rt:
            continue
        lcp  = rt.get("lcp_ms")
        tbt  = rt.get("tbt_ms")
        heap = rt.get("heap_mb")
        if lcp is None and tbt is None and heap is None:
            continue
        row.lcp_ms  = lcp
        row.tbt_ms  = tbt
        row.heap_mb = heap
        patched += 1
    return patched


async def _task_perf_snapshot() -> None:
    """Daily 04:00 IST — run perf_baseline.py and persist results to perf_snapshots.

    Two-step execution for graceful degradation:

    **Step 1 — static baseline (~5 s)**
    ``scripts/perf_baseline.py --with-cyclomatic --no-build`` is run first.
    It writes ``.log/perf_baseline_<ts>.json`` to disk. If this step fails
    no rows are inserted for this cycle and the error is logged.

    **Step 2 — Playwright runtime capture (~2-4 min, optional)**
    When ``perf_snapshot.runtime_enabled`` is True in the settings DB,
    ``scripts/perf_capture_run.sh`` is executed as a separate subprocess with
    ``PLAYWRIGHT_USER`` / ``PLAYWRIGHT_PASS`` injected from ``secrets.yaml``.
    Its output ``.log/perf_capture_latest.json`` is then merged into the
    static rows via :func:`_merge_runtime_into_rows` before the DB insert.

    **Graceful degradation**:
    - Playwright timeout (``perf_snapshot.runtime_timeout_s``, default 600)
      → static-only rows are inserted; a WARNING is logged.
    - Playwright non-zero exit or network unreachable → same static-only path.
    - ``runtime_enabled = False`` → static-only (no subprocess launched).
    - Static step failure → no rows inserted; error logged.

    Startup backfill: any ``.log/perf_baseline_*.json`` files found at boot
    that have not yet been ingested are imported once. After that the cron
    is the sole writer. Idempotency: a (captured_at, side, page_or_route)
    combination can appear multiple times without constraint (each nightly
    run inserts fresh rows); the /latest endpoint uses DISTINCT ON to
    surface the most recent.
    """
    import json as _json
    import os as _os
    from pathlib import Path
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int, get_bool

    ROOT = Path(__file__).resolve().parent.parent.parent
    LOG_DIR = ROOT / ".log"
    SCRIPT = ROOT / "scripts" / "perf_baseline.py"
    RT_SCRIPT = ROOT / "scripts" / "perf_capture_run.sh"
    VENV_PY = ROOT / "venv" / "bin" / "python"
    PYTHON = str(VENV_PY) if VENV_PY.exists() else "python"

    async def _run_static() -> Optional[dict]:
        """Run perf_baseline.py --with-cyclomatic --no-build.

        Returns the parsed JSON dict on success, None on any failure.
        The JSON is written to .log/ by the script before we read it.
        """
        cmd = [PYTHON, str(SCRIPT), "--with-cyclomatic", "--no-build"]
        logger.info("Background: _task_perf_snapshot static: %s", " ".join(cmd))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                logger.error(
                    "Background: _task_perf_snapshot static step timed out after 120s"
                )
                return None
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot static step launch failed: %s", exc
            )
            return None

        if proc.returncode != 0:
            logger.error(
                "Background: perf_baseline.py exited %d — stderr: %s",
                proc.returncode,
                (stderr or b"").decode("utf-8", "replace")[:500],
            )
            return None

        # Find the freshest perf_baseline_*.json written by this run.
        try:
            latest = max(
                LOG_DIR.glob("perf_baseline_*.json"),
                key=lambda p: p.stat().st_mtime,
                default=None,
            )
            if latest is None:
                logger.warning("Background: _task_perf_snapshot — no baseline JSON found")
                return None
            return _json.loads(latest.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot failed to read static JSON: %s", exc
            )
            return None

    async def _run_runtime(timeout_s: int) -> Optional[dict]:
        """Run scripts/perf_capture_run.sh against dev.ramboq.com.

        Returns the parsed perf_capture_latest.json dict on success,
        None on timeout / non-zero exit / missing JSON.  Merging into
        static rows is the caller's responsibility.
        """
        if not RT_SCRIPT.exists():
            logger.warning(
                "Background: _task_perf_snapshot runtime: %s missing — skipping",
                RT_SCRIPT.name,
            )
            return None

        from backend.shared.helpers.utils import secrets as _secrets
        pw_user = (_secrets.get("playwright_user") or "rambo")
        pw_pass = (_secrets.get("playwright_pass") or "admin1234")

        # Merge env — keep full PATH (cron may have a stripped environment).
        runtime_env = {
            **_os.environ,
            "PLAYWRIGHT_USER": pw_user,
            "PLAYWRIGHT_PASS": pw_pass,
            "PLAYWRIGHT_BASE_URL": "https://dev.ramboq.com",
            "PERF_CAPTURE_QUIET": "1",
        }

        logger.info(
            "Background: _task_perf_snapshot runtime: bash %s (timeout %ds)",
            RT_SCRIPT.name, timeout_s,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "bash", str(RT_SCRIPT),
                cwd=str(ROOT),
                env=runtime_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=float(timeout_s)
                )
            except asyncio.TimeoutError:
                proc.kill()
                logger.warning(
                    "Background: _task_perf_snapshot runtime timed out after %ds"
                    " — inserting static-only rows",
                    timeout_s,
                )
                return None
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot runtime launch failed: %s", exc
            )
            return None

        if proc.returncode not in (0, 1):
            # Exit 1 = partial run (spec completed but individual pages errored).
            # The script still writes perf_capture_latest.json in that case —
            # attempt a best-effort read. Exits 2/3/4 are hard failures.
            logger.warning(
                "Background: perf_capture_run.sh exited %d — stderr: %s",
                proc.returncode,
                (stderr or b"").decode("utf-8", "replace")[:400],
            )
            if proc.returncode >= 2:
                return None

        cap_latest = LOG_DIR / "perf_capture_latest.json"
        if not cap_latest.exists():
            logger.warning(
                "Background: _task_perf_snapshot — perf_capture_latest.json"
                " missing after runtime run; inserting static-only rows"
            )
            return None
        try:
            return _json.loads(cap_latest.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot failed to read capture JSON: %s", exc
            )
            return None

    async def _run_and_insert() -> None:
        """Full nightly cycle: static → optional runtime → DB insert."""
        from backend.shared.helpers.settings import get_int, get_bool

        # ── Step 1: static (always) ────────────────────────────────────────
        snap = await _run_static()
        if snap is None:
            logger.error(
                "Background: _task_perf_snapshot static step failed — skipping cycle"
            )
            return

        orm_rows = _parse_perf_snapshot_rows(snap)
        if not orm_rows:
            logger.warning("Background: _task_perf_snapshot — empty row set from JSON")
            return

        # ── Step 2: runtime (optional) ────────────────────────────────────
        runtime_enabled = get_bool("perf_snapshot.runtime_enabled", False)
        runtime_count = 0
        if runtime_enabled:
            timeout_s = get_int("perf_snapshot.runtime_timeout_s", 600)
            cap_json = await _run_runtime(timeout_s=timeout_s)
            if cap_json is not None:
                runtime_count = _merge_runtime_into_rows(orm_rows, cap_json)
                logger.info(
                    "Background: _task_perf_snapshot runtime merged %d FE row(s)",
                    runtime_count,
                )
            else:
                logger.info(
                    "Background: _task_perf_snapshot runtime unavailable"
                    " — inserting static-only rows"
                )

        # ── Step 3: insert ────────────────────────────────────────────────
        async with async_session() as session:
            session.add_all(orm_rows)
            await session.commit()
        logger.info(
            "Background: _task_perf_snapshot inserted %d row(s) for capture %s"
            " (%d with runtime metrics)",
            len(orm_rows),
            snap.get("captured_at", "?"),
            runtime_count,
        )

    async def _backfill_from_disk() -> None:
        """One-shot: ingest any existing .log/perf_baseline_*.json files.

        Runs only when the perf_snapshots table is empty. Idempotent:
        once any row is present the backfill is skipped on subsequent
        boots.
        """
        async with async_session() as session:
            from sqlalchemy import select as _sel, func as _func
            from backend.api.models import PerfSnapshot
            count = (await session.execute(
                _sel(_func.count()).select_from(PerfSnapshot)
            )).scalar_one()
        if count > 0:
            logger.info(
                "Background: perf_snapshot backfill skipped (%d rows already present)", count
            )
            return

        files = sorted(LOG_DIR.glob("perf_baseline_*.json"), key=lambda p: p.name)
        if not files:
            logger.info("Background: perf_snapshot backfill — no .log/perf_baseline_*.json found")
            return

        total = 0
        for f in files:
            try:
                snap = _json.loads(f.read_text(encoding="utf-8"))
                orm_rows = _parse_perf_snapshot_rows(snap)
                if orm_rows:
                    async with async_session() as session:
                        session.add_all(orm_rows)
                        await session.commit()
                    total += len(orm_rows)
                    logger.info(
                        "Background: perf_snapshot backfill: ingested %s (%d rows)",
                        f.name, len(orm_rows),
                    )
            except Exception as exc:
                logger.warning("Background: perf_snapshot backfill: error on %s: %s", f.name, exc)

        logger.info("Background: perf_snapshot backfill complete — %d total rows inserted", total)

    # Startup: one-shot disk backfill (deferred 120s to let DB settle).
    await asyncio.sleep(120)
    try:
        await _backfill_from_disk()
    except Exception as exc:
        logger.error("Background: perf_snapshot backfill failed: %s", exc)

    # Daily cron at 04:00 IST.
    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=4, minute=0, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            "Background: _task_perf_snapshot sleeping %.1fh until 04:00 IST", sleep_s / 3600
        )
        await asyncio.sleep(sleep_s)
        try:
            await _run_and_insert()
        except Exception as exc:
            logger.error("Background: _task_perf_snapshot iteration failed: %s", exc)


async def _task_purge_perf_snapshots() -> None:
    """Daily 04:05 IST — purge old perf_snapshots rows.

    Scheduled 5 minutes after ``_task_perf_snapshot`` (04:00) so the
    nightly insert lands before the purge window fires.

    Setting ``retention.perf_snapshots_days = 0`` disables the purge
    so the table grows indefinitely (useful for long-term trend analysis).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.perf_snapshots_days", 365)
        if days <= 0:
            logger.info("Background: perf_snapshots retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "perf_snapshots", "captured_at", days)
                await session.commit()
            logger.info(
                "Background: perf_snapshots purged %d row(s) older than %d days",
                deleted, days,
            )
        except Exception as exc:
            logger.error("Background: perf_snapshots purge failed: %s", exc)

    await asyncio.sleep(300)  # startup settle — 5 min after process start

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=4, minute=5, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            "Background: perf_snapshots purge sleeping %.1fh until 04:05 IST", sleep_s / 3600
        )
        await asyncio.sleep(sleep_s)
        await _purge_once()


async def _recover_query_and_cancel_resting(row, cfg, broker_order_id: str) -> "dict | None":
    """C4 helper (extracted from `_recover_chase_already_filled` to keep
    its own complexity down) — query the resting order's live status,
    cancel it if still open, then re-read status once more POST-cancel
    (a limit order's `filled_quantity` freezes once the cancel confirms,
    so re-reading after closes the read/cancel race window instead of
    merely narrowing it — mirrors `chase.py`'s own
    `_ch_capture_late_fill`). Returns None (caller must skip restarting
    this row) on any broker-call failure — never silently trusts a
    stale/unverifiable read, which could be hiding a still-resting
    orphaned order at the broker.

    2026-10-23 fix (audit O3) — a `cancel_order` exception was
    previously swallowed at WARNING and the function proceeded to
    return whatever the post-cancel re-read showed, even when that
    re-read confirmed the order was STILL resting live (not actually
    cancelled). The caller (`_recover_chase_already_filled`) would then
    derive an `already_filled` figure from that still-open order, and
    `recover_live_chases()` would restart `chase_order()` fresh
    (`current_order_id=None`) — placing a BRAND-NEW order for the full
    remaining quantity on top of the still-resting original. Fix:
    re-verify the order's status is CONFIRMED gone
    (`_CH_CONFIRMED_GONE_STATUSES`, the same set chase.py's own
    cancel-and-replace path uses to decide this) before returning a
    status the caller will trust; otherwise fail closed (return None,
    same as the unverifiable-read case) and alert for manual review —
    mirrors chase.py's own `_ch_build_cancel_unconfirmed_abort` pattern
    for the identical ambiguous-cancel scenario mid-chase."""
    from backend.api.algo.chase import (
        _order_status, _cancel_order, _run, _CH_CONFIRMED_GONE_STATUSES,
    )

    try:
        status = await _run(_order_status, row.account, broker_order_id)
        order_state = str((status or {}).get("status", "") or "").upper()
        if order_state and order_state not in _CH_CONFIRMED_GONE_STATUSES:
            _cancel_raised = False
            try:
                await _run(_cancel_order, row.account, broker_order_id,
                           cfg.variety, cfg.exchange)
                logger.info(
                    "[CHASE-RECOVERY] cancelled orphaned resting order %s "
                    "for #%s before restart", broker_order_id, row.id,
                )
            except Exception as _ce:
                _cancel_raised = True
                logger.warning(
                    "[CHASE-RECOVERY] cancel failed for orphaned resting "
                    "order %s (#%s): %s", broker_order_id, row.id, _ce,
                )
            status = await _run(_order_status, row.account, broker_order_id) or status
            order_state = str((status or {}).get("status", "") or "").upper()
            # Only the cancel-call-raised branch needs the stricter
            # confirmed-gone re-verification below — a cancel call that
            # returned normally is already covered by the existing
            # post-cancel re-read (the caller derives already_filled
            # from whatever this returns, same as before this fix).
            if _cancel_raised and order_state not in _CH_CONFIRMED_GONE_STATUSES:
                logger.critical(
                    "[CHASE-RECOVERY] order %s (#%s) could not be confirmed "
                    "cancelled on restart — still %s at the broker. "
                    "Skipping restart this cycle to avoid placing a "
                    "duplicate order on top of the still-resting original; "
                    "manually verify %s's order book for %s.",
                    broker_order_id, row.id, order_state or "unknown",
                    row.account, row.symbol,
                )
                try:
                    from backend.shared.helpers.alert_utils import send_order_failure_alert
                    send_order_failure_alert(
                        account=row.account, symbol=row.symbol,
                        exchange=cfg.exchange,
                        side=getattr(row, "transaction_type", ""),
                        qty=getattr(row, "quantity", 0), mode="live",
                        source="chase-recovery",
                        agent_id=getattr(row, "agent_id", None),
                        error=(
                            f"Chase recovery: order {broker_order_id} could "
                            f"not be confirmed cancelled after a service "
                            f"restart — it may still be resting live. "
                            f"Restart skipped this cycle to avoid a "
                            f"duplicate order; manually verify the "
                            f"broker's order book."
                        ),
                        bypass_gates=True,
                    )
                except Exception:
                    pass
                return None
        return status
    except Exception as e:
        logger.warning(
            "[CHASE-RECOVERY] order_status/cancel failed for #%s (%s) — "
            "skipping restart this cycle: %s", row.id, broker_order_id, e,
        )
        return None


async def _recover_chase_already_filled(row, cfg) -> "tuple[int, float] | None":
    """C4 — resolve the true already-filled quantity (and its average
    fill price) for a chase being recovered after a service restart,
    and cancel any resting order still live at the broker so
    `chase_order`'s first attempt doesn't place a full duplicate order
    alongside an orphan.

    Returns None when the row's live state can't be verified (broker
    call failed, or the response is missing `status`/`quantity`) — the
    caller MUST skip restarting this row rather than falling back to
    the DB's `filled_quantity` alone, because an unverified live read
    could hide a still-resting orphaned order at the broker. A skipped
    row is retried on the NEXT service restart (its `status` stays
    'OPEN' in the DB) — conservative by design: never risk a duplicate
    order to avoid a delayed recovery.

    Math — NOT the C2 bug: the resting order (if any) was itself sized
    as `row.quantity - <total filled by all PRIOR orders>` when it was
    placed, so its own unfilled remainder derives the chase-wide total
    directly from ONE order's own numbers:
        already_filled = row.quantity - (live_order_qty - live_filled)
    (`live_order_qty` and `live_filled` both come from the SAME
    `order_status` call — this does not treat a from-zero fill count as
    if it were already a chase-wide total, which is what C2 fixes.)

    Council architect review — the average fill price MUST be returned
    alongside the quantity. `chase_order`'s finalize-already-filled path
    (`_ch_already_filled_at_start`) feeds this price into
    `_emit_chase_terminal`'s `final_price`, which gates
    `_chase_terminal_fire_fill_hooks` (`if not final_price: return`) —
    the hook that arms auto-TP and fires template-attach. A hardcoded
    0.0 here silently skips attaching exits for a chase recovered as
    already-fully-filled, leaving a real live position with no SL/TP.
    """
    db_filled = int(getattr(row, "filled_quantity", 0) or 0)
    db_price  = float(getattr(row, "fill_price", 0) or 0)
    broker_order_id = getattr(row, "broker_order_id", None)
    if not broker_order_id:
        # No resting order recorded — nothing to reconcile or cancel;
        # the DB's own filled_quantity/fill_price is the best available
        # truth.
        return db_filled, db_price

    status = await _recover_query_and_cancel_resting(row, cfg, broker_order_id)
    _raw_order_qty = int((status or {}).get("quantity", 0) or 0)
    if not status or _raw_order_qty <= 0:
        logger.warning(
            "[CHASE-RECOVERY] empty/unverifiable order_status for #%s (%s) — "
            "skipping restart this cycle", row.id, broker_order_id,
        )
        return None
    _raw_filled = int((status or {}).get("filled_quantity", 0) or 0)
    _live_price = float((status or {}).get("average_price", 0) or 0)

    from backend.api.algo.chase import _ch_reverse_translate_mcx_filled

    # Both sides of the subtraction below must be in the SAME unit
    # (contracts). `status["quantity"]` and `status["filled_quantity"]`
    # come back from the broker in the SAME broker-native unit (lots,
    # for MCX/NCO on a lots-convention broker) — reverse-translating
    # only `filled_quantity` and leaving `quantity` raw would mix lots
    # and contracts in `live_unfilled_remainder` below. Convert both.
    live_order_qty = _ch_reverse_translate_mcx_filled(
        cfg, row.symbol, row.account, _raw_order_qty,
    )
    live_filled = _ch_reverse_translate_mcx_filled(
        cfg, row.symbol, row.account, _raw_filled,
    )
    live_unfilled_remainder = max(0, live_order_qty - live_filled)
    total_qty = int(row.quantity or 0)
    derived_already_filled = total_qty - live_unfilled_remainder
    # MAX-clamp against the DB value (harmless — the DB can only be <=
    # the freshly-derived number) then clamp into [0, total_qty], the
    # same defensive-cap pattern `_ch_compute_new_filled` uses in
    # chase.py.
    already_filled = max(0, min(total_qty, max(db_filled, derived_already_filled)))
    # Prefer the freshly-read live average price; fall back to the DB's
    # last-known fill_price only when the live read didn't carry one
    # (e.g. the resting order had zero fill, so Kite reports no average).
    avg_price = _live_price if _live_price > 0 else db_price
    return already_filled, avg_price


async def recover_live_chases() -> None:
    """Restart chase_order tasks for live AlgoOrder rows that were interrupted
    by a service restart.

    Criteria: status='OPEN', engine='live', next_attempt_at IS NOT NULL,
    and updated_at older than 120 seconds (grace period to avoid restarting
    chases that are still being initialised).
    """
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    from backend.api.algo.chase import chase_order, ChaseConfig, _chase_default_cfg
    from backend.api.routes.orders_helpers import _LIVE_CHASE_TASKS

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=120)
    try:
        async with async_session() as _s:
            rows = (await _s.execute(
                select(AlgoOrder).where(
                    AlgoOrder.status == "OPEN",
                    AlgoOrder.engine == "live",
                    AlgoOrder.next_attempt_at.is_not(None),
                    AlgoOrder.created_at < cutoff,
                )
            )).scalars().all()
    except Exception as e:
        logger.warning(f"[CHASE-RECOVERY] DB query failed: {e}")
        return

    for row in rows:
        try:
            cfg: ChaseConfig = _chase_default_cfg()
            _intent = getattr(row, "intent", None)
            if _intent is not None:
                cfg.intent = _intent
            cfg.exchange = getattr(row, "exchange", None) or cfg.exchange
            cfg.product  = getattr(row, "product",  None) or cfg.product

            # C4 — reconcile the true fill state (+ cancel any orphaned
            # resting order) BEFORE restarting the chase, so the first
            # attempt doesn't size off the full original quantity.
            _recovered = await _recover_chase_already_filled(row, cfg)
            if _recovered is None:
                logger.warning(
                    "[CHASE-RECOVERY] skipping order #%s this cycle — "
                    "live broker state could not be verified", row.id,
                )
                continue
            already_filled, already_filled_price = _recovered

            task = asyncio.create_task(
                chase_order(
                    algo_order_id=row.id,
                    account=row.account,
                    symbol=row.symbol,
                    transaction_type=row.transaction_type,
                    quantity=row.quantity,
                    cfg=cfg,
                    already_filled=already_filled,
                    already_filled_price=already_filled_price,
                    agent_id=getattr(row, "agent_id", None),
                ),
                name=f"bg-chase-recovery-{row.id}",
            )
            _LIVE_CHASE_TASKS.add(task)
            task.add_done_callback(_LIVE_CHASE_TASKS.discard)
            logger.info(
                "[CHASE-RECOVERY] restarting chase for order #%s %s "
                "(already_filled=%s/%s)",
                row.id, row.symbol, already_filled, row.quantity,
            )
        except Exception as e:
            logger.warning(
                "[CHASE-RECOVERY] failed to restart chase for order #%s: %s",
                row.id, e,
            )


async def _task_broker_issue_daily() -> None:
    """Daily aggregation of broker_connection_events into broker_issue_daily."""
    import json as _json
    from sqlalchemy import text as _text

    _IST = timedelta(hours=5, minutes=30)

    async def _aggregate(target_date) -> None:
        async with async_session() as session:
            rows = (await session.execute(_text("""
                SELECT broker_id, account, event_type, COUNT(*) AS cnt
                FROM broker_connection_events
                WHERE event_type IN ('auth_fail','fetch_fail','circuit_open','rotation_detected')
                  AND event_ts::date = :target_date
                GROUP BY broker_id, account, event_type
            """), {"target_date": target_date})).fetchall()
            # pivot into {(broker_id, account): {event_type: count}}
            pivot: dict[tuple, dict] = {}
            for broker_id, account, event_type, cnt in rows:
                key = (broker_id, account)
                pivot.setdefault(key, {})
                pivot[key][event_type] = int(cnt)
            # upsert one row per (broker_id, account)
            for (broker_id, account), breakdown in pivot.items():
                total = sum(breakdown.values())
                await session.execute(_text("""
                    INSERT INTO broker_issue_daily
                        (broker_id, account, issue_date, issue_count, breakdown, updated_at)
                    VALUES (:broker_id, :account, :issue_date, :issue_count, CAST(:breakdown AS jsonb), now())
                    ON CONFLICT (broker_id, account, issue_date) DO UPDATE
                        SET issue_count = EXCLUDED.issue_count,
                            breakdown   = EXCLUDED.breakdown,
                            updated_at  = now()
                """), {
                    "broker_id": broker_id,
                    "account": account,
                    "issue_date": target_date,
                    "issue_count": total,
                    "breakdown": _json.dumps(breakdown),
                })
            await session.commit()
        logger.info("[BROKER-DAILY] Aggregated %d broker/account pairs for %s",
                    len(pivot), target_date)

    # Run once at startup for yesterday (catches missed runs after a restart)
    try:
        yesterday = (datetime.now(timezone.utc) + _IST - timedelta(days=1)).date()
        await _aggregate(yesterday)
    except Exception as _startup_err:
        logger.warning("[BROKER-DAILY] Startup catch-up failed: %s", _startup_err)

    # Then schedule daily at 23:45 IST
    while True:
        now_ist = datetime.now(timezone.utc) + _IST
        target = now_ist.replace(hour=23, minute=45, second=0, microsecond=0)
        if now_ist >= target:
            target += timedelta(days=1)
        await asyncio.sleep((target - now_ist).total_seconds())
        today = (datetime.now(timezone.utc) + _IST).date()
        try:
            await _aggregate(today)
        except Exception as _nightly_err:
            logger.warning("[BROKER-DAILY] Nightly aggregation failed: %s", _nightly_err)


# ---------------------------------------------------------------------------
# Deploy-sync reconciliation — detects a dropped GitHub webhook delivery
# ---------------------------------------------------------------------------
#
# Incident (2026-09): a `main` push landed on GitHub but its webhook
# delivery never reached the server (dev/workshop pushes in the same
# window delivered fine) — prod silently ran a stale commit for ~4 hours
# until caught by manual verification. GitHub webhooks are at-least-once,
# not guaranteed, so there is no way to make delivery itself reliable;
# this task is the reconciliation safety net that detects a miss and
# alerts, rather than trying to prevent one. Alert-only by design — it
# never re-triggers `dispatch.sh` itself (a redeploy loop is a worse
# failure mode than a late human-remediated alert if the health check
# that would gate an auto-redeploy is itself what's broken).
#
# Manual fallback if this fires: `sudo -u www-data /etc/webhook/dispatch.sh
# refs/heads/<branch>` — exactly what the missed webhook delivery would
# have run. See docs/deployment.md "Known gap — webhook delivery is not
# guaranteed".

_DEPLOY_SYNC_STATE: dict = {}
_DEPLOY_SYNC_GRACE_SECONDS = 600  # 10 min — normal deploy build/restart headroom


def _deploy_sync_repo_root() -> "Path":
    """Repo root for this running process — three levels up from this file
    (backend/api/background.py → backend/api → backend → repo root)."""
    from pathlib import Path
    return Path(__file__).resolve().parents[2]


def _deploy_sync_local_branch(repo_root: "Path") -> str | None:
    """Currently checked-out branch name, or None on any git failure.

    `deploy.sh` always checks the server out onto a named branch
    (`git checkout -B "$BRANCH" "origin/$BRANCH"`), never detached HEAD,
    so this is a plain branch-name read on a real deploy target."""
    import subprocess
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        return out or None
    except Exception:
        return None


def _deploy_sync_git_heads(repo_root: "Path", branch: str) -> tuple[str | None, str | None]:
    """Blocking subprocess pair: local HEAD SHA + origin/<branch> HEAD SHA.

    Either side is None on any failure (git missing, network timeout, no
    such remote branch, empty output, ...) — callers must never treat a
    fetch failure as a match (would clear a real divergence) or as a
    divergence (would false-alarm on a network hiccup)."""
    import os
    import subprocess

    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    try:
        local = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, env=env,
        ).stdout.strip()
        local_head = local or None
    except Exception:
        local_head = None

    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "ls-remote", "origin", f"refs/heads/{branch}"],
            capture_output=True, text=True, timeout=10, env=env,
        ).stdout.strip()
        remote_head = out.split()[0] if out else None
    except Exception:
        remote_head = None

    return local_head, remote_head


def _deploy_sync_decision(
    local_head: str | None,
    remote_head: str | None,
    now: datetime,
    state: dict,
    grace_seconds: int = _DEPLOY_SYNC_GRACE_SECONDS,
) -> tuple[bool, dict]:
    """Pure decision logic — no subprocess, no I/O, fully unit-testable.

    `state` (persisted across ticks by the caller) carries:
      - diverged_since: datetime | None — when the CURRENT (local, remote)
        pair first started diverging
      - diverged_pair: tuple[str, str] | None — the pair currently being
        timed/alerted
      - alerted_pair: tuple[str, str] | None — the pair an alert has
        already fired for (suppresses repeat alerts for the same episode)

    Returns ``(should_alert, new_state)``. Never mutates `state` in place.

    Rules:
      - Either HEAD is None (git/network failure this tick): no alert,
        state carried forward UNCHANGED — a fetch failure must never look
        like a recovery (would clear a real divergence) or a fresh
        divergence (false alarm).
      - HEADs match: recovered — state cleared entirely.
      - New (local, remote) pair (first divergence, or remote moved again
        while still diverged): start the clock fresh, no alert this tick.
      - Same pair, still within grace window: no alert yet.
      - Same pair, past grace window, not yet alerted for this exact pair:
        alert fires once, pair recorded as alerted.
      - Same pair, already alerted: suppressed — no repeat spam every
        15-min tick for the same standing divergence.
    """
    if not local_head or not remote_head:
        return False, dict(state)

    if local_head == remote_head:
        return False, {"diverged_since": None, "diverged_pair": None, "alerted_pair": None}

    pair = (local_head, remote_head)
    if state.get("diverged_pair") != pair:
        return False, {"diverged_since": now, "diverged_pair": pair, "alerted_pair": None}

    diverged_since = state.get("diverged_since") or now
    elapsed = (now - diverged_since).total_seconds()
    if elapsed < grace_seconds:
        return False, {"diverged_since": diverged_since, "diverged_pair": pair,
                        "alerted_pair": state.get("alerted_pair")}

    if state.get("alerted_pair") == pair:
        return False, {"diverged_since": diverged_since, "diverged_pair": pair,
                        "alerted_pair": pair}

    return True, {"diverged_since": diverged_since, "diverged_pair": pair, "alerted_pair": pair}


async def _task_deploy_sync_check() -> None:
    """Every ~15 min: compare local HEAD against origin/<deploy_branch>'s
    HEAD for this process's OWN app root (no cross-environment SSH — prod
    checks main, dev checks its own branch, independently, in-process).

    If they diverge and the divergence persists past a 10-min grace window
    (avoids false-positives during a deploy's own normal build/restart
    time), fires one alert per divergence episode via the log-record +
    event-agent pipeline (`DEPLOY_SYNC_AGENT`, dedicated `telegram_deploy`
    channel). Alert-only; does not auto-redeploy. See module docstring
    above for the incident this guards against.

    Skips entirely (not just "no alert" — no comparison at all) when the
    locally checked-out branch doesn't match `deploy_branch` in
    backend_config.yaml — e.g. a developer running the API locally on
    `workshop` while the repo's `backend_config.yaml` still says
    `deploy_branch: main` would otherwise diverge from origin/main by
    construction and false-page the operator. A real deploy target's
    checkout always matches its own configured `deploy_branch` (`deploy.sh`
    writes both from the same `$BRANCH` value)."""
    await asyncio.sleep(120)  # startup settle — let the process finish booting

    while True:
        try:
            branch = str(config.get("deploy_branch", "main") or "main")
            repo_root = _deploy_sync_repo_root()
            loop = asyncio.get_running_loop()

            local_branch = await loop.run_in_executor(
                None, _deploy_sync_local_branch, repo_root,
            )
            if local_branch and local_branch != branch:
                logger.debug(
                    f"[DEPLOY-SYNC] local branch={local_branch!r} != "
                    f"deploy_branch={branch!r} — skipping (not a deploy target)"
                )
            else:
                local_head, remote_head = await loop.run_in_executor(
                    None, _deploy_sync_git_heads, repo_root, branch,
                )
                if not local_head or not remote_head:
                    logger.warning(
                        f"[DEPLOY-SYNC] could not resolve HEADs this tick "
                        f"(local={local_head!r} remote={remote_head!r})"
                    )
                else:
                    should_alert, new_state = _deploy_sync_decision(
                        local_head, remote_head, timestamp_indian(), _DEPLOY_SYNC_STATE,
                    )
                    _DEPLOY_SYNC_STATE.clear()
                    _DEPLOY_SYNC_STATE.update(new_state)

                    if should_alert:
                        # 2026-11 alert-identity audit fix — this used to
                        # append `{timestamp_display()}` on top of what the
                        # shared header (`format_notification_header()`/
                        # `dispatch_payload()`) already supplies. The body
                        # now carries only the actual message content.
                        message = (
                            f"Local HEAD {local_head[:8]} != origin/{branch} "
                            f"HEAD {remote_head[:8]} for longer than "
                            f"{_DEPLOY_SYNC_GRACE_SECONDS // 60} min — webhook "
                            f"delivery may have been missed. Manual fallback: "
                            f"sudo -u www-data /etc/webhook/dispatch.sh refs/heads/{branch}"
                        )
                        logger.warning(
                            f"[DEPLOY-SYNC] {message}",
                            # "alert" added additively (2026-10-25
                            # tag-unification) so DEPLOY_SYNC_AGENT's
                            # condition (now tag="alert") matches.
                            # 2026-11-06 (operator SSOT instruction) — a
                            # literal process name, not a fake-agent
                            # lookup: no known trigger.
                            extra={"tags": ["deploy", "alert"], "alert_event": "deploy_out_of_sync",
                                   "title": f"Deploy out of sync — {branch}", "body": message,
                                   "source_type": "process", "source_name": "Deploy sync"},
                        )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[DEPLOY-SYNC] iteration failed: {e}")

        await asyncio.sleep(15 * 60)


# ---------------------------------------------------------------------------
# Post-market cron helpers
# ---------------------------------------------------------------------------

async def _run_close_once(state: dict) -> None:
    """Once-daily close-summary sweep — MCX only.

    The trading day spans two close events (NON-MCX/equity ~15:30 IST,
    MCX ~23:30 IST — see CLAUDE.md "Market daily window"), but only ONE
    market-closure report is sent: after MCX settles. Sending it earlier,
    at the NON-MCX close, would report a partial day (MCX still trading)
    hours before the book is actually final. The underlying holdings/
    positions/margins fetch below is always the FULL cross-exchange book
    (never filtered to a segment's own exchanges), so the single MCX-
    triggered report already reflects the complete day across both NSE
    and MCX — no data is lost by skipping the NON-MCX trigger entirely.

    2026-10-28 operator instruction: "even close summary should happen
    only on market open day." The old gate was a bare `now.weekday() < 5`
    — Mon-Fri only, no holiday-calendar lookup at all — so a weekday MCX
    holiday fired the close summary anyway. The gate now calls
    `_market_status_for_segment("commodity", now)`, the same
    calendar-only "is this segment scheduled to trade today" resolver the
    05:35 IST market-status report already uses (see CLAUDE.md "05:35 IST
    market-status alert" / `grammar_tokens/action_send_market_status.py`).
    That function, not a bare `is_trading_day(today, fetch_holidays("MCX"))`
    check, is required here: a plain holiday-set lookup would wrongly
    suppress this report on an MCX evening-open holiday (COM-listed date,
    morning closed, evening trades 17:00-23:30 per
    `evening_open_on_holidays: true` in the commodity YAML block) — a day
    that genuinely needs its close report. `_market_status_for_segment`
    already gets that case right (special-session override > weekend >
    holiday-with-evening-open > holiday > plain weekday), so it is reused
    rather than re-implemented.
    """
    from backend.shared.helpers.utils import is_enabled
    if not is_enabled('market_summary'):
        return
    from backend.shared.helpers.alert_utils import send_summary
    from backend.shared.helpers.summarise import (
        summarise_holdings as _summarise_holdings,
        summarise_positions as _summarise_positions,
    )
    from backend.shared.helpers.settings import get_int as _get_int
    from backend.shared.helpers.app_message import AppMessage, fire as _fire

    close_offset = _get_int(
        "performance.close_summary_offset_min",
        config.get("close_summary_offset_minutes", 15),
    )
    now   = timestamp_indian()
    today = now.date()
    segments = _get_segments()
    seg_state = state.setdefault("close_seg_state", _default_seg_state())

    for seg in segments:
        if seg["name"] != "MCX":
            # Non-MCX (equity) close is intentionally silent — see
            # docstring above. No bookkeeping needed: this segment's
            # trigger is simply never evaluated.
            continue
        ss = seg_state[seg["name"]]
        if ss["last_close"] == today:
            continue
        close_trigger = now.replace(
            hour=seg["hours_end"].hour,
            minute=seg["hours_end"].minute,
            second=0, microsecond=0,
        ) + timedelta(minutes=close_offset)

        if now >= close_trigger:
            from backend.api.algo.grammar_tokens.action_send_market_status import (
                _market_status_for_segment,
            )
            try:
                mcx_status = await _market_status_for_segment("commodity", now)
                mcx_traded_today = bool(mcx_status.get("open"))
            except Exception as e:
                # Fail OPEN (send) rather than silently losing the one
                # report of the day on a transient holiday-calendar
                # lookup failure — matches `_market_status_for_segment`'s
                # own internal fail-open convention on each of its
                # sub-fetches.
                logger.warning(
                    f"Background[cron]: close-summary trading-day check "
                    f"failed for {seg['name']} (sending anyway): {e}"
                )
                mcx_traded_today = True

            if not mcx_traded_today:
                # Confirmed non-trading day for MCX (weekend or a holiday
                # with no evening-open exception) — mark handled so this
                # branch doesn't re-evaluate the calendar on every
                # subsequent 30s tick for the rest of the day.
                ss["last_close"] = today
                logger.info(
                    f"Background[cron]: close summary skipped for "
                    f"{seg['name']} — not a trading day "
                    f"({mcx_status.get('reason') if isinstance(mcx_status, dict) else None})"
                )
                continue

            try:
                try:
                    (df_h, sum_h), (df_p, sum_p) = await asyncio.wait_for(
                        _run(lambda: (_fetch_holdings_direct(), _fetch_positions_direct())),
                        timeout=45,
                    )
                    # Converge onto the same baseline-diff Day P&L SSOT
                    # `_perf_fetch_all_broker_data` uses (positions.py:628-637)
                    # — `_fetch_positions_direct` itself only has the legacy
                    # `apply_day_change_backstop` summary available (it runs
                    # sync, in a thread executor, with no event loop for the
                    # async baseline-pnl DB lookup). Patch prev_close /
                    # prev_settlement_pnl here (async, on the main loop) then
                    # rebuild the summary via `_rebuild_positions_summary` so
                    # this close-summary alert path never disagrees with the
                    # live /api/positions route or the performance-refresh
                    # NavStrip rollup on the same underlying data.
                    try:
                        from backend.api.routes.positions import _override_stale_close_from_snapshot
                        await _override_stale_close_from_snapshot(df_p)
                        sum_p = _rebuild_positions_summary(df_p)
                    except Exception as _poe:
                        logger.warning(
                            f"[BROKER-DAILY] close-summary positions close-override "
                            f"failed (summary unchanged): {_poe}"
                        )
                except asyncio.TimeoutError:
                    logger.warning("[BROKER-TIMEOUT] account=all op=holdings+positions timeout=45s")
                    df_h, sum_h, df_p, sum_p = pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

                try:
                    df_margins = await asyncio.wait_for(
                        _run(_fetch_margins_direct), timeout=45
                    )
                except asyncio.TimeoutError:
                    logger.warning("[BROKER-TIMEOUT] account=all op=margins timeout=45s")
                    df_margins = pd.DataFrame()

                ist_display = timestamp_display()
                _sh = _summarise_holdings(df_h, sum_h, None)
                _sp = _summarise_positions(df_p)
                _label = seg["name"].capitalize()
                # 2026-11-06 (operator SSOT instruction: "the source is
                # process that generated error... keeping the name as
                # agent is not correct") — a literal process name, not a
                # fake-agent lookup: this scheduled close-summary cron
                # has no known trigger. Replaces the prior
                # `get_agent_id_by_slug("market-summary")` round-trip
                # (and its own resolve-failure warning, now moot — a
                # literal string can never fail to resolve).
                await _run(lambda: send_summary(_sh, _sp, ist_display, "close",
                                                label=_label,
                                                df_margins=df_margins,
                                                df_positions=df_p,
                                                source_type="process",
                                                source_name="Market summary"))
                ss["last_close"] = today
                logger.info(f"Background[cron]: close summary sent for {seg['name']}")
                _fire(AppMessage(
                    level="info",
                    tags=["summary", seg["name"]],
                    title=f"{_label} Close",
                    body=f"{_label} close summary sent · {ist_display}",
                ))
            except Exception as e:
                logger.error(f"Background[cron]: close summary failed for {seg['name']}: {e}")


# Last-ditch grace period (2026-09-27 council audit, second-pass
# refinement) — write_nav_snapshot() is called with force=True once IST
# clock time reaches `target + _NAV_FORCE_GRACE`, guaranteeing a
# nav_daily row lands for the day even during a prolonged single-account
# outage. RELATIVE to `target` (not a fixed clock time) deliberately:
#   • MCX's close_time (hence `target` ≈ close+15min) can move via
#     `market_special_sessions` / a snapshot_time override — a FIXED
#     23:55 cutoff could land AT OR BEFORE a retuned `target`, meaning
#     the very first attempt would already be forced and the skip-and-
#     retry protection would never run for that day at all.
#   • The MCX-holiday / weekend fallback (`target` ≈ 15:45 or 16:00) has
#     a MUCH longer 23:45-midnight-equivalent window than the normal
#     23:45 case — a fixed 23:55 cutoff would mean ~8 HOURS of 30s-
#     interval retries (broker fetch + a WARNING log line each) before
#     ever forcing, which is its own operational problem.
# See _run_nav_compute_once's docstring for the full rationale.
_NAV_FORCE_GRACE = timedelta(minutes=10)


def _nav_resolve_clamped_target(mcx_rows: list, non_mcx_rows: list) -> dtime:
    """Resolve `_run_nav_compute_once`'s trigger `target`, extracted to
    keep that function's own cyclomatic complexity under the project's
    radon D-grade gate (pushed from C(15) to D(21) by the inline
    same-day-clamp branches before this extraction).

    Resolution order: MCX's own effective snapshot time, else NON-MCX's
    (MCX holiday/weekend), else the fixed `dtime(16, 0)` last resort.
    Whichever row supplies the value, if THAT row's own `close_time +
    15 min` derivation crosses midnight
    (`exchange_clock._effective_snapshot_day_offset(row) == 1` — e.g.
    MCX's winter non-agri close, 23:55 IST), the target is clamped to
    `dtime(23, 59)` the SAME day instead of the unclamped value rolling
    to the next calendar day — see `_run_nav_compute_once`'s own
    docstring for the operator-chosen tradeoffs this accepts.
    """
    from backend.api.helpers.exchange_clock import (
        _effective_snapshot_time, _effective_snapshot_day_offset,
    )

    target = _effective_snapshot_time(mcx_rows[0]) if mcx_rows else None
    if target is not None and mcx_rows and _effective_snapshot_day_offset(mcx_rows[0]) == 1:
        return dtime(23, 59)  # same-day clamp
    if target is not None:
        return target

    target = _effective_snapshot_time(non_mcx_rows[0]) if non_mcx_rows else None
    if target is not None and non_mcx_rows and _effective_snapshot_day_offset(non_mcx_rows[0]) == 1:
        return dtime(23, 59)  # defensive — NON-MCX never wraps today, kept for symmetry
    if target is not None:
        return target

    return dtime(16, 0)


async def _run_nav_compute_once(state: dict) -> None:
    """Write a NAV snapshot once per day, at the MCX EOD settlement moment
    (MCX close + 15 min ≈ 23:45 IST) — not a fixed 16:00 IST.

    2026-09 fix: the previous fixed `dtime(16, 0)` gate fired hours BEFORE
    MCX's actual close (23:30 IST — MCX trades until then per the Commodity
    segment hours), so the "daily" NAV snapshot always shipped with that
    day's commodity P&L still mid-session, never a true end-of-day figure.
    This reuses the SAME effective-snapshot-time mechanism
    `_sg_recover_mcx_snapshot` (above) already uses for the MCX EOD
    `daily_book` write — `exchange_clock._effective_gate_rows("MCX")` +
    `_effective_snapshot_time(row)` (close_time + `snapshot_time` override,
    else close_time + 15 min) — rather than a second independent literal,
    so both consumers move together if the operator ever retunes MCX's
    close time or a per-day override row.

    `_effective_gate_rows` returns holiday-override rows (open_time=None)
    too, so `_effective_snapshot_time` naturally returns None on an
    MCX-specific holiday (and on full non-trading days — weekends,
    firm-wide holidays) — in that case we fall back to NON-MCX's own
    effective snapshot time (≈15:45 IST) so a same-day NAV row still lands
    for LPs on an equity-only session, rather than silently skipping the
    day; if that too is unavailable (both gates closed), fall back to the
    old fixed 16:00 IST as a last resort.

    The once-per-day latch (`state["nav_done"] == today`) is unchanged —
    still resets naturally at IST date rollover and is popped on a
    skipped write below so the next poll (30s cadence) retries.

    `write_nav_snapshot(force=...)` (2026-09-27 council audit, second-pass
    refinement): the skip-on-understated retry window is short and finite
    — this function only fires between the scheduled snapshot time
    (`target`, ~23:45 IST on a normal day) and IST midnight (`now.time()
    < target` stops firing once `today` rolls over), and there is no
    backfill path for a missed day. Passing `force=True` once the clock
    reaches `target + _NAV_FORCE_GRACE` guarantees SOME row lands for the
    day even during a prolonged single-account outage, rather than
    losing the day permanently — see `_NAV_FORCE_GRACE`'s own docstring
    for why this is relative to `target` rather than a fixed clock time.
    See `write_nav_snapshot`'s own docstring for the full write-policy
    rationale.

    2026-11-21 fix (operator-chosen "same-day clamp") — `target` is a
    BARE time with no date, and `today = now.date()` is a bare calendar
    date, not session-aware. MCX's winter non-agri close (23:55 IST)
    derives a snapshot trigger (`close_time + 15 min`) that crosses
    midnight to 00:10 the NEXT calendar day
    (`exchange_clock._effective_snapshot_day_offset` returns 1 for this
    row). Left alone, `now.time() < target` would be false at almost
    ANY time of day once that happens — confirmed empirically — firing
    a mid-session NAV write almost immediately once `nav_done` resets
    for the new day. Operator-chosen fix shape (not a session-dated
    latch, which would also need the latch/`target_date` semantics
    rewritten): when the resolved row's own derivation wraps, CLAMP
    `target` to 23:59 the SAME day rather than letting it roll to
    tomorrow. This reuses the identical clamp-to-23:59 pattern the
    `_cutoff` fallback below already applies to the force-write grace
    deadline — accepted tradeoffs: NAV fires ~4 minutes after the real
    close instead of ~15, and the force-write grace window collapses to
    (near-)zero on such a day, exactly like the pre-existing `_cutoff`
    fallback's own documented tradeoff for an unusually late target.
    """
    from backend.api.algo.nav import write_nav_snapshot
    from backend.api.helpers.exchange_clock import _effective_gate_rows

    now   = timestamp_indian()
    today = now.date()
    if state.get("nav_done") == today:
        return

    target = _nav_resolve_clamped_target(
        _effective_gate_rows("MCX"), _effective_gate_rows("NON-MCX"),
    )
    if now.time() < target:
        return
    state["nav_done"] = today
    _cutoff_dt = datetime.combine(today, target) + _NAV_FORCE_GRACE
    # If target + grace would roll past midnight (an unusually late
    # target — e.g. a retuned MCX close), fall back to 23:59 so the
    # force-write guarantee still fires SOME time today rather than
    # never (the skip-and-retry protection window is simply shorter on
    # such a day — unavoidable given "must resolve before midnight").
    _cutoff = _cutoff_dt.time() if _cutoff_dt.date() == today else dtime(23, 59)
    force_write = now.time() >= _cutoff
    try:
        # 2026-09-28 audit fix — write_nav_snapshot() computes
        # target=target_date or timestamp_indian().date() AFTER its own
        # (potentially slow) compute_firm_nav() call, which is exactly
        # the operation the force-write path exists to cover when it's
        # degraded/slow (a "prolonged single-account outage" — meaning
        # broker calls are timing out, not just erroring instantly). If
        # that call straddles IST midnight, the un-pinned default lands
        # the row on the NEXT calendar day even though `today` (this
        # function's own, already-stable anchor, captured before any of
        # this started) is the day the snapshot is actually FOR. Pass it
        # through explicitly so the write always lands on the day the
        # retry/force logic above was reasoning about.
        snap = await write_nav_snapshot(target_date=today, force=force_write)
        if snap.get("skipped_write"):
            # 2026-09-27 council audit: write_nav_snapshot() itself
            # decided the recompute is understated (no last-known-good
            # for at least one leg) and skipped the upsert to avoid
            # permanently persisting a wrong number. Pop the latch (same
            # recovery path the exception branch below already uses) so
            # the next 30s poll retries instead of considering today
            # done with no row written at all.
            logger.warning(
                f"Background[cron]: NAV snapshot SKIPPED (understated) for "
                f"{today.isoformat()} — will retry next poll"
            )
            # Once-per-day audit event (not once-per-30s-retry) — a
            # permanently-broken account (e.g. an expired login with no
            # LKG anywhere) would otherwise retry silently ~30 times an
            # hour after 23:45 with zero operator-visible record that
            # NAV history has a gap for today. Guarded the same way the
            # once-per-day nav_done latch itself is (state key resets
            # naturally at IST date rollover since `today` changes).
            if state.get("nav_skip_noted") != today:
                state["nav_skip_noted"] = today
                try:
                    from backend.api.audit import write_audit_event
                    write_audit_event(
                        category="system.nav",
                        action="NAV_SNAPSHOT_SKIPPED",
                        actor_username="system",
                        actor_role="system",
                        target_type="nav_daily",
                        target_id=today.isoformat(),
                        summary=("understated: " + " | ".join(snap.get("understated") or []))[:1000],
                        status_code=200,
                    )
                except Exception:
                    pass
            state.pop("nav_done", None)
            return
        logger.info(
            f"Background[cron]: NAV snapshot ₹{snap['nav']:,.0f} for {today.isoformat()}"
        )
        try:
            from backend.api.audit import write_audit_event
            write_audit_event(
                category="system.nav",
                action="NAV_SNAPSHOT",
                actor_username="system",
                actor_role="system",
                target_type="nav_daily",
                target_id=today.isoformat(),
                summary=(f"₹{snap['nav']:,.0f} · cash=₹{snap.get('cash_total', 0):,.0f}"
                         f" · pos=₹{snap.get('positions_mtm', 0):,.0f}"
                         f" · hold=₹{snap.get('holdings_mtm', 0):,.0f}")[:1000],
            )
        except Exception:
            pass
    except Exception as exc:
        logger.warning(f"Background[cron]: NAV snapshot failed: {exc}")
        state.pop("nav_done", None)  # allow retry next poll
        try:
            from backend.api.audit import write_audit_event
            write_audit_event(
                category="system.nav",
                action="NAV_SNAPSHOT_FAILED",
                actor_username="system",
                actor_role="system",
                target_type="nav_daily",
                target_id=today.isoformat(),
                summary=f"compute failed: {exc}"[:1000],
                status_code=500,
            )
        except Exception:
            pass


async def _strategy_snapshot_notional_by_id(
    s, strategy_ids: list[int],
) -> dict[int, float]:
    """One GROUP BY query for open notional across ALL active strategies
    at once — replaces the old per-strategy SELECT inside the snapshot
    loop (2026-10 audit fix: N+1 query consolidation). Returns a dict
    keyed by strategy_id; a strategy with no open lots simply has no
    entry (caller treats a missing key as 0.0)."""
    from backend.api.models import StrategyLot
    from sqlalchemy import select as _select, func as _func

    if not strategy_ids:
        return {}
    rows = (await s.execute(
        _select(
            StrategyLot.strategy_id,
            _func.sum(StrategyLot.remaining_qty * StrategyLot.open_price),
        )
        .where(StrategyLot.strategy_id.in_(strategy_ids),
               StrategyLot.remaining_qty > 0)
        .group_by(StrategyLot.strategy_id)
    )).all()
    return {int(sid): float(total or 0.0) for sid, total in rows}


async def _strategy_snapshot_algo_pnl_fallback_by_id(
    s, strategy_ids: list[int], open_states: tuple[str, ...],
) -> dict[int, float]:
    """One GROUP BY query for the AlgoOrder.pnl SUM fallback (used when a
    strategy has no ledger entries, or the LTP-marked unrealised feed is
    unavailable) across ALL active strategies at once — same N+1
    consolidation as `_strategy_snapshot_notional_by_id`.

    Defensive try/except (2026-10 audit finding, out of this fix's
    scope to resolve fully): `AlgoOrder` has NO `pnl` column on the
    current model (verified via introspection — `hasattr(AlgoOrder,
    'pnl')` is False). The ORIGINAL per-strategy query this replaces
    referenced the same nonexistent attribute and relied on each
    strategy's own try/except in the caller's loop to swallow the
    resulting AttributeError — silently skipping the INSERT entirely
    for every strategy that hit this branch (open_lots_count == 0, or
    the LTP mark-to-market returned None), for as long as this task has
    run. Hoisting the query to ONE call before the per-strategy loop
    (this fix's whole point) would otherwise turn that into a single
    failure that aborts the ENTIRE snapshot cycle for every strategy —
    a regression. Catching here degrades to the same "fallback
    unavailable, treat as 0.0" outcome per strategy, but — unlike the
    original — still lets the rest of the snapshot (realised_pnl,
    open_lots_count, notional) get written instead of silently writing
    nothing. The underlying gap (AlgoOrder has no live P&L field;
    `routes/strategies.py` references the same nonexistent column) is a
    separate, pre-existing defect flagged for its own fix.
    """
    from backend.api.models import AlgoOrder
    from sqlalchemy import select as _select, func as _func

    if not strategy_ids:
        return {}
    try:
        rows = (await s.execute(
            _select(AlgoOrder.strategy_id, _func.sum(AlgoOrder.pnl))
            .where(AlgoOrder.strategy_id.in_(strategy_ids),
                   AlgoOrder.status.in_(open_states))
            .group_by(AlgoOrder.strategy_id)
        )).all()
        return {int(sid): float(total or 0.0) for sid, total in rows}
    except Exception as exc:
        logger.warning(
            f"strategy_snapshot: AlgoOrder.pnl fallback query failed "
            f"(pre-existing — AlgoOrder has no pnl column): {exc}"
        )
        return {}


async def _run_strategy_snapshot_once(state: dict) -> None:
    """Write per-strategy snapshots at 15:45 IST if not already done today.

    2026-10 audit fix: this was duplicated near-verbatim in
    `_task_strategy_snapshot` (an unscheduled, dead standalone-loop
    task superseded by `_task_post_market_cron` calling this function —
    removed in the same fix). The per-strategy notional and
    AlgoOrder.pnl-fallback SELECTs (2 extra DB round-trips × N active
    strategies) are now each ONE grouped query evaluated before the
    loop. `compute_strategy_pnl` / `compute_unrealised_marked_to_ltp`
    stay per-strategy calls — they're shared with the single-strategy
    detail view (`routes/strategies.py`) and the latter does a
    ticker/broker LTP lookup that doesn't reduce to a single SQL
    aggregate — so this is a partial, not full, N+1 elimination.
    """
    now   = timestamp_indian()
    today = now.date()
    if state.get("strategy_done") == today:
        return
    if now.time() < dtime(15, 45):
        return
    state["strategy_done"] = today
    try:
        from backend.api.database import async_session as _async_session
        from backend.api.models import Strategy, StrategySnapshot
        from backend.api.algo.lot_ledger import (
            compute_strategy_pnl, compute_unrealised_marked_to_ltp,
        )
        from sqlalchemy import select as _select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        async with _async_session() as s:
            strategies = (await s.execute(
                _select(Strategy).where(Strategy.is_active.is_(True))
            )).scalars().all()
            today_ist = timestamp_indian().date()
            written = 0
            _open_states = ("OPEN", "CHASING", "PENDING")
            _strategy_ids = [strat.id for strat in strategies]
            _notional_by_id = await _strategy_snapshot_notional_by_id(s, _strategy_ids)
            _algo_pnl_fallback_by_id = await _strategy_snapshot_algo_pnl_fallback_by_id(
                s, _strategy_ids, _open_states,
            )
            for strat in strategies:
                try:
                    pnl = await compute_strategy_pnl(s, strat.id)
                    notional = _notional_by_id.get(strat.id, 0.0)
                    if pnl["open_lots_count"] > 0:
                        mtm = await compute_unrealised_marked_to_ltp(s, strat.id)
                        unrealised = (
                            mtm if mtm is not None
                            else _algo_pnl_fallback_by_id.get(strat.id, 0.0)
                        )
                    else:
                        unrealised = _algo_pnl_fallback_by_id.get(strat.id, 0.0)
                    stmt = pg_insert(StrategySnapshot).values(
                        strategy_id=strat.id,
                        as_of_date=today_ist,
                        open_lots_count=pnl["open_lots_count"],
                        open_notional=float(notional or 0.0),
                        realised_pnl=pnl["realised_pnl"],
                        unrealised_pnl=float(unrealised or 0.0),
                    ).on_conflict_do_update(
                        index_elements=["strategy_id", "as_of_date"],
                        set_=dict(
                            open_lots_count=pnl["open_lots_count"],
                            open_notional=float(notional or 0.0),
                            realised_pnl=pnl["realised_pnl"],
                            unrealised_pnl=float(unrealised or 0.0),
                        ),
                    )
                    await s.execute(stmt)
                    written += 1
                except Exception as exc:
                    logger.warning(
                        f"strategy_snapshot[cron]: failed for strategy "
                        f"{strat.slug!r} (id={strat.id}): {exc}"
                    )
            await s.commit()
        logger.info(
            f"Background[cron]: strategy snapshot wrote {written} rows "
            f"for {today_ist.isoformat()}"
        )
    except Exception as exc:
        logger.warning(f"Background[cron]: strategy snapshot failed: {exc}")
        state.pop("strategy_done", None)  # allow retry next poll


async def _run_monthly_statement_once(state: dict) -> None:
    """Process any unsent LP monthly statements at 02:00 IST if not already done today."""
    from datetime import date as _date
    from sqlalchemy import select as _select
    from backend.api.database import async_session as _async_session
    from backend.api.models import MonthlyStatement, User
    from backend.shared.helpers.utils import is_enabled

    now   = timestamp_indian()
    today = now.date()
    if state.get("monthly_done") == today:
        return
    if now.time() < dtime(2, 0):
        return
    state["monthly_done"] = today

    if not is_enabled("mail"):
        logger.info("Background[cron]: monthly statement — mail capability off, skipping")
        return
    from backend.shared.helpers.settings import get_bool as _get_bool
    if not _get_bool("notifications.monthly_statement_email", False):
        logger.info("Background[cron]: monthly statement — setting opt-in off, skipping")
        return

    today_ist = timestamp_indian().date()
    first_of_this_month = _date(today_ist.year, today_ist.month, 1)
    prior_period_end = first_of_this_month - timedelta(days=1)
    period_year  = prior_period_end.year
    period_month = prior_period_end.month

    try:
        async with _async_session() as s:
            eligible = (await s.execute(
                _select(User).where(
                    User.is_active.is_(True),
                    User.share_pct > 0,
                    User.email.is_not(None),
                    User.email != "",
                )
            )).scalars().all()
            already_sent = (await s.execute(
                _select(MonthlyStatement.user_id).where(
                    MonthlyStatement.period_year  == period_year,
                    MonthlyStatement.period_month == period_month,
                )
            )).scalars().all()
        sent_ids = set(already_sent)
        pending = [u for u in eligible if u.id not in sent_ids]
        if not pending:
            logger.info(
                f"Background[cron]: monthly statement nothing to send for "
                f"{period_year}-{period_month:02d} (eligible={len(eligible)})"
            )
            return
        logger.info(
            f"Background[cron]: monthly statement processing {len(pending)} LPs "
            f"for {period_year}-{period_month:02d}"
        )
        sent_ok = 0
        for user in pending:
            await _send_one_monthly_statement(user, period_year, period_month)
            sent_ok += 1
            await asyncio.sleep(1)
        logger.info(f"Background[cron]: monthly statement done ({sent_ok}/{len(pending)} sent)")
    except Exception as exc:
        logger.warning(f"Background[cron]: monthly statement cycle failed: {exc}")
        state.pop("monthly_done", None)  # allow retry next poll


async def _run_late_night_once(state: dict) -> None:
    """Nightly cleanup at 02:30 IST — prune expired app_messages rows."""
    now   = timestamp_indian()
    today = now.date()
    if state.get("late_night_done") == today:
        return
    # Window: [02:30, 04:00) IST to avoid a daytime restart re-firing.
    if not (dtime(2, 30) <= now.time() < dtime(4, 0)):
        return
    state["late_night_done"] = today
    try:
        from backend.api.database import async_session as _async_session
        from sqlalchemy import text as _text
        async with _async_session() as s:
            result = await s.execute(_text(
                "DELETE FROM app_messages WHERE retain_until IS NOT NULL AND retain_until <= :today"
            ), {"today": today})
            await s.commit()
            deleted = result.rowcount
        if deleted:
            logger.info(f"Background[cron]: pruned {deleted} expired app_messages rows")
    except Exception as exc:
        logger.warning(f"Background[cron]: app_messages cleanup failed: {exc}")
        state.pop("late_night_done", None)  # allow retry next poll


async def _task_post_market_cron(state: dict) -> None:
    """Single post-market orchestrator replacing four individual nightly tasks.

    Replaces: _task_close, _task_nav_compute, _task_strategy_snapshot,
              _task_monthly_statement.  Also adds late-night app_messages
              pruning (_run_late_night_once).

    Each slot fires once per IST calendar day when its target wall-clock
    time passes. State is keyed on date so each slot auto-resets at
    midnight and remains idempotent across supervisor restarts.

    Poll cadence: 30 s (same as _task_daily_snapshot / _task_market_lifecycle).
    """
    _CRON_POLL_S = 30

    while True:
        await asyncio.sleep(_CRON_POLL_S)
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            continue
        await _run_close_once(state)
        await _run_strategy_snapshot_once(state)
        await _run_nav_compute_once(state)
        await _run_monthly_statement_once(state)
        await _run_late_night_once(state)


async def _supervised(coro_fn, *, name: str, restart_delay: int = 60) -> None:
    """Supervisor wrapper for long-running background tasks.

    Runs ``coro_fn()`` in a loop. If the coroutine raises an unhandled
    exception it is logged and the task is restarted after ``restart_delay``
    seconds, preventing silent task death. CancelledError propagates normally
    so Litestar shutdown still cancels all tasks cleanly.

    Usage::

        asyncio.create_task(_supervised(_task_foo, name="foo"))
        asyncio.create_task(_supervised(lambda: _task_bar(state), name="bar"))
    """
    while True:
        try:
            await coro_fn()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                f"[BG-CRASH] {name} crashed — restarting in {restart_delay}s"
            )
            await asyncio.sleep(restart_delay)


async def on_startup(app) -> None:
    """Start all background tasks. Called by Litestar on startup."""
    logger.info("Background: on_startup entered")
    state: dict = {}
    # Kick the batched WebSocket-event persist loop — collapses bursts of
    # agent fires into one-commit-per-second instead of one-task-per-event.
    from backend.api.routes.algo import start_persist_flush
    logger.info("Background: calling start_persist_flush")
    start_persist_flush()
    # Restore _snapshot_fired_today from DB so SessionGuard doesn't re-fire
    # EOD snapshots that already exist from a prior process run.
    try:
        await _preload_snapshot_sentinels()
    except Exception as _pre_exc:
        logger.warning("Background: sentinel preload failed (non-fatal) — %s", _pre_exc)
    logger.info("Background: running session guard (startup recovery)")
    try:
        await _session_guard()
    except Exception as _sg_exc:
        logger.warning("Background: session guard failed (non-fatal) — %s", _sg_exc)
    logger.info("Background: start_persist_flush done, creating tasks")
    app.state.bg_tasks = [
        # One-shot task (hydrate + spawn, returns quickly) — NOT wrapped in
        # _supervised (which loops forever on any normal return; see
        # _task_market's docstring for why that would tight-loop).
        asyncio.create_task(_task_market(state), name="bg-market"),
        asyncio.create_task(_supervised(_task_news_keepwarm,                   name="bg-news-keepwarm"),   name="bg-news-keepwarm"),
        asyncio.create_task(_supervised(lambda: _task_performance(state),      name="bg-performance"),     name="bg-performance"),
        asyncio.create_task(_supervised(_task_expiry_check,                    name="bg-expiry"),          name="bg-expiry"),
        asyncio.create_task(_supervised(_task_instruments,                     name="bg-instruments"),     name="bg-instruments"),
        asyncio.create_task(_supervised(_task_chain_instruments,               name="bg-chain-instruments"), name="bg-chain-instruments"),
        asyncio.create_task(_supervised(_task_daily_snapshot,                  name="bg-daily-snapshot"),  name="bg-daily-snapshot"),
        asyncio.create_task(_supervised(_task_sim_cleanup,                     name="bg-sim-cleanup"),     name="bg-sim-cleanup"),
        asyncio.create_task(_supervised(_task_mcp_audit_cleanup,               name="bg-mcp-audit-cleanup"), name="bg-mcp-audit-cleanup"),
        asyncio.create_task(_supervised(_task_visitor_log_daily,               name="bg-visitor-log"),     name="bg-visitor-log"),
        asyncio.create_task(_supervised(lambda: _task_sparkline_warm(state),   name="bg-sparkline-warm"),  name="bg-sparkline-warm"),
        asyncio.create_task(_supervised(lambda: _task_ticker_watchdog(state),  name="bg-ticker-watchdog"), name="bg-ticker-watchdog"),
        asyncio.create_task(_supervised(_task_holiday_refresh,                 name="bg-holiday-refresh"), name="bg-holiday-refresh"),
        asyncio.create_task(_supervised(_task_hedge_proxy_regression,          name="bg-hedge-proxy-regression"), name="bg-hedge-proxy-regression"),
        # `_task_trail_stop`/`_task_oco_pair_watcher` registrations removed
        # (Bracket/Template-GTT removal, T3.2, 2026-11) — both tasks, and
        # their ~1,330-line helper cluster, were deleted in the same
        # sub-sprint. See Item 1 of the T3.2 plan for the live-GTT
        # deploy-coupling note (a real `kind=="gtt"` TP entry existed on a
        # live order at the time of this removal; see the sub-sprint
        # report for details).
        asyncio.create_task(_supervised(_task_open_order_watchdog,              name="bg-open-order-watchdog"), name="bg-open-order-watchdog"),
        # "Order poll" (2026-10-23) — periodic, chase-independent
        # broker-truth sweep covering every live OPEN/CANCEL_FAILED
        # order, not just chase-driven ones. See
        # backend/api/algo/order_poll.py's module docstring.
        asyncio.create_task(_supervised(_task_order_poll,                      name="bg-order-poll"),      name="bg-order-poll"),
        # Sprint 3 (auto-close-short-option plan) — generic AGENT_CLOSE
        # hold auto-release scan. See _task_agent_close_auto_release's
        # own docstring for the kill-switch semantics.
        asyncio.create_task(_supervised(_task_agent_close_auto_release,       name="bg-agent-close-auto-release"), name="bg-agent-close-auto-release"),
        # _task_post_market_cron consolidates: close summary, NAV snapshot,
        # strategy snapshot, monthly statement, and late-night app_messages
        # cleanup — all in one poll-and-debounce loop (30 s cadence).
        asyncio.create_task(_supervised(lambda: _task_post_market_cron(state), name="bg-post-market-cron"), name="bg-post-market-cron"),
        asyncio.create_task(_supervised(_task_purge_persistence_caches,        name="bg-purge-persistence"), name="bg-purge-persistence"),
        asyncio.create_task(_supervised(_task_purge_audit_log,                 name="bg-purge-audit-log"), name="bg-purge-audit-log"),
        asyncio.create_task(_supervised(_task_purge_visitor_log,               name="bg-purge-visitor-log"), name="bg-purge-visitor-log"),
        asyncio.create_task(_supervised(_task_purge_impersonation_events,      name="bg-purge-impersonation-events"), name="bg-purge-impersonation-events"),
        asyncio.create_task(_supervised(_task_purge_admin_email_events,        name="bg-purge-admin-email-events"), name="bg-purge-admin-email-events"),
        asyncio.create_task(_supervised(_task_market_lifecycle,                name="bg-market-lifecycle"), name="bg-market-lifecycle"),
        asyncio.create_task(_supervised(_task_funds_offhours,                  name="bg-funds-offhours"),  name="bg-funds-offhours"),
        asyncio.create_task(_supervised(_task_closed_hours_refresh,            name="bg-closed-hours-refresh"), name="bg-closed-hours-refresh"),
        asyncio.create_task(_supervised(_task_warm_backfill,                   name="bg-warm-backfill"),   name="bg-warm-backfill"),
        asyncio.create_task(_supervised(_task_perf_snapshot,                   name="bg-perf-snapshot"),   name="bg-perf-snapshot"),
        asyncio.create_task(_supervised(_task_purge_perf_snapshots,            name="bg-purge-perf-snapshots"), name="bg-purge-perf-snapshots"),
        asyncio.create_task(_supervised(_task_broker_issue_daily,               name="bg-broker-daily"),         name="bg-broker-daily"),
        asyncio.create_task(_supervised(_task_deploy_sync_check,                name="bg-deploy-sync-check"), name="bg-deploy-sync-check"),
    ]
    # Mode 2 (real-data paper) runs on BOTH main and dev branches.
    # The PaperTradeEngine singleton processes its open-order book against
    # real Kite quotes every 5 s so paper orders follow a realistic chase
    # lifecycle (fill / modify / unfilled) without ever hitting Kite's
    # order endpoint.  The live agent engine is a separate concern gated
    # inside _task_performance by its own is_prod_branch check; paper mode
    # is independent of that gate and must be active wherever operators
    # can select PAPER (including dev.ramboq.com).
    from backend.api.algo.paper import get_prod_paper_engine
    paper_engine = get_prod_paper_engine()
    # Re-register OPEN paper orders from the DB so a service restart
    # doesn't leave in-flight chases stranded (their AlgoOrder rows
    # would stay OPEN forever otherwise).
    try:
        recovered = await paper_engine.recover_from_db()
        if recovered:
            logger.info(f"Background: paper engine recovered {recovered} "
                        "OPEN order(s) from previous run")
    except Exception as e:
        logger.warning(f"Background: paper engine recovery failed: {e}")
    # Restart any live chase_order tasks that were interrupted by a
    # service restart (OPEN + engine=live + next_attempt_at IS NOT NULL
    # + updated_at > 120 s ago).
    try:
        await asyncio.sleep(3)  # allow SQLAlchemy pool to bind before first DB query
        await recover_live_chases()
    except Exception as e:
        logger.warning(f"Background: live chase recovery failed: {e}")
    app.state.bg_tasks.append(
        asyncio.create_task(paper_engine.tick_loop(interval_seconds=5),
                            name="bg-paper-chase")
    )
    logger.info("Background: all tasks started (market, performance, post-market-cron, "
                "expiry, instruments, daily-snapshot, visitor-log, sparkline-warm, "
                "ticker-watchdog, paper-chase)")


async def on_shutdown(app) -> None:
    """Cancel all background tasks. Called by Litestar on shutdown."""
    tasks: list[asyncio.Task] = getattr(app.state, 'bg_tasks', [])
    for task in tasks:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    # _DAILY_CONTENT_TASK is spawned dynamically (from _task_market's
    # startup call or _task_holiday_refresh's 05:30 wake-up), not part of
    # app.state.bg_tasks — cancel it explicitly so shutdown doesn't leave
    # a dangling market/news refresh mid-flight.
    global _DAILY_CONTENT_TASK
    if _DAILY_CONTENT_TASK is not None and not _DAILY_CONTENT_TASK.done():
        _DAILY_CONTENT_TASK.cancel()
        try:
            await _DAILY_CONTENT_TASK
        except asyncio.CancelledError:
            pass
    _executor.shutdown(wait=False)
    logger.info("Background: all tasks stopped")
