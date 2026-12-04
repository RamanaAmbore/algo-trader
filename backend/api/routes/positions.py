"""Positions endpoint — returns per-account rows and summary."""

import re
import pandas as pd
import polars as pl
from litestar import Controller, Request, get
from litestar.exceptions import HTTPException
from typing import Optional

from backend.api.algo.pnl_math import (
    apply_day_change_backstop,
    decomposed_intraday_pnl,
    naive_day_pnl,
    recompute_row_percentages,
)
from backend.api.cache import get_or_fetch, invalidate
from backend.api.helpers.ltp_patch import apply_ltp_patch, positions_policy
from backend.api.helpers.price_resolver import resolve_current_price
from backend.api.helpers.snapshot_gate import (
    _any_segment_open, closed_hours_or_broker, is_exchange_closed_now,
    latest_snapshot_ltp_map,
)
from backend.api.routes.positions_helpers import (
    _is_broker_outage,
    apply_scope_and_mask,
    build_row_from_snapshot_raw,
    build_summary_from_rows,
    build_symbol_summary_from_rows,
    merge_paper_into_live,
)
from backend.api.schemas import (
    PositionsResponse, PositionRow, PositionsSummaryRow, PositionsSymbolSummaryRow,
)
from backend.brokers import broker_apis
from backend.shared.helpers.date_time_utils import timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# `PositionsResponse.theoretical_daily_loss` (the portfolio-wide aggregate)
# is NO LONGER populated from this route — 2026-12-01 redesign. The old
# wrapper `_live_theoretical_daily_loss()` read `agent_engine.
# get_live_theoretical_daily_loss()`, an in-process cache published once
# per LIVE background tick (`agent_engine._publish_live_theo_daily_loss`,
# called from `run_cycle`). That cache is process-memory-only with no DB
# persistence, so a backend restart — or simply no sim/replay driver ever
# having run this session on dev — left it permanently `None`, and it
# could never populate at all during the closed overnight/weekend window
# (no live tick is possible with no broker connection). Every OTHER
# NavStrip value is computed fresh per request from durable `daily_book`
# data and has no such restart-fragility; this field was the one
# exception.
#
# Replaced by a NEW per-ROW field, `PositionRow.model_day_pnl` (see
# schemas.py for its full semantics), computed fresh on EVERY request by
# `_enrich_model_day_pnl()` below from durable `daily_book`/
# `ohlcv_daily` data only — the same restart-proof, closed-hours-correct
# pattern the derivatives Payoff chart's own theoretical reprice already
# uses. The frontend sums the per-row values itself.
#
# `agent_engine.py`'s own `_LIVE_THEO_DAILY_LOSS_CACHE` /
# `_publish_live_theo_daily_loss()` / `get_live_theoretical_daily_loss()`
# are a SEPARATE, already-shipped, already-tested feature
# (`loss-positions-total`'s leaf 3 — a real-money loss-GUARD, not a
# display value) and are intentionally left completely untouched by this
# change; this route no longer calls them, but they are still called from
# `agent_engine.run_cycle()` for the guard's own purposes.
#
# The schema field `PositionsResponse.theoretical_daily_loss` itself is
# KEPT (not removed) — `positions_helpers.py:_apply_trader_scope()` still
# references it (nulls it for trader-scoped responses) and removing the
# field would break that unrelated, already-correct masking logic. Every
# `PositionsResponse(...)` construction below simply stops passing it, so
# it now always defaults to `None` (its own schema default) — a safe,
# additive, backward-compatible wire-shape change (see
# `test_positions_theoretical_daily_loss_field.py::TestSchemaNullSafety`).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Lot-waterfall auto-pairing
# ---------------------------------------------------------------------------

# Matches the expiry/strike/type block at the end of a trading symbol.
# Two alternatives (applied left-to-right):
#   1. Month-code expiry: 24AUG + optional suffix → BANKNIFTY24AUGFUT, CRUDEOIL24AUGFUT
#   2. Numeric strike + type suffix → NIFTY24800CE
_EXPIRY_RE = re.compile(
    r'\d{2}[A-Z]{3,}\d*(CE|PE|FUT|OPT|BE|BEF)?$'
    r'|\d+(CE|PE|FUT|OPT|BE|BEF)$',
    re.IGNORECASE,
)


def _root_symbol(tradingsymbol: str) -> str:
    """Strip expiry / strike / type suffixes to get the underlying root name.

    Examples:
        NIFTY24800CE    → NIFTY
        BANKNIFTY24AUGFUT → BANKNIFTY
        CRUDEOIL24AUGFUT  → CRUDEOIL
        GOLDM24AUGFUT     → GOLDM
        INFY              → INFY
    """
    s = tradingsymbol.upper()
    # Step 1 — strip month-code expiry blocks (BANKNIFTY24AUGFUT → BANKNIFTY)
    #           and numeric-strike+type blocks (NIFTY24800CE → NIFTY).
    s = _EXPIRY_RE.sub('', s)
    # Step 2 — mop up any remaining trailing digits.
    s = re.sub(r'\d+$', '', s)
    return s or tradingsymbol.upper()


def _option_type(tradingsymbol: str) -> "str | None":
    """Derive CE/PE option type from the tradingsymbol's own suffix.

    Deliberately a plain suffix check on the string itself (same mechanism
    as `_root_symbol` above) — NOT an instruments-cache/metadata lookup. A
    cache lookup could return None for an expired/unparseable contract, and
    two unrelated Nones would silently re-collide back into the same group,
    reintroducing a milder version of the CE/PE cross-pairing bug this
    function exists to prevent.

    Requires a DIGIT immediately before the CE/PE suffix (the strike), not
    a bare `endswith` — an equity tradingsymbol like "RELIANCE" or
    "BAJFINANCE" also ends in "CE" and would otherwise be misclassified as
    a call option, silently grouping it with real CE option legs sharing
    the same (account, root) and risking a false pair. Mirrors the
    frontend's `_optTypeFallback` (`lotPairSplit.js`) which has the same
    digit-anchored requirement for the same reason.

    Examples:
        NIFTY24800CE      → "CE"
        NIFTY24800PE      → "PE"
        BANKNIFTY24AUGFUT → None
        INFY              → None
        RELIANCE          → None  (equity — ends in "CE" but no strike digit)
    """
    s = tradingsymbol.upper()
    if re.search(r"\dCE$", s):
        return "CE"
    if re.search(r"\dPE$", s):
        return "PE"
    return None


def _auto_pair_positions(rows: "list[PositionRow]") -> "list[PositionRow]":
    """Lot-waterfall auto-pairing.

    Groups rows by (account, root_symbol, option_type). The option_type
    dimension (CE / PE / None for futures-equity) is required so that a CE
    leg can never be waterfall-matched against a PE leg of the same
    root/account just because they happen to have opposite sign and equal
    magnitude — CE and PE are economically unrelated instruments and must
    never be treated as a "pair". Within each group, waterfall-matches
    longs vs shorts by quantity (largest first).

    Pair labels ("P1", "P2", ...) are GLOBALLY sequential across every
    group, not reset to "P1" at the start of each one (operator, 2026-10-17:
    "every group in legs and positions has p1... each group should have a
    different value"). Groups are visited in a DETERMINISTIC sort order
    (account, root, option_type) — not raw dict/insertion order, which
    depends on whatever order the broker API happened to return rows in —
    so the same position book always produces the same global numbering
    regardless of API response ordering. Unmatched remainder → is_orphan=True.

    paired_qty = lots matched into the pair
    orphan_qty = abs(quantity) - paired_qty (unmatched lots on this row)
    """
    import msgspec as _msc

    if not rows:
        return rows

    # Group rows by (account, root_symbol, option_type). We work on indices
    # so we can accumulate replacements without mutating the original list.
    from collections import defaultdict
    groups: dict[tuple[str, str, "str | None"], list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        key = (r.account, _root_symbol(r.tradingsymbol), _option_type(r.tradingsymbol))
        groups[key].append(i)

    # Build the result list pre-populated with the originals; we will
    # replace individual entries as we go.
    result: list[PositionRow] = list(rows)

    # Global pair counter — shared across every group so labels never
    # restart at "P1" for a second root/option-type bucket. Groups are
    # sorted by key (option_type's `None` coerced to '' — a bare string
    # compare, since None < str comparisons raise in Python 3) so the
    # numbering is reproducible regardless of row arrival order.
    pair_n = 1
    for (_account, _root, _opt_type), indices in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")
    ):
        # Partition into longs, shorts, and flat (quantity == 0).
        longs: list[tuple[int, int]] = []   # (original_index, abs_qty)
        shorts: list[tuple[int, int]] = []
        for i in indices:
            q = rows[i].quantity
            if q > 0:
                longs.append((i, q))
            elif q < 0:
                shorts.append((i, abs(q)))
            # q == 0: no action — defaults (is_orphan=False, pair_group_key=None,
            # paired_qty=0, orphan_qty=0) are already correct.

        # Sort each side largest-first.
        longs.sort(key=lambda t: t[1], reverse=True)
        shorts.sort(key=lambda t: t[1], reverse=True)

        # Waterfall matching. `pair_n` is the GLOBAL counter from outside
        # this loop — intentionally not reset here (see docstring).
        # Use mutable lists of [index, remaining_qty] for in-place reduction.
        longs_q: list[list] = [[i, q] for i, q in longs]
        shorts_q: list[list] = [[i, q] for i, q in shorts]

        while longs_q and shorts_q:
            li, lq = longs_q[0]
            si, sq = shorts_q[0]
            match_qty = min(lq, sq)
            key_label = f"P{pair_n}"

            result[li] = _msc.structs.replace(
                rows[li],
                is_orphan=False,
                pair_group_key=key_label,
                paired_qty=match_qty,
                orphan_qty=lq - match_qty,
            )
            result[si] = _msc.structs.replace(
                rows[si],
                is_orphan=False,
                pair_group_key=key_label,
                paired_qty=match_qty,
                orphan_qty=sq - match_qty,
            )

            longs_q[0][1] -= match_qty
            shorts_q[0][1] -= match_qty
            if longs_q[0][1] == 0:
                longs_q.pop(0)
            if shorts_q[0][1] == 0:
                shorts_q.pop(0)
            pair_n += 1

        # Remaining entries in longs_q / shorts_q after the waterfall
        # are either:
        #   a) rows that were NEVER matched (pair_group_key still None on
        #      result[i]) → mark is_orphan=True.
        #   b) rows that were PARTIALLY matched and have leftover qty
        #      (pair_group_key already set on result[i]) → already written
        #      correctly with the right orphan_qty; only need to touch
        #      is_orphan which is already False — leave them alone.
        for entry in longs_q + shorts_q:
            i, rem_qty = entry
            if result[i].pair_group_key is None:
                # Never matched — full orphan.
                result[i] = _msc.structs.replace(
                    rows[i],
                    is_orphan=True,
                    pair_group_key=None,
                    paired_qty=0,
                    orphan_qty=rem_qty,
                )
            # else: already written in the waterfall loop with the correct
            # paired_qty / orphan_qty; is_orphan is False (correct).

    return result


def _auto_pair_same_side_hedges(rows: "list[PositionRow]") -> "list[PositionRow]":
    """Same-side CE+PE hedge detection ("S-groups").

    `_auto_pair_positions` above only matches OPPOSITE-sign legs within the
    same (account, root_symbol, option_type) — it structurally cannot
    detect a same-side hedge (operator, 2026-10-17: "sell pe, sell ce are
    week hedges" — a short strangle/straddle), because option_type is part
    of its grouping key specifically to prevent CE/PE cross-pairing, and
    same-side legs never have opposite sign within the same option_type to
    begin with. Run this function AFTER `_auto_pair_positions` on its own
    output to catch exactly that case.

    Eligibility — PURE orphans only: a row qualifies only when
    `pair_group_key is None and is_orphan is True`, i.e. `_auto_pair_positions`
    never matched any portion of it. A row that was even partially
    P-matched is left untouched — representing a row as a member of BOTH a
    P-group and an S-group at once would need two pairing fields on one
    row, which `pair_group_key` (a single string) can't hold. That's a
    separate, bigger decision (the same accumulation limitation already
    flagged for multi-pair-group rows); this function only covers the
    clean case of a leg with no opposite-side counterpart at all.

    Grouped by (account, root_symbol) — no option_type in the key this
    time, since the whole point is to bridge CE and PE. Within a group,
    split by transaction SIGN (same-side means same sign: a straddle is
    bought-CE+bought-PE or sold-CE+sold-PE, never one of each — that would
    be a directional spread, not a hedge). Within each sign bucket, CE
    orphans are waterfall-matched against PE orphans (largest-first, same
    shape as the P-pass's longs-vs-shorts loop). Futures/equity rows
    (`option_type is None`) are never eligible.

    Labels are "S1", "S2", ... — a counter entirely separate from the "P"
    counter above, so "P1"/"S1" never collide; also globally sequential,
    never reset per group.
    """
    import msgspec as _msc

    if not rows:
        return rows

    from collections import defaultdict
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        if r.pair_group_key is not None or not r.is_orphan:
            continue
        opt = _option_type(r.tradingsymbol)
        if opt is None:
            continue
        groups[(r.account, _root_symbol(r.tradingsymbol))].append(i)

    result: list[PositionRow] = list(rows)
    hedge_n = 1
    for (_account, _root), indices in sorted(groups.items(), key=lambda kv: kv[0]):
        by_sign: "dict[int, dict[str, list[tuple[int, int]]]]" = {
            1: {"CE": [], "PE": []}, -1: {"CE": [], "PE": []},
        }
        for i in indices:
            q = rows[i].quantity
            if q == 0:
                continue
            sign = 1 if q > 0 else -1
            opt = _option_type(rows[i].tradingsymbol)
            by_sign[sign][opt].append((i, abs(q)))

        for sign in (1, -1):
            ce_q = sorted(by_sign[sign]["CE"], key=lambda t: t[1], reverse=True)
            pe_q = sorted(by_sign[sign]["PE"], key=lambda t: t[1], reverse=True)
            ce_q = [[i, q] for i, q in ce_q]
            pe_q = [[i, q] for i, q in pe_q]

            while ce_q and pe_q:
                ci, cq = ce_q[0]
                pi, pq = pe_q[0]
                match_qty = min(cq, pq)
                key_label = f"S{hedge_n}"

                result[ci] = _msc.structs.replace(
                    rows[ci],
                    is_orphan=False,
                    pair_group_key=key_label,
                    paired_qty=match_qty,
                    orphan_qty=cq - match_qty,
                )
                result[pi] = _msc.structs.replace(
                    rows[pi],
                    is_orphan=False,
                    pair_group_key=key_label,
                    paired_qty=match_qty,
                    orphan_qty=pq - match_qty,
                )

                ce_q[0][1] -= match_qty
                pe_q[0][1] -= match_qty
                if ce_q[0][1] == 0:
                    ce_q.pop(0)
                if pe_q[0][1] == 0:
                    pe_q.pop(0)
                hedge_n += 1

            # Leftover (never matched at all) rows keep their existing
            # is_orphan=True / pair_group_key=None from _auto_pair_positions
            # — nothing to do; they were already correct going in.

    return result


# ---------------------------------------------------------------------------
# GTT annotation helpers
# ---------------------------------------------------------------------------

async def _fetch_gtt_set(session) -> "set[tuple[str, str]]":
    """Return {(account, symbol)} for OPEN AlgoOrders that have a gtt_order_id."""
    from sqlalchemy import text as _sql_text
    rows = await session.execute(_sql_text(
        "SELECT account, symbol FROM algo_orders "
        "WHERE status = 'OPEN' AND gtt_order_id IS NOT NULL"
    ))
    return {(r.account, r.symbol) for r in rows}


def _annotate_gtt(rows: "list[PositionRow]", gtt_set: "set[tuple[str, str]]") -> "list[PositionRow]":
    import msgspec as _msc
    return [_msc.structs.replace(r, has_gtt=(r.account, r.tradingsymbol) in gtt_set) for r in rows]


# ---------------------------------------------------------------------------
# Closed-hours snapshot helpers
# ---------------------------------------------------------------------------

# The 08:00 IST boundary of the trading SESSION that a `captured_at` value
# falls into — derived PURELY from `captured_at`, never from the `date`
# column (2026-09 Day P&L audit round 3, item #1). Lifted to a module
# constant (not inlined per call site) so `_positions_snapshot`'s
# `latest_batch` CTE and the regression test that proves its behavior
# against a real Postgres instance both execute the EXACT same SQL text —
# a hand-copied test mirror can silently drift from the real query.
#
# `date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') -
# INTERVAL '8 hours') + INTERVAL '8 hours'` shifts captured_at back 8h,
# truncates to the calendar day, then shifts forward 8h again — landing on
# the 08:00 IST start of the `[08:00, next 08:00)` trading-day window
# `captured_at` itself falls into, regardless of whichever calendar day
# the `date` column happens to carry.
_SESSION_ANCHOR_CUTOFF_TS_SQL = (
    "(date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') - INTERVAL '8 hours')"
    " + INTERVAL '8 hours') AT TIME ZONE 'Asia/Kolkata'"
)

async def _union_and_filter_expiry_frozen_rows(
    raw_rows: list, now_ist: "object",
) -> list:
    """Layer the expiry-day-final freeze onto `_positions_snapshot`'s raw
    rows. See `backend.api.algo.expiry_freeze` module docstring for the
    full operator rule and the "why 08:00 IST" precedent this reuses.
    Two independent operations, both keyed off the SAME per-row
    classification (`expiry_status`):

      1. UNION IN a row this query's own `latest_batch` join would
         otherwise mask. That join selects only ONE `captured_at` per
         ACCOUNT (`db.captured_at = lb.max_at`) — an account holding both
         a still-actively-traded symbol (fresh batch every day, e.g.
         CRUDEOIL) and an expired-but-still-frozen symbol (older batch,
         e.g. GOLD/GOLDM) only ever has the fresher batch selected, so the
         expired symbol's row is silently hidden every single night even
         though it still exists in the DB and is still inside its freeze
         window (2026-09 investigation, account ZG0790). This is a
         genuine bug independent of whether the market is open or closed
         — the dedicated `frozen_candidates` lookup below finds each
         (account, symbol)'s own most-recent row directly, sidestepping
         the account-level `latest_batch` join entirely.

      2. FILTER OUT a row (from EITHER source) whose freeze window has
         ALREADY ended (`expiry_status == "refresh_eligible"`). This is a
         DEFENSIVE BACKSTOP, not the primary refresh mechanism — the
         primary mechanism is `closed_hours_or_broker` switching back to
         the live broker fetch the instant any segment reopens, which
         naturally stops returning an expired contract with zero code
         here. This backstop only matters for (a) a broker outage DURING
         market-open hours, which falls back to this same snapshot reader
         (`source='snapshot-fallback'`) and could otherwise resurface an
         already-obsolete row, and (b) a delayed/failed daily_snapshot
         prune run. Excluded outright rather than flagged stale — see
         CLAUDE.md's "Staleness indicator freeze rule": past its own
         refresh boundary the correct state is "this position no longer
         exists", which is different from "degraded data for an existing
         position" (what `stale_accounts` denotes elsewhere in this
         route) — marking it stale would wrongly imply the whole ACCOUNT
         is degraded when only this one already-obsolete row is affected.

      3. SECOND, GENERAL-PURPOSE exclusion check for rows `expiry_status`
         classifies as `"not_expiry"` (2026-09-29 second GOLDM finding,
         account ZJ6294): `expiry_status` only recognises a row as a
         freeze candidate when its OWN `captured_at` session matches the
         contract's expiry-day session exactly
         (`expiry_if_closed_on_own_expiry_day`). It has no answer for "the
         write cadence for this account/symbol stalled some days BEFORE
         the contract's own expiry, then the contract expired without a
         fresh write ever landing on its expiry day" — ZJ6294's GOLDM legs
         last wrote a `kind='positions'` row on 2026-09-18, seven days
         before the contract's real 2026-09-25 expiry, so
         `expiry_if_closed_on_own_expiry_day` returns `None` and
         `expiry_status` returns `"not_expiry"` — the row is never even
         considered a freeze candidate and sails through unfiltered,
         served as an ordinary current position indefinitely. This is a
         distinct gap from the `"frozen"`/`"refresh_eligible"` path above,
         which requires that expiry-day capture to exist at all.
         `is_live_row_past_freeze_window` (the live-fetch-path predicate,
         `expiry_freeze.py`) answers a strictly more general question —
         "has this contract's OWN expiry passed, and has the next-
         market-open freeze boundary after that expiry also elapsed" —
         with no dependency on any particular row's capture session, so it
         correctly covers this stalled-cadence case too. Applied ONLY when
         `expiry_status` already said `"not_expiry"`; the existing
         `"frozen"` / `"refresh_eligible"` branches above are completely
         untouched. Safe for the "closed, not expired" case (module
         docstring): a row captured while the contract still has time left
         has `expiry >= now_ist.date()` at the moment this check runs (the
         contract genuinely hasn't expired yet), so
         `is_live_row_past_freeze_window`'s fast, no-I/O path returns
         `False` immediately regardless of how stale the row's own capture
         is — this only ever fires once the contract's OWN expiry date is
         in the past relative to `now_ist` AND the freeze boundary has
         elapsed.

    Every row is a 10..16-column tuple matching the main query's SELECT
    shape (see `_positions_snapshot`'s inline column comment); frozen
    candidates unioned in here are padded to that same shape with
    `prev_ltp` / `prev_settlement_pnl` / `prev_settlement_kind` /
    `prev_settlement_qty` left `None` — this row's own already-frozen
    `total_pnl` / `day_pnl` / `previous_close` (all captured at expiry)
    are shown VERBATIM per the operator's "preserve exactly" rule; no
    baseline-diff re-derivation is meaningful for a contract that can no
    longer trade.
    """
    from backend.api.algo.expiry_freeze import expiry_status, is_live_row_past_freeze_window
    from backend.api.database import async_session as _async_session
    from sqlalchemy import text as _sql_text

    already_seen = {(r[0], r[1]) for r in raw_rows}  # (account, symbol)
    frozen_candidates: list = []
    try:
        async with _async_session() as session:
            frozen_result = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol)
                       account, symbol, exchange, qty, avg_cost, ltp, day_pnl,
                       total_pnl, payload_json, captured_at,
                       prev_close AS previous_close, prev_close_backup
                FROM daily_book
                WHERE kind = 'positions'
                  AND qty != 0
                  AND ltp IS NOT NULL AND ltp > 0
                  AND captured_at >= NOW() - INTERVAL '45 days'
                ORDER BY account, symbol, captured_at DESC
            """))
            frozen_candidates = frozen_result.all()
    except Exception as exc:
        logger.warning(f"positions snapshot: expiry-freeze candidate query failed: {exc}")

    union_rows = list(raw_rows)
    for fc in frozen_candidates:
        f_account, f_symbol, f_exchange = fc[0], fc[1], fc[2]
        if (f_account, f_symbol) in already_seen:
            continue
        status = await expiry_status(f_symbol, fc[9], f_exchange, now_ist)
        if status == "frozen":
            union_rows.append((
                fc[0], fc[1], fc[2], fc[3], fc[4], fc[5], fc[6],
                fc[7], fc[8], fc[9], fc[10], None, None, fc[11], None, None,
            ))
            already_seen.add((f_account, f_symbol))

    filtered_rows = []
    for r in union_rows:
        status = await expiry_status(r[1], r[9], r[2], now_ist)
        if status == "refresh_eligible":
            continue
        if status == "not_expiry" and await is_live_row_past_freeze_window(r[1], r[2], now_ist):
            continue
        filtered_rows.append(r)
    return filtered_rows


async def _filter_expired_live_rows(raw: "pd.DataFrame", now_ist: "object") -> "pd.DataFrame":
    """Live-fetch-path counterpart to `_union_and_filter_expiry_frozen_rows`
    — fixes the 2026-09-29 incident (account ZJ6294) where the LIVE broker
    fetch (`_fetch()`, this function's caller) kept returning expired MCX
    GOLDM SEP option contracts as non-zero-qty positions with real, wrong
    P&L attached, well past their own freeze boundary. `daily_book` had no
    row for GOLDM newer than the prior Friday's settlement snapshot, so
    `_positions_snapshot` (the closed-hours DB path) was never the source
    and was already confirmed correct — this function hardens the OTHER
    path, the live broker fetch, which had no expiry filter at all.

    See `backend.api.algo.expiry_freeze.is_live_row_past_freeze_window`'s
    docstring for why this is a live-fetch-specific predicate, distinct
    from `expiry_status`/`expiry_if_closed_on_own_expiry_day` (those
    require a `daily_book` capture-session `captured_at` to compare
    against a contract's own expiry-day session; a live-fetched row has
    no such history — it's a "right now" broker read).

    Operates on the UNIQUE `(tradingsymbol, exchange)` pairs present in
    *raw*, not per-row, so two accounts holding the same expired symbol
    (this incident: both ZJ6294 and ZG0790 held overlapping GOLDM
    strikes) only check each pair once. Checks run concurrently via
    `asyncio.gather` since the check set is small (one poll's positions
    book) and each check may need a DB round-trip (holiday calendar) only
    for the rare past-expiry symbol.

    Called from `_fetch()` BEFORE `backfill_market_data` /
    `_override_stale_ltp_from_ticker` / `_patch_raw_positions` /
    `_apply_flat_row_hygiene` all run, so a filtered-out row never reaches
    `_build_polars_summary` / `_build_polars_symbol_summary` either — this
    matters because the bug also corrupts account/symbol P&L ROLLUPS, not
    just the per-row display.

    No-ops (returns *raw* unchanged) when *raw* is empty or lacks a
    `tradingsymbol` column — mirrors this file's other defensive
    DataFrame-column guards (e.g. `_apply_flat_row_hygiene`).
    """
    if raw.empty or 'tradingsymbol' not in raw.columns:
        return raw

    from backend.api.algo.expiry_freeze import is_live_row_past_freeze_window
    import asyncio as _asyncio

    has_exchange = 'exchange' in raw.columns
    pair_list = list({
        (str(raw.at[i, 'tradingsymbol']), str(raw.at[i, 'exchange']) if has_exchange else None)
        for i in raw.index
    })
    if not pair_list:
        return raw

    results = await _asyncio.gather(*(
        is_live_row_past_freeze_window(sym, exch, now_ist) for sym, exch in pair_list
    ))
    stale_pairs = {pair for pair, is_stale in zip(pair_list, results) if is_stale}
    if not stale_pairs:
        return raw

    def _row_key(i) -> tuple:
        return (str(raw.at[i, 'tradingsymbol']), str(raw.at[i, 'exchange']) if has_exchange else None)

    keep_mask = [_row_key(i) not in stale_pairs for i in raw.index]
    filtered = raw.loc[keep_mask].reset_index(drop=True)
    dropped_n = len(raw) - len(filtered)
    if dropped_n:
        logger.warning(
            "positions live-fetch: filtered %d row(s) past their own "
            "expiry freeze window (stale symbol/exchange pairs=%s)",
            dropped_n, sorted(stale_pairs),
        )
    return filtered


async def _positions_snapshot() -> Optional[PositionsResponse]:
    """Read the most-recent pre-today daily_book[kind='positions'] snapshot
    and reconstruct a PositionsResponse from it.

    Returns None when:
      - no snapshot exists yet (first ever deploy)
      - the DB query fails

    The response's `as_of` field carries the UTC ISO-8601 string of the
    most-recent captured_at so the frontend can surface "as of <time>".
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    from backend.shared.helpers.date_time_utils import timestamp_indian as _ts_indian

    _now_ist = _ts_indian()
    # Floor-date, not bare now_ist.date() (2026-10-20 fix, D1a follow-up).
    # daily_snapshot.py's EOD writer now stamps a post-midnight close/
    # close_settled row's `date` column via session_date_of() (the 08:00
    # IST trading-session boundary), so a write landing at e.g. 23:46 IST
    # is dated THAT calendar day — never "tomorrow". Comparing the qty=0
    # keep-filter below against bare now_ist.date() during the 00:00-08:00
    # IST closed window meant a flat (qty=0) position closed in
    # yesterday's own EOD batch (now correctly dated yesterday, post-D1a)
    # silently failed `db.date = :today_ist` and vanished from the
    # closed-hours grid — a genuine regression D1a exposed (CLAUDE.md's
    # Staleness-indicator-freeze rule treats a disappearing flat/closed
    # position the same as any other blanked-out surface).
    #
    # A single session_date_of(now) substitution only covers the first
    # 8 hours after midnight — it does NOT survive a full weekend or
    # holiday, because session_date_of() advances to a NEW "session day"
    # at every 08:00 IST boundary even when no genuinely new trading
    # session exists that day (Saturday, Sunday, an NSE holiday). Fixed
    # properly: walk the floor date BACK from session_date_of(now) while
    # it's not a real NSE trading day (bounded to 10 iterations, mirroring
    # expiry_freeze.next_market_open_ist's own bound), then compare
    # `db.date >= :today_ist` (not `=`) — `>=` is required, not just the
    # floor walk alone, because a batch CAN legitimately be dated on a
    # holiday itself (e.g. MCX's own evening-session EOD write on an NSE
    # holiday) — stepping the floor back past that holiday while still
    # requiring exact equality would incorrectly exclude that same-day
    # batch. is_trading_day() is called WITHOUT exchange=/now= so this
    # never triggers a live Kite probe.
    import asyncio as _asyncio
    from datetime import timedelta
    from backend.brokers.broker_apis import fetch_holidays as _fetch_holidays
    from backend.shared.helpers.date_time_utils import is_trading_day as _is_trading_day
    from backend.api.algo.expiry_freeze import session_date_of
    try:
        _nse_holidays = await _asyncio.to_thread(_fetch_holidays, "NSE")
    except Exception:
        _nse_holidays = set()
    _floor_date = session_date_of(_now_ist)
    for _ in range(10):
        if _is_trading_day(_floor_date, _nse_holidays):
            break
        _floor_date -= timedelta(days=1)
    _today_ist_midnight = _now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    _today_ist_8am = _today_ist_midnight + timedelta(hours=8)
    # prev_batch_cutoff: used by prev_batch CTE to exclude same-session rows.
    # 08:00 IST boundary is correct here — it prevents today's intraday rows
    # from appearing in the "prior session" reference batch.
    _prev_batch_cutoff = _today_ist_8am if _now_ist >= _today_ist_8am else _today_ist_8am - timedelta(days=1)
    # snapshot_cutoff: used by latest_batch CTE to select the most-recent EOD
    # snapshot.  Weekday-aware so Friday's 15:45 EOD snapshot is included when
    # the query runs on a Friday afternoon (old today-08:00 cutoff would exclude
    # it because 15:45 > 08:00, causing Thursday's data to be served instead).
    #   Mon–Fri : tomorrow midnight — includes any EOD snapshot written today
    #   Saturday: today 02:00 IST  — includes MCX 00:15 settlement, excludes Sat sessions (09:00+)
    #   Sunday  : Saturday 02:00   — same boundary as Saturday path
    _weekday = _now_ist.weekday()  # Mon=0 … Sun=6
    if _weekday == 5:   # Saturday: +2 h to capture MCX 00:15 settlement
        _snapshot_cutoff = _today_ist_midnight + timedelta(hours=2)
    elif _weekday == 6:  # Sunday: same boundary = Saturday 02:00 IST
        _snapshot_cutoff = _today_ist_midnight - timedelta(hours=22)
    else:               # Mon–Fri
        _snapshot_cutoff = _today_ist_midnight + timedelta(days=1)

    try:
        async with async_session() as session:
            # Single combined query — latest_batch anchors the current
            # snapshot, prev_batch finds the most-recent prior row per
            # (account, symbol) using captured_at < max_at (not date < today)
            # so UTC/IST date-column edge cases can't drop yesterday's rows.
            # prev_batch lookback window is 7 days to cover MCX's 23:30 IST
            # close and multi-day holiday gaps.
            # qty=0 rows (positions closed intraday) are included only when
            # db.date is on/after the floor date (:today_ist — the most
            # recent REAL trading day on/before now's session, walked back
            # over weekends/holidays; see the computation above) so they
            # show with 'closed' decoration in the derivatives legs grid
            # through the whole closed window, including weekends and
            # holidays. `>=`, not `=` — a batch dated a holiday itself
            # (e.g. MCX's own evening-session EOD write) must still match
            # even though that holiday date was stepped PAST when computing
            # the floor. On the next REAL trading day (before market
            # opens), yesterday's closed legs are correctly excluded
            # (floor has advanced past their date) leaving only the
            # carried-overnight open positions.
            result = await session.execute(_sql_text(f"""
                WITH latest_batch AS (
                    -- cutoff_ts: the 08:00 IST boundary of the trading
                    -- SESSION that THIS batch's own `captured_at` falls
                    -- into — derived purely from `captured_at`, never from
                    -- the `date` column.
                    --
                    -- Round-2 fix (superseded) anchored cutoff_ts to the
                    -- `date` column (`date + 08:00 IST`). That still broke:
                    -- the *writer* (daily_snapshot.py) stamps `date` from
                    -- the wall-clock calendar day at write time, not the
                    -- trading session captured. A close_settled write that
                    -- fires just after midnight IST (e.g. MCX close 23:30 +
                    -- a 30 min settled-offset = 00:00 next calendar day)
                    -- gets `date` = the NEXT day, so `date`-based cutoff_ts
                    -- (next day's 08:00) sits WELL AFTER this same batch's
                    -- own earlier same-session writes (e.g. an NSE
                    -- close_settled write at 16:00 the PRIOR calendar day)
                    -- — those earlier-same-session rows then satisfy
                    -- `captured_at < cutoff_ts` and get picked as "baseline"
                    -- even though they're the SAME trading session as
                    -- "current", collapsing Day P&L to ~0 (2026-09 Day P&L
                    -- audit round 3, item #1).
                    --
                    -- Fix: compute cutoff_ts as the 08:00 IST boundary of
                    -- the 24h trading-day window [08:00, next 08:00) that
                    -- `captured_at` itself falls into. This is immune to
                    -- whichever calendar day the `date` column happens to
                    -- carry — a post-midnight write's captured_at still
                    -- resolves to ITS trading session's own 08:00 start,
                    -- correctly excluding every row from that same
                    -- session (however late it was written) and landing
                    -- on the strictly prior trading day's close-reset row.
                    SELECT DISTINCT ON (account) account, captured_at AS max_at,
                           {_SESSION_ANCHOR_CUTOFF_TS_SQL} AS cutoff_ts
                    FROM daily_book
                    WHERE kind = 'positions' AND ltp IS NOT NULL AND ltp > 0
                      AND captured_at < :snapshot_cutoff
                    ORDER BY account, captured_at DESC
                ),
                prev_batch AS (
                    -- prev_ltp ONLY (prev_close / prev_ltp sourcing is governed
                    -- by the "close_price / ltp invariant — DO NOT CHANGE" rule
                    -- in CLAUDE.md; kept exactly as-is, 7-day lookback window).
                    -- prev_settlement_pnl (base_pnl) is sourced from the
                    -- batch-anchored pnl_ranked CTE below (_BASELINE_PNL_CTE_SQL —
                    -- same fragment used by _fetch_baseline_pnl_map /
                    -- _fetch_snapshot_close_map), which fixes the same staleness
                    -- risk this loose 7-day window has, plus the
                    -- kind IN ('positions','holdings') CNC-split precedence.
                    SELECT DISTINCT ON (db.account, db.symbol)
                        db.account,
                        db.symbol,
                        db.ltp       AS prev_ltp
                    FROM daily_book db
                    JOIN latest_batch lb ON db.account = lb.account
                    WHERE db.kind = 'positions'
                      AND db.captured_at < lb.max_at
                      AND db.captured_at >= lb.max_at - INTERVAL '7 days'
                      AND db.ltp IS NOT NULL AND db.ltp > 0
                      AND db.captured_at < :prev_batch_cutoff
                    ORDER BY db.account, db.symbol, db.captured_at DESC
                ),
                {_BASELINE_PNL_CTE_SQL}
                SELECT db.account, db.symbol, db.exchange, db.qty, db.avg_cost,
                       db.ltp, db.day_pnl, db.total_pnl, db.payload_json,
                       db.captured_at, db.prev_close AS previous_close,
                       pb.prev_ltp, pf.total_pnl AS prev_settlement_pnl, db.prev_close_backup,
                       pf.kind AS prev_settlement_kind, pf.qty AS prev_settlement_qty
                FROM daily_book db
                JOIN latest_batch lb
                  ON db.account = lb.account AND db.captured_at = lb.max_at
                LEFT JOIN prev_batch pb
                  ON pb.account = db.account AND pb.symbol = db.symbol
                LEFT JOIN pnl_final pf
                  ON pf.account = db.account AND pf.symbol = db.symbol
                WHERE db.kind = 'positions'
                  AND (db.qty != 0 OR db.date >= :today_ist)
                  AND (db.ltp IS NULL OR db.ltp > 0)
                ORDER BY db.account, db.symbol
            """).bindparams(
                today_ist=_floor_date, prev_batch_cutoff=_prev_batch_cutoff,
                snapshot_cutoff=_snapshot_cutoff,
            ))
            raw_rows = result.all()
    except Exception as exc:
        logger.warning(f"positions snapshot query failed: {exc}")
        return None

    if not raw_rows:
        return None

    raw_rows = await _union_and_filter_expiry_frozen_rows(raw_rows, _now_ist)
    if not raw_rows:
        return None

    snap_captured_at_dt = raw_rows[0][9]  # index 9 = captured_at (previous_close=10, prev_ltp=11, prev_settlement_pnl=12)
    snap_captured_at: str = snap_captured_at_dt.isoformat() if snap_captured_at_dt else ""

    # Log when the snapshot predates the most recent real trading-day floor
    # (_floor_date — not necessarily bare "today", since it's walked back
    # over weekends/holidays). This fires every Sat/Sun/holiday morning by
    # design (the floor has advanced to the next real trading day while the
    # served snapshot is still dated the prior one) — not an anomaly, just
    # informational.
    if snap_captured_at_dt and snap_captured_at_dt.date() != _floor_date:
        logger.info(
            f"positions snapshot: no rows for the current trading-day floor "
            f"({_floor_date}), serving prior snapshot from "
            f"{snap_captured_at_dt.date()}"
        )

    # base_pnl (prev_settlement_pnl) is already the batch-anchored value
    # (pnl_final / pnl_ranked CTE in the query above, positions-over-holdings
    # precedence) — no separate Python-side patch needed.
    rows: list[PositionRow] = [build_row_from_snapshot_raw(r) for r in raw_rows]
    rows = _auto_pair_positions(rows)
    rows = _auto_pair_same_side_hedges(rows)
    try:
        async with async_session() as _gtt_session:
            _gtt_set = await _fetch_gtt_set(_gtt_session)
        rows = _annotate_gtt(rows, _gtt_set)
    except Exception as _gtt_exc:
        logger.warning(f"positions snapshot: gtt_set fetch failed: {_gtt_exc}")

    summary = build_summary_from_rows(rows)
    symbol_summary = build_symbol_summary_from_rows(rows)

    return PositionsResponse(
        rows=rows,
        summary=summary,
        refreshed_at=timestamp_display(),
        as_of=snap_captured_at,
        symbol_summary=symbol_summary,
    )

_ROW_COLS = [
    'account', 'tradingsymbol', 'exchange', 'product',
    'quantity', 'average_price', 'last_price',
    'pnl', 'pnl_percentage', 'unrealised', 'realised',
    'day_change', 'day_change_val', 'day_change_percentage',
    # Intraday split — used by Candidates grid to detect closed-then-
    # reopened activity and render the leg as two separate rows.
    'overnight_quantity', 'day_buy_quantity', 'day_sell_quantity',
    'day_buy_value', 'day_sell_value',
    # Staleness flag — True when last_price came from the last-known-good
    # cache rather than a live broker or ticker source.
    'last_price_stale',
    # Account-level staleness — True when the entire row was substituted
    # from broker_apis' LKG frame cache because the account's circuit
    # breaker was OPEN. Preserves DH6847 rows across breaker-open cycles.
    'account_stale',
    # Yesterday's total_pnl from daily_book — None for positions opened today.
    'prev_settlement_pnl',
    # Frozen prior-session settlement price — set by _override_stale_close_from_snapshot
    # for every matched row.
    'prev_close',
    # True when prev_settlement_pnl is None because of a daily_book
    # snapshot-writer gap (broker-confirmed overnight carry-over, no
    # resolved baseline) rather than a genuine new position — see
    # pnl_math.is_baseline_gap / _backfill_prev_settlement_pnl.
    'baseline_stale',
    # Entry lot count for a closed (quantity == 0) F&O row — see
    # PositionRow.lots / _restore_closed_position_lots.
    'lots',
]

_TTL = 30

# Fields that must remain None when absent rather than being coerced to 0
# by the general None-guard in the row-building comprehension.
_NULLABLE_COLS: frozenset[str] = frozenset({'prev_settlement_pnl', 'lots'})

# Pass-through de-dup anchor (perf fix 2026-10-02 — collapse stacked
# position caches). The raw per-account frame LIST OBJECT that this
# route's cached PositionsResponse (get_or_fetch("positions", ..., ttl=
# _TTL) below) was last built from. broker_apis.fetch_positions() is
# the single TTL owner for raw broker data on this path (it's the
# shared SSOT also read by NAV/background/algo.expiry/sim, and the one
# `force_refresh=True` / `_raw_cache_invalidate("positions")` actually
# target) — this route cache must never impose its OWN additional
# staleness window on top of that, or the two 30s TTLs compound to up
# to ~60s worst case instead of one bounded ~30s window. Tracked by
# object IDENTITY, not a timestamp: `_raw_cache_invalidate("positions")`
# clears broker_apis's cached object without ever touching its
# `_positions_ssot_refresh_at` timestamp, so only an identity
# comparison can detect that invalidation from this side. See
# `_resolve_positions_source._broker_fn` for the read/write sites.
_route_cache_built_from: "list | None" = None


def _replace_row_price(r, live_ltp: float, exchange_open: bool, snap_ltp: "float | None"):
    """Apply resolve_current_price to *r* and return a replaced struct.

    When *exchange_open* is True, *snap_ltp* is ignored.
    When *exchange_open* is False, *snap_ltp* may supply the settled close
    price; None means no snapshot is available (pre-settle state).
    Also overlays last_price on the settled path so legacy consumers that
    read last_price see the frozen close price.
    """
    import msgspec as _msc
    has_snapshot = exchange_open is False and snap_ltp is not None and snap_ltp > 0
    price, source, animating = resolve_current_price(
        exchange_open=exchange_open,
        live_ltp=live_ltp,
        **({} if exchange_open else dict(
            snapshot_close=(float(snap_ltp) if has_snapshot else None),
            snapshot_last_ltp=live_ltp,
            settled=has_snapshot,
        )),
    )
    replace_kwargs: dict = {
        "price_source": source,
        "current_price": price if price is not None else live_ltp,
        "is_animating": animating,
    }
    if has_snapshot and price is not None:
        replace_kwargs["last_price"] = float(price)
    return _msc.structs.replace(r, **replace_kwargs)


async def _fetch_ref_close_map(
    closed_pairs: list[tuple[str, str]],
    kind: str,
) -> dict[tuple[str, str], float]:
    """Query daily_book for the prior-session settlement LTP for the given
    (account, symbol) pairs.  Only called for rows whose exchange is
    currently closed, to avoid DB hits for live MCX rows.

    Uses the same cutoff logic as `_override_stale_close_from_snapshot`
    (captured_at < today_08:00 IST) so the reference price is the true
    prior-session settlement LTP, not any mid-session or same-session value.

    Returns {} on error so callers fall through to the existing broker value.
    """
    if not closed_pairs:
        return {}

    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    from backend.api.helpers.exchange_clock import settlement_cutoff_for

    cutoff = await settlement_cutoff_for("NON-MCX")

    out: dict[tuple[str, str], float] = {}
    # Split pairs into two parallel arrays for asyncpg-compatible UNNEST binding.
    # (account, symbol) IN :pairs fails asyncpg with tuple-of-tuples — UNNEST avoids it.
    accts = [p[0] for p in closed_pairs]
    syms  = [p[1] for p in closed_pairs]
    params: dict = {"kind": kind, "cutoff": cutoff, "accts": accts, "syms": syms}
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol)
                       account, symbol, ltp AS ref_close
                FROM daily_book
                WHERE kind = :kind
                  AND ltp IS NOT NULL AND ltp > 0
                  AND captured_at < :cutoff
                  AND (account, symbol) IN (
                      SELECT a, s FROM UNNEST(CAST(:accts AS text[]), CAST(:syms AS text[])) AS t(a, s)
                  )
                ORDER BY account, symbol, captured_at DESC
            """), params)
            for account, symbol, ref_close in result.all():
                v = float(ref_close) if ref_close is not None else 0.0
                if v > 0:
                    out[(str(account), str(symbol))] = v
    except Exception as exc:
        logger.warning(f"_fetch_ref_close_map({kind}) failed: {exc}")
    return out


def _row_is_settled_flat(row) -> bool:
    """Case 3: flat intraday row (qty==0) — settled regardless of exchange state."""
    try:
        return int(getattr(row, "quantity", 0) or 0) == 0
    except (TypeError, ValueError):
        return False


def _exchange_closed_cached(exchange: str, cache: dict[str, bool]) -> bool:
    """Per-call exchange-closed probe with memoisation to avoid N×holiday lookups."""
    e = (exchange or "").upper()
    if e not in cache:
        cache[e] = is_exchange_closed_now(e)
    return cache[e]


async def _process_overlay_row(r, kind: str, snap_map: dict, ref_close_map: dict,
                               exchange_closed: dict) -> object:
    """Resolve price/source/animation for one row under the closed-exchange overlay.

    Handles the three cases: flat (settled), open exchange (live), closed exchange
    (snapshot path + optional day-change overlay for positions).
    """
    import msgspec as _msc
    broker_ltp = float(getattr(r, "last_price", 0.0) or 0.0)
    if _row_is_settled_flat(r):
        return _msc.structs.replace(
            r, price_source="snapshot_settled",
            current_price=broker_ltp, is_animating=False,
        )
    if not _exchange_closed_cached(getattr(r, "exchange", ""), exchange_closed):
        return _replace_row_price(r, broker_ltp, exchange_open=True, snap_ltp=None)

    key = (getattr(r, "account", ""), getattr(r, "tradingsymbol", ""))
    snap_val     = snap_map.get(key)
    snap_ltp     = snap_val[0] if isinstance(snap_val, tuple) else snap_val
    snap_day_pnl = snap_val[1] if isinstance(snap_val, tuple) else None
    replaced = _replace_row_price(r, broker_ltp, exchange_open=False, snap_ltp=snap_ltp)
    if kind == "positions":
        ref_close = ref_close_map.get(key, 0.0)
        if snap_ltp is not None:
            snap_ltp_f = float(snap_ltp)
            qty = int(getattr(r, "quantity", 0) or 0)
            if snap_day_pnl is not None and snap_day_pnl != 0.0:
                dcv = snap_day_pnl
            elif ref_close > 0:
                dcv = (snap_ltp_f - ref_close) * qty
            else:
                dcv = None
            if dcv is not None:
                prev_val = abs(ref_close * qty) if (ref_close > 0 and qty) else 0.0
                dcp = (dcv / prev_val * 100.0) if prev_val else 0.0
                replaced = _msc.structs.replace(
                    replaced, day_change_val=dcv, day_change_percentage=dcp,
                    prev_close=ref_close,
                )
    return replaced


async def _overlay_snapshot_for_closed_exchanges(rows: list, *, kind: str) -> list:
    """Per-exchange close-snapshot overlay under the unified animation model
    (Jul 2026 refactor).

    Delegates the per-row (current_price, price_source, is_animating)
    decision to `price_resolver.resolve_current_price` so movers /
    watchlist / positions all share ONE branch matrix. The overlay layer
    itself only owns:
      1. per-exchange closed-check caching (avoid N×holidays lookups)
      2. one-shot snapshot-map lookup (via latest_snapshot_ltp_map)
      3. mapping resolver outputs back into the msgspec Struct row
      4. holdings-only recompute of cur_val when the snapshot LTP wins
         (positions' pnl is broker-owned and stays as-is)
      5. (positions only) day_change_val / day_change_percentage / close_price
         overlay for closed-exchange rows using the prior-session settlement
         LTP from daily_book so the values are consistent with the snapshot path

    The `settled` flag we pass to the resolver is a presence heuristic:
    when the snapshot map has an LTP for this key we treat it as settled
    (the daily_book close_settled writer null-guards `ltp`, so a value in
    the map came from a close_settled cut). When the map has no key we
    pass settled=False and the resolver returns "snapshot_unsettled".

    Args:
        rows: list of PositionRow / HoldingRow structs.
        kind: 'positions' or 'holdings' — routes the snapshot query.
    Returns:
        new list (rows are msgspec Structs — replaced not mutated).
    """
    if not rows:
        return rows

    import msgspec as _msc

    exchange_closed: dict[str, bool] = {}
    snap_map = await latest_snapshot_ltp_map(kind)

    closed_pairs: list[tuple[str, str]] = [
        (str(getattr(r, "account", "")), str(getattr(r, "tradingsymbol", "")))
        for r in rows
        if _exchange_closed_cached(getattr(r, "exchange", ""), exchange_closed)
        and not _row_is_settled_flat(r)
    ]
    ref_close_map: dict[tuple[str, str], float] = {}
    if kind == "positions" and closed_pairs:
        ref_close_map = await _fetch_ref_close_map(closed_pairs, kind)

    out = []
    for r in rows:
        out.append(await _process_overlay_row(
            r, kind, snap_map, ref_close_map, exchange_closed,
        ))
    return out


def _extract_per_account_signal(per_acct: list) -> list[dict]:
    """Normalize `per_acct` into a list of {account, stale, fetch_failed,
    stale_since} dicts, regardless of whether `pd.concat` has already run
    on it.

    2026-09-27 audit fix: `per_acct` here is `broker_apis.fetch_positions()`'s
    return value, which runs `_apply_backfill_to_list` internally —
    whenever 2+ accounts are configured and at least one holds real
    positions, that helper concatenates every per-account frame into ONE
    combined frame BEFORE this module ever sees it. `pd.concat` clears
    `.attrs` on the result whenever the inputs' attrs differ (the normal
    case — only a stale/failed account's frame carries these keys), so
    every function below that reads `df.attrs` per-frame always saw {}
    the moment a second account was configured — confirmed by direct
    reproduction: a stale-substituted account, a zero-row fetch_failed
    account, and a healthy account together yielded `_accounts_flagged_
    stale() == set()`, `_build_stale_since_map() == {}`,
    `_positions_partial_outage_accounts() == []`, and
    `_is_positions_outage() == False` — a real per-account outage
    silently went undetected.

    Fix: `_apply_backfill_to_list` now captures each input frame's own
    attrs into a `_per_account_signal` list BEFORE concatenating, stashed
    on the combined frame's own attrs. This function reads that when
    present (the common case, `len(per_acct) == 1` with the attr set);
    otherwise falls back to reading each frame's own attrs directly,
    unchanged from before — covers `_apply_backfill_to_list`'s early-return
    paths (empty / all-empty input), where `per_acct` is still the raw,
    un-concatenated multi-frame list with intact per-frame attrs.
    """
    if len(per_acct) == 1:
        sig = getattr(per_acct[0], "attrs", {}).get("_per_account_signal")
        if sig is not None:
            return sig
    out: list[dict] = []
    for df in per_acct:
        attrs = getattr(df, "attrs", {}) or {}
        acct = attrs.get("account")
        if not acct and not df.empty and "account" in df.columns:
            acct = df["account"].iloc[0]
        out.append({
            "account": str(acct) if acct else None,
            "stale": bool(attrs.get("stale", False)),
            "fetch_failed": bool(attrs.get("fetch_failed", False)),
            "stale_since": attrs.get("stale_since"),
            "empty": bool(df.empty),
        })
    return out


def _is_positions_outage(per_acct: list) -> bool:
    """Return True when `per_acct` (the raw per-account DataFrame list from
    `broker_apis.fetch_positions()`) represents a masked broker outage
    rather than a genuine empty book.

    Two shapes count as an outage:
      1. `per_acct` is non-empty and EVERY frame carries
         `attrs['fetch_failed'] = True` (the pre-existing "all failed"
         check).
      2. `per_acct` is the empty list `[]` while accounts are actually
         configured (`backend.brokers.registry._loaded_accounts()` is
         non-empty). This is the shape `for_all_accounts` / the
         conn_service RPC boundary produce when nothing could be resolved
         for ANY configured account — it vacuously satisfies neither
         branch of the "all failed" check (`per_acct and ...` short-
         circuits False on `[]`), so pre-fix it fell through to a fake-
         live empty `PositionsResponse` (A2, 2026-09).

    A genuinely account-less box (fresh install, zero broker accounts
    configured anywhere) ALSO yields `per_acct == []`, but
    `_loaded_accounts()` is empty too in that case — correctly NOT an
    outage, so callers fall through to the legitimate empty-book path.
    """
    if per_acct:
        signal = _extract_per_account_signal(per_acct)
        return bool(signal) and all(s['fetch_failed'] for s in signal)
    from backend.brokers.registry import _loaded_accounts
    return bool(_loaded_accounts())


def _positions_partial_outage_accounts(per_acct: list) -> list[str]:
    """Account codes whose per-account frame is `fetch_failed=True` (zero
    rows, no last-known-good substitute available) while NOT every
    account failed this way — the "partial outage" shape.

    `pd.concat(per_acct, ...)` silently drops a `fetch_failed` frame's
    (non-)contribution from the resulting `raw`/`summary` totals — the
    account just vanishes from any per-account or TOTAL sum, as if it
    never existed, rather than being flagged as missing. Distinct from:
      - `_is_positions_outage` — ALL accounts failed this way; that case
        already raises before this helper would even be reached.
      - `_accounts_flagged_stale` — also covers the `stale`-but-has-rows
        LKG-substitute shape, which DOES still contribute real
        (if slightly outdated) data and is not this specific
        "silently vanishes from the sum" problem.

    Must be called BEFORE `pd.concat` — attrs are dropped after concat,
    same constraint as `_accounts_flagged_stale`.

    Returns a list (not set) so it's directly usable as a DataFrame
    `.attrs['partial_outage']` value (JSON/attrs-friendly, order-stable).
    A failed frame whose account code can't be resolved is still counted
    (as `'?'`) — never silently dropped, since a zero-row `fetch_failed`
    frame can never fall back to `df['account'].iloc[0]`.
    """
    if not per_acct:
        return []
    signal = _extract_per_account_signal(per_acct)
    failed = [s for s in signal if s['fetch_failed']]
    if not failed or len(failed) == len(signal):
        # Nothing failed, or full outage (already handled by
        # _is_positions_outage) — neither is the "partial" shape.
        return []
    return [s['account'] if s['account'] else "?" for s in failed]


def _accounts_flagged_stale(per_acct: list) -> set[str]:
    """Return account codes for per-account frames marked `stale` or
    `fetch_failed` — covers `_stale_substitute_frame`'s breaker-open path
    AND R1's any-failure substitution path, INCLUDING the no-LKG-available
    case where the frame carries zero rows (a rows-based `stale_accounts`
    build alone would silently miss those). Must be called BEFORE
    pd.concat — attrs are dropped after concat, same constraint as
    `_build_stale_since_map`.

    Reads `attrs['account']` first (set by `_stale_substitute_frame` on
    every return path); falls back to the frame's own `account` column
    for callers that populate rows without the attr.
    """
    out: set[str] = set()
    for s in _extract_per_account_signal(per_acct or []):
        if s['account'] and (s['stale'] or s['fetch_failed']):
            out.add(s['account'])
    return out


def _build_stale_since_map(per_acct: list) -> dict[str, str]:
    """Extract account → "HH:MM IST" map from stale-substituted DataFrames.

    Must be called BEFORE pd.concat (which drops DataFrame.attrs).
    Returns {} when no frames are stale or per_acct is empty.
    """
    from zoneinfo import ZoneInfo
    from datetime import datetime
    result: dict[str, str] = {}
    for s in _extract_per_account_signal(per_acct or []):
        if not s['stale_since'] or s['empty'] or not s['account']:
            continue
        try:
            result[s['account']] = datetime.fromtimestamp(
                float(s['stale_since']), tz=ZoneInfo("Asia/Kolkata")
            ).strftime("%H:%M IST")
        except Exception:
            pass
    return result


def _with_baseline_diff_day_change(df: "pl.DataFrame") -> "pl.DataFrame":
    """Return `df` with `day_change_val` overridden to the baseline-diff Day
    P&L SSOT when `realised` + `unrealised` + `prev_settlement_pnl` are
    present. No-op (returns `df` unchanged) when those columns are absent —
    preserves the legacy per-row `day_change_val` for callers/tests that
    don't carry the full baseline columns (e.g. paper-trading synthetic
    rows).

    Uses `pnl_math.baseline_diff_day_pnl_expr_with_fallback` when a `pnl`
    column is also present, so rows where `realised`/`unrealised` are both
    exactly 0 (not populated) fall back to `pnl` as the realised leg —
    the SAME trigger `_row_baseline_diff_day_pnl` (positions_helpers.py)
    uses row-by-row, so the live-fetch summary and the mode='both' merge
    path (which rebuilds via `build_summary_from_rows`) can never disagree
    on the same underlying data. Falls back to the plain (no-pnl-fallback)
    expression when `pnl` is absent.

    When a `baseline_stale` column is present (2026-11 Day P&L audit;
    corrected in the 6D follow-up audit), overrides the computed value
    on any row flagged True to its own lifetime `pnl` (never a hard
    0.0 — see `pnl_math.baseline_gap_day_pnl_substitute`'s docstring
    for why a flagged row must never silently read as "no loss" in the
    critical-tier `loss-positions-total` agent's own feed) — mirrors
    `_row_baseline_diff_day_pnl`'s own short-circuit, so this polars path
    (the live-fetch account/symbol summary) can never disagree with the
    row-level path about a daily_book snapshot-writer gap row's
    contribution to the rollup.
    """
    if not {'realised', 'unrealised'}.issubset(df.columns):
        return df
    from backend.api.algo.pnl_math import (
        baseline_diff_day_pnl_expr, baseline_diff_day_pnl_expr_with_fallback,
    )
    _base_col = 'prev_settlement_pnl' if 'prev_settlement_pnl' in df.columns else None
    if _base_col is None:
        df = df.with_columns(pl.lit(0.0).alias('prev_settlement_pnl'))
        _base_col = 'prev_settlement_pnl'
    if 'pnl' in df.columns:
        _expr = baseline_diff_day_pnl_expr_with_fallback(
            'realised', 'unrealised', 'pnl', _base_col
        )
    else:
        _expr = baseline_diff_day_pnl_expr('realised', 'unrealised', _base_col)
    if 'baseline_stale' in df.columns:
        # A flagged row substitutes its own lifetime `pnl` (never a hard
        # 0.0) — see pnl_math.baseline_gap_day_pnl_substitute. Falls
        # back to 0.0 only when `pnl` itself isn't present on this frame
        # (no real-pnl signal available either way in that case).
        _gap_fallback = (
            pl.col('pnl').cast(pl.Float64, strict=False).fill_null(0.0)
            if 'pnl' in df.columns else pl.lit(0.0)
        )
        _expr = (
            pl.when(pl.col('baseline_stale').fill_null(False))
            .then(_gap_fallback)
            .otherwise(_expr)
        )
    return df.with_columns(_expr.alias('day_change_val'))


def _build_polars_summary(df: "pl.DataFrame") -> "pl.DataFrame":
    """Build a per-account + TOTAL summary DataFrame from the live-positions polars frame.

    `day_change_val` is the baseline-diff Day P&L SSOT, summed per account
    (see `_with_baseline_diff_day_change`) — NOT the legacy per-row
    apply_day_change_backstop value.

    The day_change_percentage denominator is Σ|close × qty| per account —
    the same formula the snapshot path uses via `build_summary_from_rows`.
    Returns a polars DataFrame with columns:
      account, pnl, day_change_val, day_change_percentage, day_prev_val
    """
    df = _with_baseline_diff_day_change(df)
    df = df.with_columns(
        (pl.col('prev_close') * pl.col('quantity')).abs().alias('_prev_val')
    )
    sum_cols = [c for c in ('pnl', 'day_change_val', '_prev_val') if c in df.columns]
    if sum_cols:
        grouped = df.group_by('account').agg([pl.col(c).sum() for c in sum_cols])
    else:
        grouped = pl.DataFrame({'account': []})
    for col in ('pnl', 'day_change_val', '_prev_val'):
        if col not in grouped.columns:
            grouped = grouped.with_columns(pl.lit(0.0).alias(col))
    totals = pl.DataFrame([{
        'account': 'TOTAL',
        'pnl': grouped['pnl'].sum(),
        'day_change_val': grouped['day_change_val'].sum(),
        '_prev_val': grouped['_prev_val'].sum(),
    }])
    summary_df = pl.concat([grouped, totals], how='diagonal').fill_nan(0).fill_null(0)
    return summary_df.with_columns(
        (pl.col('day_change_val') / pl.col('_prev_val').replace(0, None) * 100)
        .fill_nan(0).fill_null(0)
        .alias('day_change_percentage')
    ).rename({'_prev_val': 'day_prev_val'})


def _polars_df_to_structs(struct_cls, df: "pl.DataFrame") -> list:
    """Convert a polars summary DataFrame's rows into a list of msgspec
    Structs, coercing null → 0 (Polars fill_null upstream already handles
    most cases; this is a final defensive pass). Shared by the account-level
    (`PositionsSummaryRow`) and symbol-level (`PositionsSymbolSummaryRow`)
    rollup conversions in `_fetch()` — extracted to keep `_fetch()`'s own
    cyclomatic complexity under the project's D-grade gate.
    """
    return [
        struct_cls(**{k: (v if v is not None else 0) for k, v in r.items()})
        for r in df.to_dicts()
    ]


def _build_polars_symbol_summary(df: "pl.DataFrame") -> "pl.DataFrame":
    """Build a per-symbol (across accounts) + TOTAL summary DataFrame from the
    live-positions polars frame. Parallel rollup to `_build_polars_summary`,
    grouped by `tradingsymbol` instead of `account`. Returns a polars
    DataFrame with columns: tradingsymbol, pnl, day_change_val,
    day_change_percentage, day_prev_val.
    """
    df = _with_baseline_diff_day_change(df)
    df = df.with_columns(
        (pl.col('prev_close') * pl.col('quantity')).abs().alias('_prev_val')
    )
    sum_cols = [c for c in ('pnl', 'day_change_val', '_prev_val') if c in df.columns]
    if sum_cols and 'tradingsymbol' in df.columns:
        grouped = df.group_by('tradingsymbol').agg([pl.col(c).sum() for c in sum_cols])
    else:
        grouped = pl.DataFrame({'tradingsymbol': []})
    for col in ('pnl', 'day_change_val', '_prev_val'):
        if col not in grouped.columns:
            grouped = grouped.with_columns(pl.lit(0.0).alias(col))
    totals = pl.DataFrame([{
        'tradingsymbol': 'TOTAL',
        'pnl': grouped['pnl'].sum(),
        'day_change_val': grouped['day_change_val'].sum(),
        '_prev_val': grouped['_prev_val'].sum(),
    }])
    summary_df = pl.concat([grouped, totals], how='diagonal').fill_nan(0).fill_null(0)
    return summary_df.with_columns(
        (pl.col('day_change_val') / pl.col('_prev_val').replace(0, None) * 100)
        .fill_nan(0).fill_null(0)
        .alias('day_change_percentage')
    ).rename({'_prev_val': 'day_prev_val'})


def _restore_closed_position_avg_cost(raw: "pd.DataFrame") -> None:
    """Restore `average_price` for a flat (quantity == 0) live position row.

    2026-11-05 live fix (operator: "lots, price, avg for positions
    closed are shown as zero. keep the correct values."). Kite zeroes
    `average_price` once a position's net quantity goes to zero —
    documented broker behaviour, not a signal that no entry price
    exists. The row's own whole-life `buy_price`/`sell_price` fields
    (NOT the today-only `day_buy_price`/`day_sell_price` pair) still
    carry the real entry price for whichever side opened the position.
    Same derivation `daily_snapshot.py:_positions_build_row` uses for
    the daily_book write path (`pnl_math.closed_position_entry_price`)
    — this is the live-fetch-path counterpart, since a closed position
    is most commonly viewed live (during market hours, right after the
    close) rather than only in the overnight snapshot.

    No-op when `raw` is empty or lacks the columns this needs — a
    missing `buy_price`/`sell_price` pair just means the fallback
    (Kite's own zeroed `average_price`, left untouched) applies, same
    as before this fix.
    """
    if raw.empty or 'average_price' not in raw.columns or 'quantity' not in raw.columns:
        return
    _qty = pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _flat_mask = (_qty == 0)
    if not _flat_mask.any():
        return
    from backend.api.algo.pnl_math import closed_position_entry_price

    def _entry_price(row):
        avg_px = pd.to_numeric(row.get('average_price'), errors='coerce')
        avg_px = float(avg_px) if pd.notna(avg_px) else 0.0
        oq_raw = pd.to_numeric(row.get('overnight_quantity'), errors='coerce')
        oq_raw = float(oq_raw) if pd.notna(oq_raw) else 0.0
        return closed_position_entry_price(row.to_dict(), avg_px, oq_raw)

    raw.loc[_flat_mask, 'average_price'] = raw.loc[_flat_mask].apply(_entry_price, axis=1)


def _restore_closed_position_lots(raw: "pd.DataFrame") -> None:
    """Set `lots` (entry lot count) for a flat (quantity == 0) live
    position row — the live-fetch-path sibling of `_restore_closed_
    position_avg_cost` above, same 2026-11-05 live fix. Kite zeroes the
    lot count along with `average_price` once net quantity hits zero.

    `PositionRow.lots` is deliberately left `None` (never 0) for every
    OTHER row — `lotsForRow.js`'s frontend fast path treats `lots != null`
    as "trust this value," so a real 0 on a genuinely-open position would
    wrongly short-circuit its own qty/lot_size derivation. Only a flat
    row, where no other derivation is possible (qty is 0), gets a real
    value here.

    Mirrors `daily_snapshot.py:_positions_build_row`'s identical
    `multiplier > 1` branch exactly — MCX/NCO's `entry_qty_raw` is
    already lot-equivalent after `broker_apis._annotate_lot_size`'s own
    contract scaling, so it is NOT divided by `lot_size` a second time.
    """
    if raw.empty or 'quantity' not in raw.columns or 'lot_size' not in raw.columns:
        return
    _qty = pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _flat_mask = (_qty == 0)
    if not _flat_mask.any():
        return
    from backend.api.algo.pnl_math import closed_position_entry_lots

    def _entry_lots(row):
        oq_raw = pd.to_numeric(row.get('overnight_quantity'), errors='coerce')
        oq_raw = float(oq_raw) if pd.notna(oq_raw) else 0.0
        entry_qty_raw = closed_position_entry_lots(row.to_dict(), oq_raw)
        if entry_qty_raw is None:
            return None
        multiplier = pd.to_numeric(row.get('multiplier'), errors='coerce')
        multiplier = float(multiplier) if pd.notna(multiplier) else 1.0
        lot_size_val = pd.to_numeric(row.get('lot_size'), errors='coerce')
        lot_size_val = int(lot_size_val) if pd.notna(lot_size_val) else 1
        return (
            int(entry_qty_raw) if multiplier > 1
            else int(entry_qty_raw) // max(lot_size_val, 1)
        )

    if 'lots' not in raw.columns:
        raw['lots'] = None
    raw.loc[_flat_mask, 'lots'] = raw.loc[_flat_mask].apply(_entry_lots, axis=1)


def _apply_flat_row_hygiene(raw: "pd.DataFrame") -> None:
    """Zero day_change and day_change_percentage for pure intraday round-trips.

    Rows with quantity==0 AND overnight_quantity==0 are pure intraday
    round-trips where LTP is meaningless and day_change_val should be zero.
    Closed overnight positions (qty==0, oq>0) must retain their backstop
    day_change_val set by apply_day_change_backstop — this function must NOT
    overwrite them.

    No-ops when raw is empty or the relevant columns are absent.
    """
    import pandas as _pd
    if raw.empty or 'quantity' not in raw.columns:
        return
    _qty = _pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _oq  = _pd.to_numeric(
        raw['overnight_quantity'] if 'overnight_quantity' in raw.columns
        else _pd.Series(0.0, index=raw.index),
        errors='coerce',
    ).fillna(0)
    _flat_mask = (_qty == 0) & (_oq == 0)
    if not _flat_mask.any():
        return
    if 'day_change' in raw.columns:
        raw.loc[_flat_mask, 'day_change'] = 0.0
    # day_change_val: only zero when pnl is also zero (break-even round-trip).
    # When abs(pnl) > 0.005 the backstop (apply_day_change_backstop Case 3)
    # has already restored dcv = pnl for this closed intraday row — preserve it
    # so the NavStrip P slot shows the realised gain/loss, not phantom zero.
    # Half-paisa threshold (0.005) matches _override_stale_close_from_snapshot.
    if 'day_change_val' in raw.columns:
        _pnl_raw = (
            raw['pnl'] if 'pnl' in raw.columns
            else _pd.Series(0.0, index=raw.index)
        )
        _pnl = _pd.to_numeric(_pnl_raw, errors='coerce').fillna(0)
        raw.loc[_flat_mask & (_pnl.abs() < 0.005), 'day_change_val'] = 0.0
    # day_change_percentage: denominator collapses to 0 when qty=0;
    # undefined percentage — zero it rather than show a spurious value.
    if 'day_change_percentage' in raw.columns:
        raw.loc[_flat_mask, 'day_change_percentage'] = 0.0


async def _patch_raw_positions(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Apply the close-price override, day P&L backstop, and pending-open
    pin to the raw positions DataFrame, in that order.

    Ordering invariant (tested):
      1. _override_stale_close_from_snapshot — patches close_price so
         day_change_val is computed against yesterday's real close rather
         than Kite's stale overnight price.
      2. apply_day_change_backstop — rescues Case 1 (new position,
         overnight_quantity=0) and Case 3 (flat intraday, quantity=0)
         where Kite omits day_change_val.
      3. _pin_pending_open_rows — Item 1 (2026-10-22): pins last_price to
         prev_close for any row whose exchange segment hasn't genuinely
         opened yet, overriding whatever the backstop derived above. Must
         run LAST so it has final authority.

    Extracted from _fetch() as part of the CC-reduction refactor so the
    sequence can be tested independently without running a full broker call.
    """
    # Override stale close_price with yesterday's daily_book snapshot.
    # See CLAUDE.md §"Kite close_price stale overnight" and the
    # 2026-06-19 +1.33L phantom gain incident.
    await _override_stale_close_from_snapshot(raw)

    # Case 1 + Case 2 + Case 3 Day P&L backstop — restores day_change_val
    # for new intraday positions (oq=0, ltp=0 pre-first-tick), overnight
    # positions where LTP gate zeroed dcv (Case 2), and fully-closed
    # intraday round-trips (qty=0, oq=0; Case 3 — overnight closures use
    # Case 2 so only today's session gain is returned, not total-from-entry).
    # SSOT: backend.api.algo.pnl_math.apply_day_change_backstop. The
    # background performance task calls the same helper so NavStrip P
    # "today" slot agrees with the /api/positions route.
    raw = apply_day_change_backstop(raw)

    # Item 1 pending-open pin — see _pin_pending_open_rows's own docstring.
    # Runs on the raw frame (not just the final PositionRow structs) so the
    # account/symbol summary rollups built from this same `raw` a few lines
    # later in _fetch() also reflect the pin — that NavStrip P-badge rollup
    # was exactly what the live incident surfaced.
    #
    # Prewarm special-sessions BEFORE the sync _resolve_pending_open_
    # exchanges() → is_segment_pending_open() → _segment_is_open() call
    # chain — this coroutine already runs on the main loop (no
    # asyncio.to_thread between _fetch() and here), so a cold cache would
    # silently fail open to `[]` and miss a real Muhurat/MCX-evening
    # special session on the first check of the day.
    if not raw.empty and 'exchange' in raw.columns:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(e).upper() for e in raw['exchange'].dropna().unique()}
        )
    pending_exchanges = _resolve_pending_open_exchanges(raw)
    _pin_pending_open_rows(raw, pending_exchanges)
    return raw


async def _fetch(force_refresh: bool = False) -> PositionsResponse:
    # Three sync broker_apis calls below — each holds the event loop
    # (~50ms each typical, up to 500-1000ms on cold UDS hits). Wrap
    # in asyncio.to_thread so concurrent SSE heartbeats + other
    # routes keep responding while the cache misses are in flight.
    # cache.py awaits this coroutine directly (not via to_thread)
    # since it's already async — we do the off-loop hop here.
    #
    # force_refresh threads _broker_fn's `fresh` flag (an operator-
    # explicit ?fresh=1) all the way into broker_apis.fetch_positions(),
    # which under RAMBOQ_USE_CONN_SERVICE=1 forwards it to conn_service's
    # OWN independent _POSITIONS_SSOT_TTL cache — see broker_apis.py's
    # fetch_positions() docstring. Default False so every other caller
    # of get_or_fetch("positions", ...) keeps today's cadence-only
    # behaviour unchanged.
    import asyncio as _asyncio
    per_acct = await _asyncio.to_thread(broker_apis.fetch_positions, force_refresh=force_refresh)
    # Outage detection: raise when every per-account call failed OR when
    # per_acct itself is an empty list while accounts are configured. An
    # empty result with neither shape is a legitimate "no positions"
    # state — e.g. operator placed a LIMIT order that hasn't filled yet,
    # simply has no open positions today, or the box has zero broker
    # accounts configured. Surfacing either as a 503 produced a false
    # "Positions feed unavailable" banner on /admin/derivatives — see
    # `_is_positions_outage` for the exact shapes covered (A2, 2026-09).
    if _is_positions_outage(per_acct):
        raise Exception("Broker (Kite) returned no positions data — upstream Bad Gateway / outage")

    # Build stale-since map + failed/stale account set BEFORE concat
    # (attrs dropped after concat).
    _acct_stale_since = _build_stale_since_map(per_acct)
    _stale_flagged_accounts = _accounts_flagged_stale(per_acct)

    raw = pd.concat(per_acct, ignore_index=True) if per_acct else pd.DataFrame()
    # Legitimate empty book — no positions on any account. Return a
    # well-formed empty response so /admin/derivatives renders zero
    # candidates instead of the false "Positions feed unavailable"
    # banner (which only fires on actual outage 5xx now). Still carries
    # stale_accounts when a partial failure contributed zero rows (R1) —
    # e.g. one account failed with no LKG to substitute while a sibling
    # succeeded with a genuinely empty book.
    if raw.empty:
        return PositionsResponse(
            rows=[], summary=[], refreshed_at=timestamp_display(),
            stale_accounts=sorted(_stale_flagged_accounts),
        )

    # Filter out contracts past their own expiry freeze window (2026-09-29
    # GOLDM incident, account ZJ6294) — the live broker fetch has no
    # expiry awareness of its own; Kite kept reporting expired MCX GOLDM
    # options as live positions with real (wrong) P&L attached well past
    # their freeze boundary. Same "now" derivation as _positions_snapshot
    # (single consistent wall-clock source across both the snapshot and
    # live paths). Must run BEFORE backfill/patch/hygiene/summary below so
    # a dropped row never contributes to account/symbol P&L rollups.
    from backend.shared.helpers.date_time_utils import timestamp_indian as _ts_indian_live
    raw = await _filter_expired_live_rows(raw, _ts_indian_live())
    if raw.empty:
        return PositionsResponse(
            rows=[], summary=[], refreshed_at=timestamp_display(),
            stale_accounts=sorted(_stale_flagged_accounts),
        )

    # Backfill missing market data (close_price + last_price) for
    # adapters that don't populate them (Dhan v2 positions endpoint
    # omits close_price, sometimes last_price too). One batched
    # PriceBroker.quote() across every missing-field row from every
    # account — not N per N accounts. Source brokers keep their
    # account-specific facts (avg_price, qty, realised); market data
    # routes through Kite. Day_change_val + pnl on patched rows are
    # recomputed inside the helper.
    await _asyncio.to_thread(broker_apis.backfill_market_data, raw)

    # Refresh stale last_price from the live KiteTicker tick_map.
    # Kite's /positions REST endpoint sometimes lags behind the WS
    # feed by minutes — observed on 2026-06-22 around 09:30 IST where
    # CRUDEOIL options showed last_price === close_price (stuck on
    # yesterday's EOD) even though MCX had been open 30 min.
    #
    # NOTE (2026-09-24, positions/holdings poll-only redesign): this
    # call is NOT the "between-poll tick patch" the redesign removed
    # from the frontend (`livePositionDayPnl` in nav.js) — it runs
    # INSIDE this poll (_fetch()) itself, once per poll, correcting
    # stale/wrong data that THIS poll's broker REST call returned,
    # using the ticker only as the correction source for that single
    # poll. Removing it reintroduces the 2026-06-22 incident and drops
    # the last-known-good fallback (positions_policy's consider_cache)
    # for Dhan/Groww rows still at last_price=0 after
    # backfill_market_data. Do not remove without an explicit, separate
    # operator decision — see holdings.py's equivalent call for the
    # symmetric holdings-side correction.
    _override_stale_ltp_from_ticker(raw)

    raw = await _patch_raw_positions(raw)

    # Flat-row hygiene (route-only): rows with quantity == 0 should not
    # report a per-share day_change delta (LTP is meaningless for a closed
    # position). Separate from the day_change_val backstop above.
    _apply_flat_row_hygiene(raw)

    # 2026-11-05 live fix — restore average_price for a closed (qty=0)
    # row before the fillna(0) below would otherwise make Kite's own
    # broker-zeroed value permanent-looking. Must run before the numeric
    # fillna so a row this can't derive an entry price for still falls
    # through to the same 0 it would have shown anyway.
    _restore_closed_position_avg_cost(raw)
    _restore_closed_position_lots(raw)

    numeric = raw.select_dtypes(include='number').columns
    numeric = numeric.drop('lots', errors='ignore')
    raw[numeric] = raw[numeric].fillna(0)
    df = pl.from_pandas(raw)

    row_cols = [c for c in _ROW_COLS if c in df.columns]
    df_rows = df.select(row_cols)
    summary_df = _build_polars_summary(df)
    symbol_summary_df = _build_polars_symbol_summary(df)

    rows = [_dict_to_position_row(r) for r in df_rows.to_dicts()]

    # Auto-pair positions by lot-waterfall within (account, root_symbol) groups.
    rows = _auto_pair_positions(rows)
    rows = _auto_pair_same_side_hedges(rows)
    try:
        from backend.api.database import async_session as _async_session
        async with _async_session() as _gtt_session:
            _gtt_set = await _fetch_gtt_set(_gtt_session)
        rows = _annotate_gtt(rows, _gtt_set)
    except Exception as _gtt_exc:
        logger.warning(f"positions live: gtt_set fetch failed: {_gtt_exc}")

    # Thread account_stale_since into stale rows so the frontend can
    # render "STALE @ HH:MM" next to the account name without a separate
    # endpoint. _acct_stale_since is built before concat (attrs survive).
    if _acct_stale_since:
        import msgspec as _msc
        rows = [
            _msc.structs.replace(r, account_stale_since=_acct_stale_since[r.account])
            if r.account_stale and r.account in _acct_stale_since
            else r
            for r in rows
        ]
    # Enrich option rows with position-Greeks (Δ × qty, Θ × qty) so the
    # /performance + /dashboard grids can surface them as columns without
    # round-tripping through /api/options/analytics per symbol.
    await _asyncio.to_thread(_enrich_position_greeks, rows)
    # Per-row model Day P&L (2026-12-01 redesign) — fresh every
    # request from durable data, replacing the old process-memory-cache
    # `theoretical_daily_loss` aggregate. Must run AFTER
    # `_enrich_position_greeks` so option rows already carry
    # `underlying_ltp`; reuses it as S_now rather than a second broker
    # quote call. Awaited directly (not `to_thread`) since it does its
    # own async DB reads — see the function's own docstring.
    await _enrich_model_day_pnl(rows)
    # Request-path ticker backstop (2026-12-01) — live path only, never
    # the closed-hours snapshot path below. See
    # `_subscribe_mcx_anchor_contracts_nowait`'s own docstring.
    _subscribe_mcx_anchor_contracts_nowait(rows)
    # Per-exchange close-snapshot overlay (Jul 2026 unified animation model).
    rows = await _overlay_snapshot_for_closed_exchanges(rows, kind="positions")
    # Item 1 (2026-10-22) — the overlay above tags every broad-window-open
    # row as price_source="live"/is_animating=True; numeric fields were
    # already pinned at the raw-DataFrame stage (_pin_pending_open_rows),
    # so last_price/current_price already read prev_close by this point —
    # this only corrects the two display-tag fields the overlay sets
    # independently of that pin. Prewarm (same rationale as the
    # _patch_raw_positions call site above — cheap no-op on an
    # already-warm cache from that earlier call in this same request).
    if rows:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(getattr(r, "exchange", "")).upper() for r in rows}
        )
    rows = _apply_pending_open_tag(rows)
    summary = _polars_df_to_structs(PositionsSummaryRow, summary_df)
    symbol_summary = _polars_df_to_structs(PositionsSymbolSummaryRow, symbol_summary_df)
    stale_accts = sorted(
        {r.account for r in rows if r.account_stale} | _stale_flagged_accounts
    )
    return PositionsResponse(
        rows=rows,
        summary=summary,
        refreshed_at=timestamp_display(),
        stale_accounts=stale_accts,
        symbol_summary=symbol_summary,
    )


# Required columns for the decomposed (intraday-aware) day_change_val
# formula. When all five are present the formula uses overnight_qty ×
# (LTP − close) + buy/sell decomposition; otherwise falls back to
# (LTP − close) × qty (naive overnight-only path).
_INTRADAY_FIELDS = {
    'overnight_quantity', 'day_buy_quantity', 'day_sell_quantity',
    'day_buy_value', 'day_sell_value',
}


def _compute_day_change_val(raw: pd.DataFrame, sel: pd.Index) -> pd.Series:
    """Decomposed intraday day_change_val for the rows indexed by `sel`.

    Vectorised pandas wrapper over `pnl_math.decomposed_intraday_pnl`
    (the scalar canonical formula). Both the polars expression in
    `broker_apis._enrich_positions` and this pandas path call into the
    same module so the formula can never drift between routes.

    See `backend/api/algo/pnl_math.py` for the formula definition +
    rationale. Naive fallback `(LTP − close) × quantity` is used when
    the intraday columns aren't all present (Dhan / Groww adapters).
    """
    _ltp = pd.to_numeric(raw.loc[sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[sel, 'prev_close'], errors='coerce').fillna(0)
    if _INTRADAY_FIELDS.issubset(raw.columns):
        _oq = pd.to_numeric(raw.loc[sel, 'overnight_quantity'], errors='coerce').fillna(0)
        _bq = pd.to_numeric(raw.loc[sel, 'day_buy_quantity'],   errors='coerce').fillna(0)
        _sq = pd.to_numeric(raw.loc[sel, 'day_sell_quantity'],  errors='coerce').fillna(0)
        _bv = pd.to_numeric(raw.loc[sel, 'day_buy_value'],      errors='coerce').fillna(0)
        _sv = pd.to_numeric(raw.loc[sel, 'day_sell_value'],     errors='coerce').fillna(0)
        # decomposed_intraday_pnl(oq, ltp, cls, bq, bv, sv, sq) on Series — pandas
        # broadcasts each scalar op across the index, yielding the same Series shape.
        return decomposed_intraday_pnl(_oq, _ltp, _cls, _bq, _bv, _sv, _sq)
    _qty = pd.to_numeric(raw.loc[sel, 'quantity'], errors='coerce').fillna(0)
    return naive_day_pnl(_ltp, _cls, _qty)


def _override_stale_ltp_from_ticker(raw: pd.DataFrame) -> None:
    """Patch `last_price` from the live KiteTicker tick_map for any
    row whose tradingsymbol the ticker is currently subscribed to.
    Kite's /positions REST API can lag the WS feed by minutes after
    market open for less-liquid contracts (observed on 2026-06-22 at
    09:30 IST, CRUDEOIL options stuck on yesterday's EOD ~30 min
    after MCX open). Without this override day_change_val collapses
    to 0 because (stale_LTP - close_price) === 0.

    Idempotent — only writes when the ticker LTP differs from the
    current row value by > 0.005. After patching, recomputes
    `day_change_val` + `day_change` on the affected rows using the
    canonical decomposed formula so the value stays in sync with
    the new LTP.

    Bookkeeping (ticker pull + LKG fallback + stale flag) is owned
    by `helpers/ltp_patch.apply_ltp_patch`. This route only owns the
    decomposed pnl recompute (positions-specific).

    Scope note (2026-09-24, positions/holdings poll-only redesign):
    an earlier pass of this redesign mistakenly removed this
    function's call sites in `_fetch()` and
    `background._fetch_positions_direct`, on the premise that it was
    the same "between-poll tick patch" mechanism the redesign
    intentionally removed from the frontend. That premise was wrong —
    this function runs INSIDE each poll, correcting that poll's own
    stale broker REST data using the ticker as the correction source;
    it is unrelated to the frontend's between-poll live-delta removal
    (`nav.js`'s `livePositionDayPnl`). The call sites were restored.
    This function is called from three places: `_fetch()` (live
    positions), `background._fetch_positions_direct` (NavStrip poll),
    and `_build_paper_positions_response` (paper positions, which
    have no broker book to poll at all — the ticker is their only
    live mark-to-market source).
    """
    res = apply_ltp_patch(raw, positions_policy)
    if res is None or not res.any_patched:
        return

    # Recompute day_change_val on patched rows — same decomposed
    # formula `broker_apis._enrich_positions` uses. Without this
    # the row's day_change_val would still hold Kite's stale value
    # (computed against the pre-patch LTP === close_price, i.e. zero).
    _sel = pd.Index(res.patched_idx)
    _ltp = pd.to_numeric(raw.loc[_sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[_sel, 'prev_close'], errors='coerce').fillna(0)
    _dcv_calc = _compute_day_change_val(raw, _sel)
    raw.loc[_sel, 'day_change_val'] = _dcv_calc.where(_ltp > 0, raw.loc[_sel, 'day_change_val'])
    raw.loc[_sel, 'day_change'] = _ltp - _cls
    # Additive pnl patch — preserves broker-side adjustments (fees,
    # corporate-action P&L, intraday tax) that the simple `(LTP − avg)
    # × qty + realised` reconstruction would silently drop. Math:
    #
    #   pnl_broker = (old_LTP − avg) × qty + realised + adjustments
    #   pnl_new    = (new_LTP − avg) × qty + realised + adjustments
    #              = pnl_broker + (new_LTP − old_LTP) × qty
    #
    # Without this patch, frontend's `_livePositionsPnl = Σ p.pnl + delta`
    # double-misses: pnl uses stale-REST-LTP and the live delta is ~0
    # (because patched_LTP ≈ SSE live_ltp). Operator: P showed ₹4.6L
    # vs broker's ₹6.27L on a day when illiquid MCX options were
    # stuck on yesterday's close in Kite's REST.
    if 'pnl' in raw.columns:
        _old_ltp_s = pd.Series(
            [res.patched_old_ltp[i] for i in res.patched_idx],
            index=_sel, dtype='float64',
        )
        _qty = pd.to_numeric(raw.loc[_sel, 'quantity'], errors='coerce').fillna(0)
        _pnl_delta = (_ltp - _old_ltp_s) * _qty
        _pnl_current = pd.to_numeric(raw.loc[_sel, 'pnl'], errors='coerce').fillna(0)
        raw.loc[_sel, 'pnl'] = (_pnl_current + _pnl_delta).where(
            _ltp > 0, raw.loc[_sel, 'pnl']
        )
        # Mirror the same additive delta onto `unrealised` — since Day P&L
        # now sources from `realised + unrealised` (baseline-diff SSOT),
        # not `pnl`, leaving `unrealised` stale here silently drops this
        # LTP correction from Day P&L even though `pnl` was fixed (regresses
        # the 2026-06-22 illiquid-MCX-options fix — see module history).
        # `realised` is untouched: the ticker only corrects LTP/mark-to-
        # market, never a realised trade.
        if 'unrealised' in raw.columns:
            _unrealised_current = pd.to_numeric(
                raw.loc[_sel, 'unrealised'], errors='coerce'
            ).fillna(0)
            raw.loc[_sel, 'unrealised'] = (_unrealised_current + _pnl_delta).where(
                _ltp > 0, raw.loc[_sel, 'unrealised']
            )
    # Recompute day_change_percentage + pnl_percentage on patched rows.
    # day_change_val and pnl were updated above; without this step the
    # percentage columns still carry the pre-override broker values and
    # will disagree with the absolute columns by a visible margin.
    recompute_row_percentages(raw, _sel)
    n_stale = len(res.stale_idx)
    logger.info(
        f"positions: ltp-override patched {len(res.patched_idx)}/{len(raw)} rows "
        f"from KiteTicker"
        + (f" ({n_stale} via last-known-good cache)" if n_stale else "")
    )


def _backfill_prev_settlement_pnl(
    raw: pd.DataFrame,
    prev_pnl_map: dict[tuple[str, str], float],
    prev_pnl_kind_map: "dict[tuple[str, str], str] | None" = None,
    prev_pnl_qty_map: "dict[tuple[str, str], float] | None" = None,
) -> None:
    """Set `prev_settlement_pnl` (and `baseline_stale`) on each row from
    yesterday's daily_book total_pnl.

    No-ops when `raw` is empty. Rows with no matching key in `prev_pnl_map`
    (positions opened today) keep `prev_settlement_pnl = None` — the
    PositionRow default for that optional field.

    When `prev_pnl_kind_map` / `prev_pnl_qty_map` are supplied, routes the
    raw baseline through `pnl_math`-adjacent
    `positions_helpers._resolve_prev_settlement_pnl` — a holdings-kind
    baseline (the "holding sold into a CNC position" case) is only used
    when today's row is a genuine CNC sale from that holding, pro-rated by
    the actual sold quantity rather than the holding's full lifetime P&L
    (audit item #4). Omitting the two maps preserves the old unconditional
    behaviour (used by callers that haven't threaded the new maps through).

    `baseline_stale` (2026-11 Day P&L audit) — set via
    `pnl_math.is_baseline_gap(resolved, overnight_quantity)` for every row
    that has an `overnight_quantity` column: True when `prev_settlement_pnl`
    ends up None NOT because the position genuinely opened today, but
    because the broker reports a non-zero overnight carry-over with no
    daily_book baseline resolved for it — i.e. a snapshot-writer gap, not a
    confirmed base_pnl=0. Computed for every row regardless of whether its
    key is present in `prev_pnl_map`, which is why this function no longer
    early-returns when `prev_pnl_map` is empty (a totally empty map is
    exactly the case most likely to hide a systemic gap).
    """
    if raw.empty:
        return
    if 'prev_settlement_pnl' not in raw.columns:
        raw['prev_settlement_pnl'] = None
    if 'baseline_stale' not in raw.columns:
        raw['baseline_stale'] = False
    from backend.api.algo.pnl_math import is_baseline_gap
    from backend.api.routes.positions_helpers import _resolve_prev_settlement_pnl
    _pnl_map = prev_pnl_map or {}
    _kind_map = prev_pnl_kind_map or {}
    _qty_map = prev_pnl_qty_map or {}
    _has_product = 'product' in raw.columns
    _has_dsq = 'day_sell_quantity' in raw.columns
    _has_oq = 'overnight_quantity' in raw.columns
    for idx in raw.index:
        key = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
        resolved = None
        if key in _pnl_map:
            resolved = _resolve_prev_settlement_pnl(
                _pnl_map[key],
                _kind_map.get(key),
                _qty_map.get(key),
                product=raw.at[idx, 'product'] if _has_product else None,
                day_sell_qty=raw.at[idx, 'day_sell_quantity'] if _has_dsq else None,
            )
            raw.at[idx, 'prev_settlement_pnl'] = resolved
        if _has_oq:
            raw.at[idx, 'baseline_stale'] = is_baseline_gap(
                resolved, raw.at[idx, 'overnight_quantity']
            )


def _dict_to_position_row(r: dict) -> "PositionRow":
    """Build a PositionRow from a polars `to_dicts()` record.

    Fields in _NULLABLE_COLS are allowed to stay None; all other None
    values are coerced to 0 to satisfy the non-optional Struct fields.
    """
    return PositionRow(**{k: (v if v is not None or k in _NULLABLE_COLS else 0) for k, v in r.items()})


# Shared CTE fragment — the batch-anchored base_pnl (yesterday's total_pnl)
# lookup. Embedded (via string formatting, no f-string interpolation of
# untrusted data) into the two hot-path combined queries below
# (`_fetch_snapshot_close_map`, `_positions_snapshot`) so each stays a
# SINGLE round trip, and reused verbatim by the standalone
# `_fetch_baseline_pnl_map` helper. See that helper's docstring for the
# full staleness-fix + kind-precedence rationale.
#
# CONTRACT: every caller must define a `latest_batch(account, cutoff_ts,
# max_at)` CTE before including this fragment.
#
#   `cutoff_ts` — the per-account upper bound (exclusive) the baseline
#     batch must be strictly older than.
#   `max_at`    — the "display" batch's own `captured_at` (exclusive upper
#     bound too). Needed IN ADDITION to `cutoff_ts`, not instead of it —
#     belt-and-suspenders against any future caller whose `cutoff_ts` isn't
#     strictly derived from `max_at`'s own session boundary.
#
#   - `_fetch_baseline_pnl_map` / `_fetch_snapshot_close_map` (live-fetch
#     callers): "current" isn't sourced from daily_book at all (it's a
#     live broker fetch), so every account shares one fixed `cutoff_ts`
#     (today's 08:00 IST boundary) with `max_at` set equal to it (a no-op
#     bound). This is NOT immune to self-collision in general — it is
#     safe ONLY while a market segment is genuinely live (a live-fetch
#     "current" during a real session is never equal to the most recent
#     daily_book close-reset row, so no collision). Calling these off a
#     fixed `today_08` cutoff while the market is FULLY CLOSED (weekend/
#     holiday/overnight) DOES self-collide — "today" isn't a live trading
#     session, so the most recent close-reset row's `captured_at` is
#     always < `today_08`, making it both the live-fetch "current" state
#     (broker returns the same frozen prior-session data) AND the
#     resolved "baseline" — verified empirically against real prod
#     `daily_book` data (2026-09 Day P&L audit round 3, item #3
#     follow-up). Callers off market hours must gate on
#     `_any_segment_open()` and use a closed-hours snapshot reader
#     instead — see `backend/api/routes/auth.py:_auth_nav_closed_hours_fallback`.
#   - `_positions_snapshot` (closed-hours reader): BOTH "current" (the
#     displayed batch) and "baseline" are daily_book batches, so
#     `cutoff_ts` must be anchored to the DISPLAYED batch's own trading
#     SESSION — derived purely from `latest_batch.max_at` (its own
#     `captured_at`), NEVER from the `date` column. `date` is stamped by
#     the writer from the wall-clock calendar day at write time, not the
#     trading session captured — a close_settled write that fires just
#     after midnight IST (e.g. MCX close 23:30 + a settled-offset that
#     crosses midnight) gets `date` = the NEXT calendar day, so a
#     `date`-based cutoff_ts sits a full day later than it should and lets
#     an EARLIER SAME-SESSION row (e.g. that day's own 16:00 IST NSE
#     close_settled write) slip through the `captured_at < cutoff_ts`
#     test and get picked as "baseline" — base_pnl ≈ current total_pnl,
#     collapsing Day P&L to ~0 (2026-09 Day P&L audit round 3, item #1;
#     reproduced on real prod data with a fake +307,200 on GOLD and an
#     exact 0 on a real weekend). The captured_at-derived boundary
#     (`date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') -
#     INTERVAL '8 hours') + INTERVAL '8 hours'`) is immune to whatever the
#     `date` column says — it always resolves to the 08:00 IST start of
#     the [08:00, next 08:00) trading-day window `captured_at` itself
#     falls into, correctly excluding every row from that same window
#     (however late it was written) and landing on the strictly prior
#     trading day's close-reset row instead.
#
# `pnl_ranked` additionally excludes flat (`qty = 0`) rows — a fully
# closed historical row is not a "genuine continuation" of a position and
# must not serve as tomorrow's baseline for an unrelated fresh re-entry
# (audit item #5). `pnl_final` carries `kind` + `qty` alongside `total_pnl`
# so callers can detect a holdings-sourced baseline (see
# `positions_helpers._resolve_prev_settlement_pnl`) and gate/pro-rate it
# by the actual sold quantity instead of blindly promoting a holding's
# full lifetime P&L onto an unrelated same-symbol positions row (audit
# item #4).
_BASELINE_PNL_CTE_SQL = """
    latest_pnl_batch AS (
        SELECT daily_book.account, daily_book.kind,
               MAX(daily_book.captured_at) AS max_at
        FROM daily_book
        JOIN latest_batch ON latest_batch.account = daily_book.account
        WHERE daily_book.kind IN ('positions', 'holdings')
          AND daily_book.ltp IS NOT NULL AND daily_book.ltp > 0
          AND daily_book.captured_at < latest_batch.cutoff_ts
          AND daily_book.captured_at < latest_batch.max_at
        GROUP BY daily_book.account, daily_book.kind
    ),
    pnl_ranked AS (
        SELECT daily_book.account, daily_book.symbol, daily_book.kind,
               daily_book.total_pnl, daily_book.qty,
               ROW_NUMBER() OVER (
                   PARTITION BY daily_book.account, daily_book.symbol
                   ORDER BY CASE daily_book.kind WHEN 'positions' THEN 0 ELSE 1 END
               ) AS rn
        FROM daily_book
        JOIN latest_pnl_batch lpb
          ON daily_book.account = lpb.account AND daily_book.kind = lpb.kind
          AND daily_book.captured_at = lpb.max_at
        WHERE daily_book.kind IN ('positions', 'holdings')
          AND daily_book.total_pnl IS NOT NULL
          AND daily_book.qty IS NOT NULL AND daily_book.qty != 0
    ),
    pnl_final AS (
        SELECT account, symbol, total_pnl, kind, qty
        FROM pnl_ranked
        WHERE rn = 1
    )
"""


async def _fetch_baseline_pnl_map(cutoff) -> dict[tuple[str, str], float]:
    """Return base_pnl (yesterday's total_pnl) per (account, tradingsymbol),
    bound to the exact most-recent trading-day batch PER ACCOUNT PER KIND
    before `cutoff` — never an arbitrarily old stale row.

    Replaces the old unbounded `captured_at < today_08 ORDER BY DESC LIMIT 1`
    per-symbol lookup (which could walk back through days/weeks of history
    for a symbol that dropped out of recent batches) and the old 7-day
    `prev_batch` window in `_positions_snapshot` — both shared this same
    staleness risk. Symbols absent from the most-recent batch correctly
    default to base_pnl = 0 (no baseline row → new position) rather than
    reaching back further.

    kind IN ('positions', 'holdings') with a PER-KIND latest-batch anchor
    (not a single cross-kind MAX(captured_at)) — verified against
    production data that positions/holdings snapshots for the same account
    land milliseconds apart within one daily_snapshot run but are never
    exactly equal, so a single shared anchor would silently drop one kind's
    rows. When both kinds have a matching (account, symbol) row (the
    "holding sold into a CNC position" case — see CLAUDE.md "Holdings sold
    → P&L splits"), the 'positions' row wins: today's CNC row already
    contains the correct incremental base, whereas the stale 'holdings' row
    reflects yesterday's full holding.

    Returns {} on any DB error (safe to call unconditionally).
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    out: dict[tuple[str, str], float] = {}
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(f"""
                WITH latest_batch AS (
                    SELECT DISTINCT account,
                           CAST(:baseline_cutoff AS timestamptz) AS cutoff_ts,
                           CAST(:baseline_cutoff AS timestamptz) AS max_at
                    FROM daily_book
                    WHERE kind IN ('positions', 'holdings')
                ),
                {_BASELINE_PNL_CTE_SQL}
                SELECT account, symbol, total_pnl
                FROM pnl_ranked
                WHERE rn = 1
            """).bindparams(baseline_cutoff=cutoff))
            for account, symbol, total_pnl in result.all():
                key = (str(account), str(symbol))
                out[key] = float(total_pnl)
    except Exception as exc:
        logger.warning(f"_fetch_baseline_pnl_map failed: {exc}")
        return {}
    return out


async def _fetch_snapshot_close_map(
    raw: pd.DataFrame,
    cutoff,
) -> tuple[dict, dict, dict, dict]:
    """Query daily_book for the most-recent settlement LTP per (account, symbol).

    Returns the latest entry before today 08:00 IST — the prior-session
    settlement LTP.  Weekend/holiday startup snapshot writes are skipped by
    ``_task_daily_snapshot``; trading-day restart snapshots (00:30–08:00 IST)
    capture the correct MCX settlement LTP from the frozen tick buffer, so
    the single-query path is always correct.

    Returns ``(snapshot_map, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map)``.
    ``snapshot_map`` / ``prev_pnl_map`` are ``dict[tuple[str, str], float]``;
    ``prev_pnl_kind_map`` is ``dict[tuple[str, str], str]`` ('positions' /
    'holdings' — which kind the baseline came from); ``prev_pnl_qty_map`` is
    ``dict[tuple[str, str], float]`` (that winning row's `qty`). All keyed by
    ``(account, tradingsymbol)``. On any DB error logs a warning and returns
    four empty dicts.

    ``snapshot_map`` (ref_close) sourcing is UNCHANGED — governed by the
    documented "close_price / ltp invariant — DO NOT CHANGE" rule in
    CLAUDE.md (unbounded per-symbol DISTINCT ON ... ORDER BY captured_at
    DESC). ``prev_pnl_map`` (base_pnl) is sourced from the batch-anchored
    ``_BASELINE_PNL_CTE_SQL`` fragment (same logic as the standalone
    ``_fetch_baseline_pnl_map`` helper — see its docstring for the full
    staleness-fix + kind='positions'/'holdings' precedence rationale) so a
    symbol absent from the most-recent per-account trading-day batch
    correctly defaults to base_pnl = 0 instead of reaching back to an
    arbitrarily old row. ``prev_pnl_kind_map`` / ``prev_pnl_qty_map`` let
    the caller (`_backfill_prev_settlement_pnl`) detect a holdings-sourced
    baseline and gate/pro-rate it via
    `positions_helpers._resolve_prev_settlement_pnl` (audit item #4) rather
    than blindly promoting a holding's full lifetime P&L onto an unrelated
    same-symbol positions row. Both halves are combined into ONE query (a
    FULL OUTER JOIN of the two independently-keyed result sets) so this
    remains a single round trip, same as before this fix.
    """
    from datetime import datetime as _dt
    from sqlalchemy import text as _sql_text
    from zoneinfo import ZoneInfo

    now_ist = _dt.now(ZoneInfo("Asia/Kolkata"))
    today_08 = now_ist.replace(hour=8, minute=0, second=0, microsecond=0)

    snapshot_map: dict[tuple[str, str], float] = {}
    prev_pnl_map: dict[tuple[str, str], float] = {}
    prev_pnl_kind_map: dict[tuple[str, str], str] = {}
    prev_pnl_qty_map: dict[tuple[str, str], float] = {}
    try:
        from backend.api.database import async_session
        async with async_session() as session:
            result = await session.execute(_sql_text(f"""
                    WITH latest_batch AS (
                        SELECT DISTINCT account,
                               CAST(:today_08 AS timestamptz) AS cutoff_ts,
                               CAST(:today_08 AS timestamptz) AS max_at
                        FROM daily_book
                        WHERE kind IN ('positions', 'holdings')
                    ),
                    {_BASELINE_PNL_CTE_SQL},
                    snapshot_close AS (
                        SELECT DISTINCT ON (account, symbol)
                               account, symbol, ltp AS ref_close
                        FROM daily_book
                        WHERE kind = 'positions'
                          AND ltp IS NOT NULL AND ltp > 0
                          AND captured_at < :today_08
                        ORDER BY account, symbol, captured_at DESC
                    )
                    SELECT
                        COALESCE(sc.account, pf.account) AS account,
                        COALESCE(sc.symbol, pf.symbol)   AS symbol,
                        sc.ref_close,
                        pf.total_pnl,
                        pf.kind,
                        pf.qty
                    FROM snapshot_close sc
                    FULL OUTER JOIN pnl_final pf
                      ON pf.account = sc.account AND pf.symbol = sc.symbol
                """).bindparams(today_08=today_08))
            for account, symbol, ref_close, total_pnl, pnl_kind, pnl_qty in result.all():
                key = (str(account), str(symbol))
                if ref_close is not None:
                    snapshot_map[key] = float(ref_close)
                if total_pnl is not None:
                    prev_pnl_map[key] = float(total_pnl)
                if pnl_kind is not None:
                    prev_pnl_kind_map[key] = str(pnl_kind)
                if pnl_qty is not None:
                    prev_pnl_qty_map[key] = float(pnl_qty)
    except Exception as e:
        logger.warning(f"daily_book close-override query failed: {e}")
        return {}, {}, {}, {}

    return snapshot_map, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map


def _patch_close_from_snapshot_map(
    raw: pd.DataFrame,
    snapshot_map: dict,
) -> list:
    """Apply snapshot LTP values to ``raw`` row-by-row.

    For every row matched in *snapshot_map*:
    - Sets ``prev_close`` unconditionally (the frozen prior-session
      settlement price consumed by the frontend formula).
    - Replaces ``prev_close`` only when the snapshot LTP diverges from
      the current value by more than a tiny epsilon (0.005) — protects
      against rounding noise.

    Returns the list of indices where ``prev_close`` was actually patched.
    """
    patched_idx: list = []
    for idx in raw.index:
        key = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
        snap_ltp = snapshot_map.get(key)
        if snap_ltp is None:
            continue
        # Set prev_close for ALL matched rows regardless of epsilon check —
        # this is the frozen prior-session settlement price consumed by the
        # frontend's (ltp − prev_close) × qty formula.
        try:
            current_close = float(raw.at[idx, 'prev_close']) if pd.notna(raw.at[idx, 'prev_close']) else 0.0
        except (TypeError, ValueError):
            current_close = 0.0
        raw.at[idx, 'prev_close'] = snap_ltp
        if abs(snap_ltp - current_close) <= 0.005:
            continue
        patched_idx.append(idx)
    return patched_idx


async def _apply_second_pass_fallback(raw: pd.DataFrame) -> list:
    """Fallback for rows whose ``prev_close`` is still 0 after the first pass.

    Reads ``daily_book.ltp`` directly because the snapshot at 23:45 IST is
    captured before the MCX BHAV publishes at 00:15 IST, so the stored
    ``prev_close`` at that time equals last-traded ≈ ltp (stale).
    ``daily_book.ltp`` in the settlement snapshot IS the settlement price.

    Only fires when at least one row still has ``prev_close == 0.0``.
    Returns the list of indices patched.  On any DB error logs a warning and
    returns ``[]``.
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    patched_idx2: list = []
    zero_mask = raw['prev_close'] == 0.0
    if not zero_mask.any():
        return patched_idx2

    zero_indices = raw.index[zero_mask].tolist()
    syms_needing_fallback = list({str(raw.at[i, 'tradingsymbol']) for i in zero_indices})
    try:
        async with async_session() as session:
            result2 = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol) account, symbol, ltp AS prev_close
                FROM daily_book
                WHERE kind = 'positions'
                  AND ltp IS NOT NULL AND ltp > 0
                  AND symbol = ANY(:syms)
                ORDER BY account, symbol, captured_at DESC
            """), {"syms": syms_needing_fallback})
            fallback_map: dict[tuple[str, str], float] = {
                (str(acc), str(sym)): float(pc)
                for acc, sym, pc in result2.all()
            }
        for idx in zero_indices:
            key2 = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
            fallback_close = fallback_map.get(key2)
            if fallback_close is None:
                continue
            raw.at[idx, 'prev_close'] = fallback_close
            patched_idx2.append(idx)
    except Exception as e:
        logger.warning(f"positions: close-override second-pass query failed: {e}")
    return patched_idx2


async def _override_stale_close_from_snapshot(raw: pd.DataFrame) -> None:
    """Set ``prev_close`` from the most-recent daily_book snapshot LTP per
    (account, tradingsymbol). When found, recomputes the decomposed
    day_change_val so the row reflects the actual move since the prior
    session's authoritative close.

    Uses ``daily_book.ltp`` directly — the actual settlement LTP captured
    at session end and the canonical prior-session reference price.

    All matched rows have ``prev_close`` set unconditionally."""
    if raw.empty or 'tradingsymbol' not in raw.columns or 'account' not in raw.columns:
        return

    # Ensure prev_close column exists; do NOT clobber broker-supplied values.
    # Old code wrote to a separate 'previous_close' scratch column; after the
    # rename to 'prev_close', zeroing unconditionally would wipe the
    # broker-supplied prior-close value for rows that get no snapshot match.
    if 'prev_close' not in raw.columns:
        raw['prev_close'] = 0.0

    if not (raw["account"].notna() & raw["tradingsymbol"].notna()).any():
        return

    # Cutoff = last passed 08:00 IST boundary (the prev_close invariant).
    # Use NON-MCX gate; MCX gate has the same reset time (08:00 IST) so one
    # cutoff covers all exchanges.  Both daily_book snapshots (NSE ~15:45 and
    # MCX ~00:15) fall before the 08:00 boundary and are included by this query.
    from backend.api.helpers.exchange_clock import settlement_cutoff_for
    today_ist_cutoff = await settlement_cutoff_for("NON-MCX")

    (snapshot_map, prev_pnl_map, prev_pnl_kind_map,
     prev_pnl_qty_map) = await _fetch_snapshot_close_map(raw, today_ist_cutoff)
    patched_idx = _patch_close_from_snapshot_map(raw, snapshot_map)
    patched_idx2 = await _apply_second_pass_fallback(raw)

    # Backfill prev_settlement_pnl — yesterday's total_pnl for each position
    # that exists in the daily_book snapshot.  Rows opened today have no entry
    # and remain None (the PositionRow default). Holdings-sourced baselines
    # are gated/pro-rated by kind+qty — see _backfill_prev_settlement_pnl.
    _backfill_prev_settlement_pnl(raw, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map)

    all_patched = patched_idx + patched_idx2
    if not all_patched:
        return

    # Recompute day_change_val on patched rows only — same decomposed
    # formula broker_apis uses, kept in sync. Non-patched rows keep
    # broker_apis' value untouched so backfilled Dhan rows (where the
    # backfill computes day_chg = (LTP - close) × qty as a fallback for
    # missing intraday fields) stay correct.
    # (Uses module-level _INTRADAY_FIELDS via _compute_day_change_val.)
    _sel = pd.Index(all_patched)
    _ltp = pd.to_numeric(raw.loc[_sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[_sel, 'prev_close'], errors='coerce').fillna(0)
    _dcv_calc = _compute_day_change_val(raw, _sel)
    raw.loc[_sel, 'day_change_val'] = _dcv_calc.where(_ltp > 0, raw.loc[_sel, 'day_change_val'])
    raw.loc[_sel, 'day_change'] = _ltp - _cls
    # Recompute day_change_percentage + pnl_percentage on patched rows.
    # prev_close was set above and day_change_val just recomputed;
    # without this step the percentage columns lag the absolute columns
    # (same fix applied to _override_stale_ltp_from_ticker above).
    recompute_row_percentages(raw, _sel)
    if patched_idx:
        logger.info(f"positions: close-override patched {len(patched_idx)}/{len(raw)} rows from daily_book")
    if patched_idx2:
        logger.info(
            f"positions: close-override second-pass (MCX option fallback) patched "
            f"{len(patched_idx2)}/{len(raw)} rows from daily_book.prev_close"
        )


def _resolve_pending_open_exchanges(raw: pd.DataFrame) -> set:
    """Return the subset of *raw*'s ``exchange`` values whose configured
    `market_segments` session has not genuinely opened yet (Item 1,
    2026-10-22). See `snapshot_gate.is_segment_pending_open`'s docstring
    for the live incident this closes — the system's broad broker-
    connectivity window (08:00-23:31 IST) is wider than each exchange's
    real session hours (MCX 09:00, NSE 09:15), so a row can carry a live
    `last_price` genuinely diverging from `prev_close` purely from that
    gap, with no real local trade behind it.
    """
    if raw.empty or 'exchange' not in raw.columns:
        return set()
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    exchanges = {str(e).upper() for e in raw['exchange'].dropna().unique()}
    return {e for e in exchanges if is_segment_pending_open(e, now)}


def _pending_open_mask(raw: pd.DataFrame, pending_exchanges: set) -> "pd.Series":
    """Boolean mask shared by `_pin_pending_open_rows` (numeric pin, this
    module) and `tag_position_rows_price_source` (ctx.position_rows
    price_source tag, background.py — Sprint 3 of the auto-close-short-
    option plan) — the ONE predicate for "this row is on a pending-open
    exchange with a resolved prev_close", so the two call sites can
    never disagree about which rows were actually numerically pinned.
    Returns an all-False Series (never raises) on missing columns or an
    empty frame."""
    if raw.empty or not pending_exchanges or 'exchange' not in raw.columns \
            or 'prev_close' not in raw.columns:
        return pd.Series(False, index=raw.index, dtype=bool)
    pc = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
    return raw['exchange'].astype(str).str.upper().isin(pending_exchanges) & (pc > 0)


def _pin_pending_open_rows(raw: pd.DataFrame, pending_exchanges: set) -> None:
    """In-place: for any row on a *pending_exchanges* exchange with a
    resolved ``prev_close`` > 0, pin last_price to prev_close and
    recompute unrealised/pnl/day_change(_val/_percentage) so the row
    reads as "no move yet" — both Day P&L AND lifetime P&L, since no
    real local trade has happened during this pre-open gap (Item 1,
    2026-10-22).

    Must run AFTER `apply_day_change_backstop` so this pin has final
    authority — the backstop's Case 1/3 rescues would otherwise re-derive
    a nonzero day_change_val from this row's (now-pinned) pnl.

    `price_source='pending_open'` tagging happens separately, at the
    PositionRow-struct level (`_apply_pending_open_tag`) — this raw-
    DataFrame step runs before `_build_polars_summary`, so the
    account/symbol rollups (the NavStrip P badge the live incident
    surfaced) see the pinned numbers too, not just the per-row display.
    """
    if raw.empty or not pending_exchanges or 'exchange' not in raw.columns:
        return
    if 'prev_close' not in raw.columns:
        return
    mask = _pending_open_mask(raw, pending_exchanges)
    if not mask.any():
        return
    sel = raw.index[mask]
    cls = pd.to_numeric(raw.loc[sel, 'prev_close'], errors='coerce').fillna(0)
    raw.loc[sel, 'last_price'] = cls
    avg = pd.to_numeric(raw.loc[sel, 'average_price'], errors='coerce').fillna(0)
    qty = pd.to_numeric(raw.loc[sel, 'quantity'], errors='coerce').fillna(0)
    unreal = (cls - avg) * qty
    if 'unrealised' in raw.columns:
        raw.loc[sel, 'unrealised'] = unreal
    if 'realised' in raw.columns:
        realised = pd.to_numeric(raw.loc[sel, 'realised'], errors='coerce').fillna(0)
    else:
        realised = pd.Series(0.0, index=sel)
    raw.loc[sel, 'pnl'] = realised + unreal
    raw.loc[sel, 'day_change'] = 0.0
    raw.loc[sel, 'day_change_val'] = 0.0
    raw.loc[sel, 'day_change_percentage'] = 0.0
    recompute_row_percentages(raw, sel)
    logger.info(
        f"positions: pending_open pin applied to {len(sel)}/{len(raw)} rows "
        f"(exchanges={sorted(pending_exchanges)})"
    )


def _apply_pending_open_tag(rows: list) -> list:
    """Final post-overlay pass (Item 1, 2026-10-22): re-tag any row whose
    exchange segment has not genuinely opened yet as
    ``price_source='pending_open'``, ``is_animating=False`` — overriding
    `_overlay_snapshot_for_closed_exchanges`'s "live" tag for broad-window
    -open rows. Numeric fields (last_price/current_price/pnl/day_change*)
    were already pinned upstream in `_pin_pending_open_rows`; this step
    only corrects the two tag fields the overlay sets independently of
    that pin.
    """
    if not rows:
        return rows
    import msgspec as _msc
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    cache: dict = {}

    def _pending(exch: str) -> bool:
        e = (exch or "").upper()
        if e not in cache:
            cache[e] = is_segment_pending_open(e, now)
        return cache[e]

    out = []
    for r in rows:
        pc = getattr(r, "prev_close", 0.0) or 0.0
        if pc > 0 and _pending(getattr(r, "exchange", "")):
            out.append(_msc.structs.replace(
                r, price_source="pending_open", is_animating=False,
                current_price=float(pc),
            ))
        else:
            out.append(r)
    return out


def tag_position_rows_price_source(
    position_rows: "list[dict]", raw: "pd.DataFrame", pending_exchanges: set,
) -> None:
    """In-place: stamp `price_source` on each dict in *position_rows* — a
    PLAIN `list[dict]` (e.g. `ctx.position_rows`, built via
    `raw.to_dict('records')`), NOT a msgspec `PositionRow` (which has its
    own tagging path via `_apply_pending_open_tag` / the closed-exchange
    overlay — this function is never applied to that path and must not
    be).

    Sprint 3 fix (auto-close-short-option plan) — closes the gap in
    `metric_gain_from_entry_pct`/`metric_short_option_gain_from_entry_
    pct`'s own degraded-`price_source` guard: the background agent-engine
    cycle (`background.py:_perf_run_agent_engine`) builds `ctx.
    position_rows` straight from the raw broker DataFrame, which never
    carries a `price_source` column at all — only the `/api/positions`
    HTTP response layer tags one. Without this, a pending-open or
    already-flat/settled row was silently evaluated by those metrics at
    a pinned/frozen price with no signal that it was degraded.

    Two cases, in priority order (matching `_process_overlay_row`'s own
    precedence — a flat row is "settled" regardless of exchange state,
    checked FIRST):
      1. `quantity == 0` (flat) -> `'snapshot_settled'`, same predicate as
         `_row_is_settled_flat`.
      2. Else, a row selected by `_pending_open_mask` (same predicate
         `_pin_pending_open_rows` numerically pins) -> `'pending_open'`.

    Deliberately scoped NO FURTHER than this: the third degraded tag,
    `'snapshot_unsettled'`, is produced by `_overlay_snapshot_for_closed_
    exchanges`'s daily_book-backed lookup, which has no equivalent call
    anywhere in the background cycle — reproducing it here would mean
    duplicating that whole async DB-snapshot pipeline inside the
    hot agent-engine tick, a materially larger change than "stamp a tag
    onto rows already in hand". A non-flat position on a currently
    CLOSED (not merely pending-open) exchange is therefore left
    untouched by this function (no `price_source` key at all, read as
    "live" by both metrics' own convention for an absent key) — a known,
    deliberate limitation, not a silent gap.

    `position_rows` and `raw` MUST align 1:1 by row order (true for any
    caller using `raw.to_dict('records')` with no intervening reindex/
    filter — exactly how `_perf_run_agent_engine` builds `position_rows`
    today).
    """
    if not position_rows or raw is None or raw.empty:
        return
    pending_mask = _pending_open_mask(raw, pending_exchanges)
    pending_list = pending_mask.tolist()
    n = min(len(position_rows), len(pending_list))
    for i in range(n):
        row = position_rows[i]
        try:
            qty = float(row.get('quantity', 0) or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty == 0:
            row['price_source'] = 'snapshot_settled'
        elif pending_list[i]:
            row['price_source'] = 'pending_open'


async def _build_paper_positions_response() -> PositionsResponse:
    """Synthesize paper positions from filled AlgoOrder rows and mark-to-market
    them using the KiteTicker tick map + daily_book close_price snapshot.

    Returns a PositionsResponse whose rows all carry mode='paper'.
    """
    from backend.api.algo.paper import synthesize_paper_positions

    raw_dicts = await synthesize_paper_positions()
    if not raw_dicts:
        return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())

    # Convert to DataFrame for vectorised LTP + close patches.
    raw = pd.DataFrame(raw_dicts)

    # Patch last_price from KiteTicker (same path as live positions).
    # We want the freshest LTP; fall through to LKG cache if ticker
    # has no sample.  The policy matches positions_policy from ltp_patch.
    _override_stale_ltp_from_ticker(raw)

    # Patch close_price from daily_book (prior-session authoritative close).
    # Paper rows carry close_price=0.0 from the synthesis step; this
    # replaces them so day_change_val can be computed correctly.
    await _override_stale_close_from_snapshot(raw)

    # Day P&L baseline (prev_settlement_pnl) for paper rows — computed
    # DIRECTLY from the paper fill ledger (synthesize_paper_positions()'s
    # `_prev_net_qty`/`_prev_notional` scratch columns), not from
    # daily_book. Paper positions have no daily_book snapshot lineage of
    # their own, so the generic `_backfill_prev_settlement_pnl` call
    # inside `_override_stale_close_from_snapshot` above almost always
    # finds no match for a genuine paper-only position — and when the
    # same (account, symbol) ALSO happens to carry a real LIVE position,
    # it would wrongly borrow that live baseline for this paper row.
    # This always overwrites with the paper-specific value once
    # `prev_close` (real market settlement price) is known. A position
    # with no fills before today's session boundary (prev_qty == 0) gets
    # `prev_settlement_pnl = NaN` here — converted to None below, the
    # same "no baseline yet" convention the live-position path uses for
    # a position opened today (base_pnl=0 in the frontend formula, so
    # today's full lifetime P&L correctly IS the Day P&L).
    if {'_prev_net_qty', '_prev_notional', 'prev_close'}.issubset(raw.columns):
        _prev_qty = pd.to_numeric(raw['_prev_net_qty'], errors='coerce').fillna(0)
        _prev_notional = pd.to_numeric(raw['_prev_notional'], errors='coerce').fillna(0)
        _cls_p = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
        _had_overnight = _prev_qty != 0
        _prev_pnl_calc = _cls_p * _prev_qty - _prev_notional
        raw['prev_settlement_pnl'] = _prev_pnl_calc.where(_had_overnight, other=float('nan'))

    # Recompute pnl = (last_price - average_price) × quantity.
    # Paper rows don't have broker-side unrealised; we compute from scratch.
    if 'last_price' in raw.columns and 'average_price' in raw.columns:
        _ltp = pd.to_numeric(raw['last_price'],    errors='coerce').fillna(0)
        _avg = pd.to_numeric(raw['average_price'], errors='coerce').fillna(0)
        _qty = pd.to_numeric(raw['quantity'],       errors='coerce').fillna(0)
        raw['pnl'] = (_ltp - _avg) * _qty
        raw['pnl_percentage'] = (
            raw['pnl'] / ((_avg * _qty).abs().replace(0, float('nan'))) * 100
        ).fillna(0)

    # Compute day_change_val using naive (LTP - close) × qty.
    # Paper positions don't carry overnight/buy/sell decomposition so
    # we always use the naive formula here — this is correct for paper
    # because every fill happened during the current session.
    if 'last_price' in raw.columns and 'prev_close' in raw.columns:
        _ltp_s  = pd.to_numeric(raw['last_price'],  errors='coerce').fillna(0)
        _cls_s  = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
        _qty_s  = pd.to_numeric(raw['quantity'],     errors='coerce').fillna(0)
        raw['day_change_val'] = naive_day_pnl(_ltp_s, _cls_s, _qty_s)
        raw['day_change'] = _ltp_s - _cls_s
        _prev_val = (_cls_s * _qty_s).abs()
        raw['day_change_percentage'] = (
            raw['day_change_val'] / _prev_val.replace(0, float('nan')) * 100
        ).fillna(0)

    # Item 1 (2026-10-22) pending-open pin — paper positions are
    # mark-to-market against the SAME live broker/ticker LTP as live
    # positions (`_override_stale_ltp_from_ticker` above), so they carry
    # the identical pre-open-gap exposure `_pin_pending_open_rows` fixes
    # for the live path. Must run AFTER the paper-specific pnl/
    # day_change_val recompute above (that block unconditionally
    # overwrites both columns for every row) so this pin has final
    # authority, same ordering invariant as `_patch_raw_positions`.
    if not raw.empty and 'exchange' in raw.columns:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(e).upper() for e in raw['exchange'].dropna().unique()}
        )
        pending_exchanges = _resolve_pending_open_exchanges(raw)
        _pin_pending_open_rows(raw, pending_exchanges)

    # prev_settlement_pnl is deliberately excluded from the blanket
    # numeric fillna(0) below — NaN there means "no overnight baseline"
    # (every fill happened today) and must reach PositionRow as None,
    # not a coerced 0/NaN (msgspec/JSON can't serialize a float NaN).
    numeric = raw.select_dtypes(include='number').columns
    numeric = numeric.drop('prev_settlement_pnl', errors='ignore')
    raw[numeric] = raw[numeric].fillna(0)

    rows: list[PositionRow] = []
    valid = set(PositionRow.__struct_fields__)
    for r in raw.to_dict(orient='records'):
        kwargs = {k: (r[k] if r[k] is not None else 0) for k in r}
        # pandas represents a missing float as NaN, not None, so the
        # generic `is not None` check above doesn't catch it here.
        if 'prev_settlement_pnl' in kwargs and pd.isna(kwargs['prev_settlement_pnl']):
            kwargs['prev_settlement_pnl'] = None
        kwargs.setdefault('last_price_stale', False)
        kwargs['mode'] = 'paper'
        kwargs = {k: v for k, v in kwargs.items() if k in valid}
        rows.append(PositionRow(**kwargs))

    # Item 1 (2026-10-22) tag correction — this function has no
    # `_overlay_snapshot_for_closed_exchanges` call of its own (paper
    # rows default to price_source="live"/is_animating=True unconditionally
    # at construction above), so the pending_open tag never gets applied
    # by anything else on this path.
    rows = _apply_pending_open_tag(rows)

    summary = build_summary_from_rows(rows)
    symbol_summary = build_symbol_summary_from_rows(rows)
    return PositionsResponse(
        rows=rows, summary=summary, refreshed_at=timestamp_display(),
        symbol_summary=symbol_summary,
    )


def _batch_fetch_spots(underlying_keys: set[str]) -> dict[str, float]:
    """Fetch last_price for each key in *underlying_keys* via one broker.quote() call.

    Returns a dict mapping each key to its spot price. Returns {} on broker
    failure so the caller can skip Greek computation gracefully.
    """
    from backend.brokers.registry import get_market_data_broker
    try:
        broker = get_market_data_broker()
        spot_data = broker.quote(list(underlying_keys)) or {}
        return {k: float(v.get("last_price") or 0.0) for k, v in spot_data.items()}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Greeks enrich: underlying spot fetch failed: {exc}")
        return {}


def _enrich_position_greeks(rows: list) -> None:
    """In-place: compute Δ-exposure (delta × qty) and Θ-per-day (theta × qty)
    for every row whose tradingsymbol parses as an option (CE / PE). Non-
    option rows leave both at 0.0 (PositionRow defaults).

    Underlying spots are fetched once per unique underlying via the price
    broker (~1 round-trip total, not per-row). IV is calibrated from each
    row's last_price using the existing bisection solver. A row's Greeks
    are silently skipped (delta_pos / theta_pos stay 0) when:
      - last_price is non-positive (closed-out row)
      - the underlying spot resolves to 0 (broker quote failed)
      - parse_tradingsymbol returns None (not a recognised F&O sym)
    """
    if not rows:
        return
    from backend.api.algo.derivatives import (
        parse_tradingsymbol, implied_vol, greeks, option_underlying_quote_key,
        DEFAULT_RISK_FREE, is_mcx_underlying, implied_vol_76, greeks_76,
    )

    # Pass 1 — parse + collect unique underlying keys we need spots for.
    # option_underlying_quote_key() returns the right key shape for both
    # equity options (NSE:RELIANCE / NSE:NIFTY 50) AND MCX commodity
    # options (MCX:CRUDEOIL26JUNFUT — the matching-month future, which
    # serves as the spot proxy for MCX since the exchange has no separate
    # spot ticker). Falling back to a naked NSE:<name> for MCX would
    # always 404 and silently zero out the Greeks for every commodity row.
    parsed_by_idx: dict[int, tuple[dict, str]] = {}
    underlying_keys: set[str] = set()
    today = pd.Timestamp.now().normalize().date()
    for i, r in enumerate(rows):
        if r.quantity == 0 or r.last_price <= 0:
            continue
        p = parse_tradingsymbol(r.tradingsymbol)
        if not p or p.get("kind") != "opt":
            continue
        u_key = option_underlying_quote_key(r.tradingsymbol)
        if not u_key:
            continue
        parsed_by_idx[i] = (p, u_key)
        underlying_keys.add(u_key)

    if not parsed_by_idx:
        return

    # Pass 2 — single batched broker.quote() for every underlying.
    spot_by_key = _batch_fetch_spots(underlying_keys)

    # Pass 3 — per-option IV calibration + greeks compute.
    for i, (p, u_key) in parsed_by_idx.items():
        row = rows[i]
        S = spot_by_key.get(u_key, 0.0)
        # SSOT: publish the underlying spot on the row itself. Frontend
        # NavStrip P.expiry, Snapshot Exp P&L, payoff overlay all consume
        # this instead of reconstructing it via multi-source client-side
        # fallbacks. Operator 2026-07-01: "use ssot."
        #
        # MCX commodity options resolve underlying spot as the matching
        # futures contract (option_underlying_quote_key above) — price
        # that via Black-76, not cash-spot BS (see derivatives.py
        # module comment on `_gbs_price`'s cost-of-carry `b`). Computed
        # here (before the stamp below) so both the Greeks branch AND
        # the underlying_anchor_contract stamp share one answer.
        is_mcx = is_mcx_underlying(p.get("root") or "")
        # P2-B fix (2026-11-29 audit): only stamp when S is genuinely
        # positive. A failed/zero quote (broker outage, underlying not
        # in the batch response) must leave `row.underlying_ltp` at its
        # schema default (`None`, since schemas.py's P2-B fix), never a
        # fabricated 0.0 — so a downstream consumer can distinguish
        # "quote failed" from "quote genuinely resolved to zero" (which
        # cannot happen for a real price anyway, but the distinction
        # matters for "quote never attempted/failed" vs "resolved").
        if S > 0:
            row.underlying_ltp = S
            # 2026-12-01 fix — stamp the REAL resolved futures contract
            # `S` was priced against (MCX only; see schemas.py's field
            # comment for why NSE/NFO is skipped). `u_key` is always
            # "EXCHANGE:SYMBOL" (option_underlying_quote_key's own
            # contract) — split off the exchange prefix.
            if is_mcx and ":" in u_key:
                row.underlying_anchor_contract = u_key.split(":", 1)[1]
        if S <= 0:
            continue
        K = float(p.get("strike") or 0.0)
        if K <= 0:
            continue
        expiry = p.get("expiry")
        if not expiry:
            continue
        T_days = max((expiry - today).days, 0)
        T_years = max(T_days, 1) / 365.0   # never let T hit zero
        try:
            iv_fn, g_fn = (implied_vol_76, greeks_76) if is_mcx else (implied_vol, greeks)
            sigma = iv_fn(row.last_price, S, K, T_years, DEFAULT_RISK_FREE, p["opt_type"])
            g = g_fn(S, K, T_years, DEFAULT_RISK_FREE, sigma, p["opt_type"])
            row.delta_pos = g["delta"] * row.quantity
            row.theta_pos = g["theta"] * row.quantity
        except Exception:
            # Single-row failures must NOT poison the whole positions
            # response — the operator gets 0/0 for this row and keeps
            # going. Log at debug, not error.
            logger.debug(f"Greeks compute failed for {row.tradingsymbol}", exc_info=True)


def _subscribe_mcx_anchor_contracts_nowait(rows: list) -> None:
    """Fire-and-forget: subscribe each row's resolved
    `underlying_anchor_contract` to KiteTicker so a live tick exists for
    the frontend's live-tick-first tier chain, closing the up-to-5-minute
    gap before `background.py`'s own per-cycle MCX-anchor subscribe
    (`_add_mcx_spot_anchors`) next runs.

    Only relevant for the bimonthly-cycle MCX roots (GOLD/GOLDM/SILVER/
    SILVERM) whose real settlement-anchor future can differ from the
    plain front-month future `_add_mcx_spot_anchors` always subscribes —
    those roots are exactly the ones where `underlying_anchor_contract`
    is populated. Live path only (never the closed-hours snapshot path):
    there is no ticker to feed while the market is shut, and the
    snapshot read must not acquire this side effect.

    Must be called from an async context (uses `asyncio.create_task`),
    never from `_enrich_position_greeks` itself — that function runs
    inside `asyncio.to_thread()`, where there is no running event loop
    for `create_task` to attach to.
    """
    if not rows:
        return
    anchor_syms = {
        r.underlying_anchor_contract
        for r in rows
        if getattr(r, "underlying_anchor_contract", None)
    }
    if not anchor_syms:
        return
    try:
        import asyncio
        from backend.brokers.kite_ticker import get_ticker
        from backend.api.routes.options import _subscribe_anchor_nowait
        ticker = get_ticker()
        for anchor_sym in anchor_syms:
            # has_sym() pre-check so a repeat request (the common case —
            # most requests see the same already-subscribed anchor) skips
            # even the cheap day-cached token resolve, not just the
            # network hop.
            if not ticker.has_sym(anchor_sym):
                asyncio.create_task(_subscribe_anchor_nowait(anchor_sym, "MCX"))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"positions: MCX anchor-contract subscribe skipped: {exc}")


# ---------------------------------------------------------------------------
# Per-row model Day P&L (2026-12-01 redesign)
# ---------------------------------------------------------------------------
#
# Replaces the old portfolio-wide `PositionsResponse.theoretical_daily_loss`
# aggregate (see that field's own schema comment). The old value lived in
# `agent_engine._LIVE_THEO_DAILY_LOSS_CACHE`, a process-memory cache
# populated only once per LIVE background tick — restart-fragile, and
# structurally `None` for the whole closed overnight/weekend window (no
# live tick is possible with no broker connection). Every function below
# is fresh-per-request, DB/pure-math only, exactly like
# `_enrich_position_greeks` right above it and like the derivatives Payoff
# chart's own theoretical reprice (`options.py`, which never uses a
# live-tick-only cache either).
#
# `agent_engine.py`'s `_LIVE_THEO_DAILY_LOSS_CACHE` /
# `_publish_live_theo_daily_loss()` / `get_live_theoretical_daily_loss()`
# and ALL of `grammar.py`'s `_portfolio_theoretical_loss_daily()` /
# `_underlying_theo_legs_since_baseline_and_entry()` / the `alert_state[
# 'underlying_theo_baseline']` σ-calibration cache remain the SEPARATE,
# already-shipped `loss-positions-total` loss-GUARD feature — untouched by
# this change, and not read by anything below EXCEPT the two pure,
# side-effect-free functions explicitly named as reused in each helper's
# own docstring (`agent_engine._capture_opt_leg_baseline`,
# `agent_engine._theo_baseline_reconciles`, `grammar._theo_reprice_fut_leg`,
# `grammar._theo_reprice_opt_leg`) — calibrating/repricing fresh from THIS
# module's own durable inputs, never reading or writing that guard's
# process-memory `alert_state`.


async def _model_prior_trading_day(ref_ist) -> "object":
    """Floor-walk to the most recent REAL trading day strictly BEFORE
    `ref_ist`'s own trading session — i.e. "the close before ref", never
    `ref_ist`'s own session even when that session is itself a trading
    day still in progress.

    `ref_ist` is NOT always wall-clock "now" — see `_enrich_model_
    day_pnl`'s own `anchor_ts` parameter. On the closed-hours snapshot
    path, `ref_ist` is the DISPLAYED batch's own `captured_at` (e.g.
    Friday ~15:30 when a Saturday request is serving Friday's frozen
    snapshot), so this resolves to the close BEFORE Friday (Thursday),
    matching `ltp_base` (`row.prev_close`, itself Friday-session's own
    baseline = Thursday's close) — never wall-clock "today" (which on a
    weekend would wrongly resolve to Friday itself, one session too
    late, miscalibrating σ against the WRONG baseline spot).

    Deliberately NOT a reuse of `routes/brokers.py:_last_completed_
    trading_session_date()` — that helper starts its floor-walk from
    `session_date_of(ref_ist)` itself (ref's own session date) and only
    steps backward when that date ISN'T a trading day, so during a live
    session it would return ref's OWN day, not the day before. This
    helper always steps back one day first, matching its own "the close
    before ref" need.

    Used ONLY to anchor `baseline_ts` for the per-leg σ-calibration below
    — i.e. to compute a reasonable days-to-expiry at "baseline capture
    time". Precision to the exact settlement minute is NOT required: a
    few hours' error in time-to-expiry changes an implied-vol calibration
    by an immaterial amount for any realistic expiry, and
    `agent_engine._theo_baseline_reconciles` (the SAME reconciliation
    guard the separate loss-guard feature already relies on) is the real
    safety net against a calibration that drifts too far — see this
    module's own `_model_price_option_leg` docstring.

    `is_trading_day()` is called WITHOUT `exchange=`/`now=`, so this never
    triggers a live broker probe — same convention `_last_completed_
    trading_session_date()` documents for its own identical call."""
    from datetime import timedelta
    import asyncio as _asyncio
    from backend.brokers.broker_apis import fetch_holidays
    from backend.shared.helpers.date_time_utils import is_trading_day
    from backend.api.algo.expiry_freeze import session_date_of

    try:
        holidays = await _asyncio.to_thread(fetch_holidays, "NSE")
    except Exception:
        holidays = set()
    floor_date = session_date_of(ref_ist) - timedelta(days=1)
    for _ in range(10):
        if is_trading_day(floor_date, holidays):
            break
        floor_date -= timedelta(days=1)
    return floor_date


def _model_classify_rows(rows: list) -> tuple[list[int], dict, set]:
    """Pure Pass-1 classification over *rows* for the model-Day-P&L
    enrichment below — extracted to its own function to keep
    `_enrich_model_day_pnl` under the radon complexity gate, and so
    it's independently testable with no DB/IO.

    Returns `(fut_idx, opt_candidates, anchor_pairs_needed)`:
      - `fut_idx`: row indices parsing as a non-flat futures leg.
      - `opt_candidates`: `{row_idx: (parsed, anchor_exchange, anchor_symbol)}`
        for every non-flat option leg whose underlying-anchor contract
        resolved (`option_underlying_quote_key` — the SAME anchor contract
        `_enrich_position_greeks` already resolves S_now against, so this
        function's S_base and that function's S_now can never disagree on
        WHICH contract they're pricing).
      - `anchor_pairs_needed`: the de-duplicated `(exchange, symbol)` set
        every option candidate needs a baseline close resolved for.

    Non-flat check reuses `grammar._theo_leg_is_non_flat` (the exact
    definition the SEPARATE loss-guard feature already uses for the same
    concept) rather than a bare `quantity == 0` comparison, even though
    `PositionRow.quantity` is a typed `int` with no NaN risk at this layer
    — per the operator's explicit "reuse that helper, don't reinvent it"
    instruction for this redesign."""
    from backend.api.algo.derivatives import parse_tradingsymbol, option_underlying_quote_key
    from backend.api.algo.grammar import _theo_leg_is_non_flat

    fut_idx: list[int] = []
    opt_candidates: dict[int, tuple[dict, str, str]] = {}
    anchor_pairs_needed: set[tuple[str, str]] = set()
    for i, r in enumerate(rows):
        if not _theo_leg_is_non_flat({"quantity": r.quantity}):
            continue
        p = parse_tradingsymbol(r.tradingsymbol)
        if not p:
            continue
        kind = p.get("kind")
        if kind == "fut":
            fut_idx.append(i)
            continue
        if kind != "opt":
            continue
        u_key = option_underlying_quote_key(r.tradingsymbol)
        if not u_key or ":" not in u_key:
            continue
        anchor_exch, anchor_sym = u_key.split(":", 1)
        anchor_exch = anchor_exch.upper()
        opt_candidates[i] = (p, anchor_exch, anchor_sym)
        anchor_pairs_needed.add((anchor_exch, anchor_sym))
    return fut_idx, opt_candidates, anchor_pairs_needed


def _model_flatten_entry_rows(raw: dict) -> dict:
    """Flatten `entry_baseline.fetch_entry_baseline_rows()`'s
    `{(account, symbol, session_date): [row, ...]}` (each list already
    sorted most-recent-`filled_at`-first) into the
    `{(account, symbol, side): row}` shape `_model_resolve_leg_baseline_
    inputs()` reads — one row PER SIDE, the most recent of that side
    (both a BUY-side and a SELL-side entry can legitimately coexist for
    the same symbol on the same day — e.g. bought, sold, bought again —
    and the caller picks by the position's OWN current side). A row with
    no resolved `underlying_price` is skipped here — Consumer 1 can
    never calibrate σ against a `None` spot, even though that same row
    is perfectly usable by the payoff-clip consumer's order overlay."""
    out: dict = {}
    for (account, symbol, _session), rows in raw.items():
        for row in rows:
            if row.get("underlying_price") is None:
                continue
            key = (account, symbol, row.get("side"))
            if key not in out:
                out[key] = row
    return out


async def _model_resolve_entry_map(rows: list, opt_candidates: dict, ref) -> dict:
    """Batch-fetch the same-session entry-baseline tier for every option
    candidate that FAILS the prior-session `daily_book` settlement-
    baseline gate (`_model_leg_has_resolved_baseline`) — i.e. a leg
    opened/added-to THIS trading session, which has nothing in
    `daily_book` to calibrate against yet. Scoped to *ref*'s own trading
    SESSION (`expiry_freeze.session_date_of(ref)`, never wall-clock
    `date.today()`) so the closed-hours snapshot path (serving e.g.
    Friday's frozen batch on a Saturday request) looks up Friday's own
    session, not Saturday's empty one. Returns `{}` (never raises) when
    nothing needs this tier or the fetch fails."""
    needs_entry = [i for i in opt_candidates if not _model_leg_has_resolved_baseline(rows[i])]
    if not needs_entry:
        return {}
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.algo.entry_baseline import fetch_entry_baseline_rows
    from backend.api.database import async_session

    session_date = session_date_of(ref)
    keys = {
        (str(rows[i].account or ""), rows[i].tradingsymbol, session_date)
        for i in needs_entry
    }
    try:
        async with async_session() as session:
            raw = await fetch_entry_baseline_rows(session, keys)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] entry-baseline fetch failed: {exc}")
        return {}
    return _model_flatten_entry_rows(raw)


def _model_price_futures_leg(r) -> "float | None":
    """One futures leg's model Day P&L. A future has no implied-vol
    component — its "model" move under this feature's own framing
    (isolate pure spot+time-decay from vol noise) IS its own raw price
    move, since a future's basis to spot is assumed constant. Computed
    directly from the row's OWN already-correctly-anchored `prev_close`
    (`_override_stale_close_from_snapshot` on the live path; the stored
    frozen `daily_book.prev_close` column on the closed-hours snapshot
    path — see `build_row_from_snapshot_raw`) and `last_price` — no
    cross-row lookup, no DB call.

    Reuses `grammar._theo_reprice_fut_leg` VERBATIM (`qty × (S_now −
    S_base)`) with `S_base=prev_close`, `S_now=last_price` — the per-ROW
    analogue of the SEPARATE loss-guard feature's per-UNDERLYING formula,
    which uses a root-level spot_prices proxy instead. Using the row's
    own LTP/prev_close here is MORE precise for a single leg (no
    cross-contamination from a different-month future sharing the same
    root) and is algebraically identical to the standard futures Day P&L
    formula `(ltp − prev_close) × qty` — there is no separate "model
    vs actual" distinction for a linear instrument.

    Returns `None` (never 0) when `prev_close` or `last_price` isn't yet
    resolved to a real positive price, or when `_model_leg_has_resolved_
    baseline(r)` says this row has no genuine prior-session baseline
    (see that function's own docstring — a position opened today must
    never be priced against yesterday's close)."""
    from backend.api.algo.grammar import _theo_reprice_fut_leg
    if not _model_leg_has_resolved_baseline(r):
        return None
    try:
        prev_close = float(r.prev_close or 0.0)
        last_price = float(r.last_price or 0.0)
    except (TypeError, ValueError):
        return None
    if prev_close <= 0 or last_price <= 0:
        return None
    return _theo_reprice_fut_leg({"qty": r.quantity, "S_base": prev_close}, last_price)


def _model_price_futures_leg_now(r) -> "float | None":
    """The raw per-unit `model_price` for ONE futures leg — `last_price`
    itself. See `PositionRow.model_price`'s own docstring: a future has
    no implied-vol component, so its "model" price IS its live traded
    price, with no separate Black-Scholes/Black-76 formula to apply.

    Deliberately NOT gated by `_model_leg_has_resolved_baseline(r)` —
    that gate exists purely for `model_day_pnl`'s DIFF against
    `prev_close`, which this raw current-price field has no need of at
    all. Available strictly MORE often than `model_day_pnl` as a direct
    consequence: a futures leg opened THIS session (no genuine prior-
    session baseline yet) still gets a valid `model_price` the instant
    `last_price` itself resolves to a real positive number.

    Returns `None` (never 0) when `last_price` isn't yet resolved."""
    try:
        last_price = float(r.last_price or 0.0)
    except (TypeError, ValueError):
        return None
    return last_price if last_price > 0 else None


def _model_leg_has_resolved_baseline(r) -> bool:
    """True when *r* has a GENUINE prior-session `daily_book` baseline —
    `prev_settlement_pnl is not None` (the same "has a real baseline"
    signal `_fetch_snapshot_close_map`/`_fetch_baseline_pnl_map` already
    produce for the EXISTING Day P&L) AND `not baseline_stale` (a
    snapshot-writer gap, per `PositionRow.baseline_stale`'s own
    docstring, is NOT a confirmed "no prior session" answer — it's a
    degradation, and must be treated the same as unavailable, not as a
    genuine new-position signal).

    Without this gate, a position OPENED TODAY would still carry a
    non-zero `prev_close` (the broker's own stale `close_price`, left
    untouched by `_override_stale_close_from_snapshot` when no
    `daily_book` row matches — see that function's own "do NOT clobber
    broker-supplied values" comment), and this feature would silently
    price it against a close that predates the position's own entry —
    exactly the "yesterday's close includes a move the book never held"
    bug the existing Day P&L formula already avoids via `prev_settlement_
    pnl`/`base_pnl=0` for a genuinely new position. This function makes
    this feature apply the IDENTICAL "has a real baseline" test."""
    return r.prev_settlement_pnl is not None and not r.baseline_stale


def _model_sibling_anchor_closes(rows: list, anchor_pairs_needed: set) -> dict:
    """Tier (a) of S_base resolution: the underlying's own anchor contract
    IS held as a sibling row in THIS SAME batch (e.g. a GOLD future held
    alongside GOLD options, or an equity holding alongside its own NFO
    option) — use THAT row's own already-correctly-anchored `prev_close`
    directly. Zero DB cost; checked before the DB-fallback tier below.

    Matched on `(exchange, tradingsymbol)` — the identical pair shape
    `_model_classify_rows` resolves for `anchor_pairs_needed` — never a
    bare symbol, so a cross-exchange symbol collision can't substitute
    the wrong instrument's close."""
    from backend.api.algo.grammar import _theo_leg_is_non_flat
    out: dict = {}
    if not anchor_pairs_needed:
        return out
    for r in rows:
        if not _theo_leg_is_non_flat({"quantity": r.quantity}):
            continue
        key = (str(r.exchange or "").upper(), r.tradingsymbol)
        if key not in anchor_pairs_needed or key in out:
            continue
        try:
            pc = float(r.prev_close or 0.0)
        except (TypeError, ValueError):
            continue
        if pc > 0:
            out[key] = pc
    return out


async def _model_fetch_unheld_anchor_baseline(pairs: set, cutoff, prior_trading_day) -> dict:
    """Tier (b)+(c) of S_base resolution, for anchor pairs with NO sibling
    row in the current batch (the underlying isn't itself held right now).
    Batched (one or two round trips total, never per-row) — same pattern
    as `_fetch_baseline_pnl_map`/`_fetch_snapshot_close_map` above.

    Deliberately NOT a reuse of `options.py:_close_from_db()` — that
    helper's tier 1 (`kind='holdings'`) is an unbounded "most recent known
    value" lookup with no session-boundary gate, so for an underlying that
    IS actively traded today (just not by this same account/batch) it
    could return TODAY's in-progress price as the "baseline", corrupting
    a model BASELINE which must be strictly the PRIOR session's
    close. Its tier 2 also filters to `exchange IN ('NSE', 'BSE')` only,
    so an MCX futures anchor could never resolve at all. Both tiers here
    are SESSION-BOUNDARY gated instead:
      (b) `daily_book`, `kind IN ('positions', 'holdings')`,
          `captured_at < cutoff` (the same settlement cutoff
          `_override_stale_close_from_snapshot` uses), narrowed to the
          row whose OWN session (`expiry_freeze.session_date_of
          (captured_at)`) is EXACTLY `prior_trading_day` (fixed
          2026-12-03, same defect class as tier (c) below — see that
          fix's own docstring) — covers an underlying that WAS held/
          snapshotted by some other account before the prior session's
          close.
      (c) `ohlcv_daily` close, `date == prior_trading_day` (EXACT match,
          fixed 2026-12-03 — see below) — covers a pure index (e.g.
          "NIFTY 50") or any anchor never held as a position/holding at
          all. Confirmed live coverage on dev for NIFTY 50 / NIFTY BANK /
          MCX bimonthly future contracts (GOLD/SILVER-cycle) at build
          time.

    *prior_trading_day* is the caller's own already-resolved
    `_model_prior_trading_day(ref)` result — the IDENTICAL "close before
    this session" day the σ-calibration `baseline_ts` anchor (built in
    `_enrich_model_day_pnl`) is derived from, reused here rather than a
    second, independently-reimplemented "prior day" rule.

    Fixed 2026-12-03 (confirmed live prod defect): tier (c) previously
    used `date < session_date` — "the MOST RECENT ohlcv_daily row before
    today", not "the row dated EXACTLY the real prior trading day".
    `ohlcv_daily` is populated only opportunistically, whenever a chart
    happens to be fetched for that symbol — never on a fixed daily
    schedule — so for an anchor with a gap in its chart-fetch history,
    `<` could silently pick a close from days (confirmed: one full day)
    before the real prior session, corrupting σ-calibration against a
    stale spot and materially distorting `model_price`/`model_day_pnl`
    for every option leg anchored to that contract. A row whose own
    `date` doesn't exactly equal `prior_trading_day` is now rejected —
    enforced BOTH in the SQL `WHERE` and again in Python against the
    returned `date` column, so a test (or a future loosening of the
    `WHERE` clause) can't silently reopen this gap. A miss on the exact
    date now means `None` for that one anchor (see caller) — the correct
    "unavailable, not stale" answer per this module's missing-vs-zero
    convention — never a silent substitute.

    Keyed by `(exchange, symbol)` throughout — never a bare symbol — same
    collision-avoidance reasoning as `_model_sibling_anchor_closes`.
    Returns {} (never raises) on any DB error so a baseline-resolution
    problem degrades to "skip these underlyings", never a 500 for the
    whole positions response.

    Fixed 2026-12-03 (tier b, twin of the tier (c) fix above): tier (b)
    previously accepted the single most-recent `daily_book` row with
    `captured_at < cutoff` with no check that row's OWN session actually
    IS `prior_trading_day` — an anchor whose most recent cross-account
    snapshot was a week old would have been served as "yesterday's
    close". `expiry_freeze.session_date_of(captured_at)` (the SAME
    helper `_model_prior_trading_day`/`_model_session_boundary_cutoff`
    already use for this exact "which trading session" question — never
    a second, independently-reimplemented rule) is now compared against
    `prior_trading_day`; a mismatch means `None` for that one anchor,
    same missing-vs-zero convention as tier (c)."""
    if not pairs:
        return {}
    from sqlalchemy import text as _sql_text
    from datetime import datetime as _dt, time as _time, timedelta as _timedelta
    from backend.api.database import async_session
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE as _ist_tz

    out: dict = {}
    exchs = [p[0] for p in pairs]
    syms = [p[1] for p in pairs]
    # The exact [lo, hi) window of prior_trading_day's own trading
    # session — `session_date_of(x) == prior_trading_day` holds exactly
    # when `lo <= x < hi` (same 08:00 IST session-boundary construction
    # `_model_session_boundary_cutoff` already uses). Pushed into the
    # SQL `WHERE`, not just the Python post-filter below: without this,
    # `DISTINCT ON ... ORDER BY captured_at DESC` picks the single
    # LATEST pre-cutoff row for a pair, and a row captured in a LATER
    # (but still pre-cutoff) session — e.g. a weekend re-enable refresh,
    # or an MCX row captured on an NSE holiday — would shadow a genuinely
    # valid row from `prior_trading_day`'s own session further back in
    # time, incorrectly yielding `None` for an anchor the old code
    # (and `ltp_base`'s own baseline) correctly resolved.
    lo = _dt.combine(prior_trading_day, _time(8, 0), tzinfo=_ist_tz)
    hi = lo + _timedelta(days=1)
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text("""
                SELECT DISTINCT ON (exchange, symbol) exchange, symbol, ltp, captured_at
                FROM daily_book
                WHERE kind IN ('positions', 'holdings')
                  AND ltp IS NOT NULL AND ltp > 0
                  AND captured_at >= :lo AND captured_at < :hi
                  AND captured_at < :cutoff
                  AND (UPPER(exchange), symbol) IN (
                      SELECT e, s FROM UNNEST(CAST(:exchs AS text[]), CAST(:syms AS text[])) AS t(e, s)
                  )
                ORDER BY exchange, symbol, captured_at DESC
            """).bindparams(cutoff=cutoff, lo=lo, hi=hi), {"exchs": exchs, "syms": syms})
            for exch, sym, ltp, captured_at_val in result.all():
                # Belt-and-suspenders, mirroring tier (c): re-check in
                # Python even though the SQL window above already
                # enforces it against a real DB — see this function's
                # own docstring for the staleness bug this closes.
                if session_date_of(captured_at_val) != prior_trading_day:
                    continue
                if ltp is not None and float(ltp) > 0:
                    out[(str(exch).upper(), str(sym))] = float(ltp)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] daily_book baseline-close query failed: {exc}")

    missing = pairs - out.keys()
    if not missing:
        return out
    exchs2 = [p[0] for p in missing]
    syms2 = [p[1] for p in missing]
    try:
        async with async_session() as session:
            result2 = await session.execute(_sql_text("""
                SELECT DISTINCT ON (exchange, symbol) exchange, symbol, close, date
                FROM ohlcv_daily
                WHERE date = :prior_trading_day
                  AND (UPPER(exchange), symbol) IN (
                      SELECT e, s FROM UNNEST(CAST(:exchs AS text[]), CAST(:syms AS text[])) AS t(e, s)
                  )
                ORDER BY exchange, symbol, date DESC
            """).bindparams(prior_trading_day=prior_trading_day), {"exchs": exchs2, "syms": syms2})
            for exch, sym, close, row_date in result2.all():
                # Belt-and-suspenders: reject any row whose own date isn't
                # EXACTLY prior_trading_day, even though the WHERE clause
                # above already enforces this against a real DB — see this
                # function's own docstring for the staleness bug this
                # double-enforcement closes.
                if row_date != prior_trading_day:
                    continue
                if close is not None and float(close) > 0:
                    out[(str(exch).upper(), str(sym))] = float(close)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] ohlcv_daily baseline-close query failed: {exc}")
    return out


def _model_price_option_leg(p: dict, S_base: float, ltp_base: float, qty: int,
                           is_mcx: bool, baseline_ts, S_now: float, now) -> "tuple[float | None, float | None]":
    """One option leg's model price + model Day P&L — calibrate σ at
    baseline, reprice "now", diff. REUSES the SEPARATE loss-guard
    feature's own pure calibration function VERBATIM, `agent_engine.
    _capture_opt_leg_baseline(p, S_base, ltp_base, qty, is_mcx,
    baseline_ts)`: same implied-vol bisection, same `agent_engine._theo_
    baseline_reconciles` sanity check (returns `None` on a non-
    reconciling calibration — e.g. an expiry-day/near-zero-time-value
    contract — exactly the guard the separate feature relies on), same
    returned baseline-dict shape. NO new Black-Scholes/Black-76 math is
    written here or anywhere in this redesign, and `grammar.py` itself is
    left COMPLETELY UNTOUCHED (2026-12-02 `model_price` addition) — this
    function calls the real-money `loss-positions-total` guard's own
    `grammar._theo_reprice_opt_leg` exactly as before.

    This function differs from that feature ONLY in what it feeds that
    calibration: durable `ltp_base`/`S_base` (this leg's own prior-session
    settlement close + its underlying's own prior-session close) and an
    approximate `baseline_ts` (see `_model_prior_trading_day`), instead of
    a live-tick-captured value frozen once in process memory. Reading
    `agent_engine._capture_opt_leg_baseline` does NOT read or mutate that
    module's `alert_state`/`_LIVE_THEO_DAILY_LOSS_CACHE` — it's a pure
    function of its explicit arguments.

    Returns `(model_price_now, model_day_pnl_delta)` — both `None`
    together on any calibration or reprice failure (an option leg's raw
    price has no existence apart from a resolved baseline; see
    `PositionRow.model_price`'s own docstring). `model_day_pnl_delta` is
    computed via `grammar._theo_reprice_opt_leg` VERBATIM (frozen σ,
    current spot, current time-to-expiry) — unchanged from before this
    field was added. `model_price_now` is extracted from the SAME
    calibrated baseline `b` with ZERO new math and ZERO changes to
    `grammar.py`: `_theo_reprice_opt_leg`'s own formula is `qty ×
    (price_now − ltp_base)`, so calling it again with `qty=1` and
    `ltp_base=0.0` collapses that formula to exactly `price_now`
    (`1 × (price_now − 0.0) == price_now` in IEEE arithmetic) — reusing
    the identical σ/spot/time-to-expiry inputs the delta call just used,
    so the two values can never disagree about whether this leg priced."""
    from backend.api.algo.agent_engine import _capture_opt_leg_baseline
    from backend.api.algo.grammar import _theo_reprice_opt_leg

    b = _capture_opt_leg_baseline(p, S_base, ltp_base, qty, is_mcx, baseline_ts)
    if b is None:
        return None, None
    delta = _theo_reprice_opt_leg(b, S_now, now)
    if delta is None:
        return None, None
    price_now = _theo_reprice_opt_leg({**b, "qty": 1, "ltp_base": 0.0}, S_now, now)
    return price_now, delta


def _model_session_boundary_cutoff(ref):
    """The 08:00 IST start of *ref*'s own trading SESSION — i.e. the
    exact boundary `_override_stale_close_from_snapshot`'s baseline
    queries anchor to, but parameterised by an arbitrary reference point
    instead of wall-clock now.

    Deliberately NOT a call to `exchange_clock.settlement_cutoff_for()`
    — that helper reads the wall clock internally (`_now_ist()`) with no
    `ref=`/override parameter, so it cannot be anchored to a frozen
    closed-hours snapshot's own `captured_at`. This inline equivalent
    (both NON-MCX and MCX default rows share the same 08:00 IST open per
    that helper's own docstring) is a deliberate simplification: it does
    not read a possible DB operator-override of the gate's open_time,
    acceptable because this cutoff only bounds a BASELINE lookup for a
    σ-calibration approximation, protected by `agent_engine._theo_
    baseline_reconciles`."""
    from backend.api.algo.expiry_freeze import session_date_of
    from datetime import datetime as _dt, time as _time
    return _dt.combine(session_date_of(ref), _time(8, 0), tzinfo=ref.tzinfo)


async def _model_resolve_option_s_base_map(
    rows: list, anchor_pairs_needed: set, ref, prior_trading_day,
) -> dict:
    """Resolve S_base for every needed anchor pair — tier (a) sibling row
    first (no DB), tier (b)/(c) DB fallback for whatever's left — both
    anchored to *ref*'s own trading session (never wall-clock now when
    *ref* is a closed-hours `anchor_ts`; see `_enrich_model_day_
    pnl`'s own `anchor_ts` docstring). Extracted to keep that function
    under the radon complexity gate.

    *prior_trading_day* — the caller's own already-resolved
    `_model_prior_trading_day(ref)` result, passed straight through to
    tier (c)'s exact-date match (`_model_fetch_unheld_anchor_baseline`).
    Threaded in from the caller (fixed 2026-12-03) rather than this
    function deriving its own `session_date_of(ref)` value, so S_base's
    own resolved date and the σ-calibration `baseline_ts` anchor built
    from the SAME `prior_trading_day` in `_enrich_model_day_pnl` can
    never independently disagree about which prior session is meant."""
    sibling_close = _model_sibling_anchor_closes(rows, anchor_pairs_needed)
    missing = anchor_pairs_needed - sibling_close.keys()
    db_close: dict = {}
    if missing:
        cutoff = _model_session_boundary_cutoff(ref)
        db_close = await _model_fetch_unheld_anchor_baseline(
            missing, cutoff, prior_trading_day,
        )
    return {**db_close, **sibling_close}


def _model_resolve_leg_baseline_inputs(
    r, anchor_exch: str, anchor_sym: str, S_base_map: dict, baseline_ts, entry_map: "dict | None",
) -> "tuple[float, float, object] | None":
    """`(S_base, ltp_base, baseline_ts)` for one option leg — the
    prior-session `daily_book` settlement tier when resolved, else the
    SAME-SESSION entry-baseline tier (`entry_baseline.py` — a real fill
    captured earlier today) when available, else `None`. Extracted from
    `_model_price_one_option_candidate` purely to keep that function
    under the radon complexity gate.

    The entry-baseline tier is read-time-selected: *entry_map* is keyed
    `(account, tradingsymbol, side)` where `side` is the row's own
    CURRENT qty sign (`"BUY"` if long, `"SELL"` if short) — see
    `entry_baseline.fetch_entry_baseline_rows()`'s own docstring and
    `backend.api.models.FoEntryBaseline`'s for why this one rule
    correctly excludes a same-day reducing/closing fill (its side is
    opposite the resulting position's sign) with no extra bookkeeping,
    even though that table now also carries rows for every closing fill
    (captured for the payoff-clip consumer's own needs)."""
    if _model_leg_has_resolved_baseline(r):
        S_base = S_base_map.get((anchor_exch, anchor_sym))
        if S_base is None or S_base <= 0:
            return None
        try:
            ltp_base = float(r.prev_close or 0.0)
        except (TypeError, ValueError):
            return None
        if ltp_base <= 0:
            return None
        return S_base, ltp_base, baseline_ts

    if not entry_map:
        return None
    side = "BUY" if (r.quantity or 0) > 0 else "SELL"
    entry = entry_map.get((str(r.account or ""), r.tradingsymbol, side))
    if entry is None:
        return None
    S_base = entry.get("underlying_price")
    ltp_base = entry.get("fill_price")
    if S_base is None or S_base <= 0 or ltp_base is None or ltp_base <= 0:
        return None
    return float(S_base), float(ltp_base), entry.get("filled_at")


def _model_price_one_option_candidate(r, p: dict, anchor_exch: str, anchor_sym: str,
                                     S_base_map: dict, baseline_ts, now,
                                     entry_map: "dict | None" = None) -> "tuple[float | None, float | None]":
    """One option candidate's gating + pricing — extracted from
    `_enrich_model_day_pnl`'s per-leg loop to keep that function
    under the radon complexity gate. Returns `(model_price_now,
    model_day_pnl_delta)` — both `None` together on any gate,
    calibration, or reprice failure, same "skip, never fabricate"
    convention every other helper in this family uses.

    Baseline resolution (daily_book settlement tier, else same-session
    entry-baseline tier) is delegated to
    `_model_resolve_leg_baseline_inputs()` — see that function's own
    docstring. Both values are then delegated to `_model_price_option_leg`
    (unchanged signature) — one σ calibration per leg, `grammar.py`
    itself left completely untouched. See that function's own docstring
    for how `model_price`/`model_day_pnl` are derived from the identical
    baseline so they can never independently disagree about whether a
    leg priced (and why an OPTION leg's raw price has no existence apart
    from a resolved baseline at all, unlike a futures leg's —
    `PositionRow.model_price`'s own docstring)."""
    from backend.api.algo.derivatives import is_mcx_underlying
    resolved = _model_resolve_leg_baseline_inputs(r, anchor_exch, anchor_sym, S_base_map, baseline_ts, entry_map)
    if resolved is None:
        return None, None
    S_base, ltp_base, baseline_ts_eff = resolved
    S_now = getattr(r, "underlying_ltp", None)
    if not S_now or S_now <= 0:
        return None, None
    is_mcx = is_mcx_underlying(p.get("root") or "")
    try:
        return _model_price_option_leg(
            p, S_base, ltp_base, r.quantity, is_mcx, baseline_ts_eff, float(S_now), now,
        )
    except Exception as exc:
        logger.debug(f"[MODEL-DAY-PNL] option reprice failed for {r.tradingsymbol}: {exc}")
        return None, None


async def _enrich_model_day_pnl(rows: list, *, anchor_ts=None) -> None:
    """In-place: stamp `model_day_pnl` AND `model_price` on every non-flat
    F&O position row, computed FRESH on every call from durable data only —
    no process-memory cache, no dependency on any live background tick
    having ever run this session. See the module-comment block above this
    function for the full rationale (2026-12-01 redesign of the HTTP
    display path; the SEPARATE `loss-positions-total` loss-guard feature
    in `agent_engine.py`/`grammar.py` is untouched).

    Called directly (awaited, NOT wrapped in `asyncio.to_thread`) right
    after `_enrich_position_greeks` at both call sites (`_fetch()` — live
    path; the closed-hours snapshot branch of `_resolve_positions_source`)
    — unlike that sync function, this one does its own async DB reads, so
    it can't run inside a worker thread with no event loop.

    `anchor_ts` — the trading SESSION every row's baseline resolution is
    anchored to. `None` (the live-path default) means "today, right
    now" — wall-clock `now` doubles as both the baseline anchor AND the
    repricing "now". On the CLOSED-HOURS snapshot path this MUST instead
    be the displayed batch's own `captured_at` (e.g. Friday ~15:30 when a
    Saturday request serves Friday's frozen snapshot) — never wall-clock
    "today". Concretely, on a weekend: `row.prev_close` (`ltp_base`) is
    ALREADY Friday-session's own baseline (Thursday's close, frozen at
    write time); if S_base/`baseline_ts` were instead resolved against
    wall-clock Saturday, they would resolve to FRIDAY's close (one
    session too late) — σ would calibrate `black(S_fri, T_fri, σ) ==
    ltp_thu`, collapsing the reprice to pure weekend theta decay with
    Friday's REAL spot move silently discarded. Passing `anchor_ts=
    captured_at` fixes `S_base`/`baseline_ts` resolution to Friday's OWN
    session (i.e. the close BEFORE Friday — Thursday), matching
    `ltp_base` exactly.

    `S_now`/T_now (the repricing-"now" side) deliberately stay anchored
    to REAL wall-clock `now` regardless of `anchor_ts` — same convention
    the derivatives Payoff chart's own `days_to_expiry()` calls use
    (never pass `ref=`), the operator's own named precedent for this
    redesign. Consequence, by design, not a defect: during a closed
    weekend this field keeps decaying by theta from the snapshot's own
    session onward even though the regular Day P&L (`PositionsSummaryRow`
    etc.) stays frozen — flagged in this change's own final report for
    an explicit operator decision if that divergence is undesired.

    Pipeline:
      1. `_model_classify_rows` — pure Pass-1 classification (futures vs.
         option candidates, which underlying-anchor closes are needed).
      2. Futures legs: `model_price` is stamped from `_model_price_
         futures_leg_now` (= `last_price`, no baseline needed at all —
         see that function's own docstring), and `model_day_pnl` from
         `_model_price_futures_leg` (unchanged, still gated on `_model_
         leg_has_resolved_baseline`). These two are DELIBERATELY gated
         differently — `model_price` is available strictly MORE often.
      3. One shared `prior_trading_day` resolved ONCE
         (`_model_prior_trading_day(ref)`) — reused for BOTH step 4's
         tier (c) exact-date match AND step 5's approximate `baseline_ts`
         (`datetime.combine(prior_trading_day, time(15, 30))`), so S_base's
         own resolved date and the σ-calibration time anchor can never
         independently disagree about which prior session is meant
         (fixed 2026-12-03 — see `_model_fetch_unheld_anchor_baseline`'s
         own docstring for the staleness bug this closes).
      4. Option-candidate underlyings' baseline close (S_base) resolved,
         anchored to `ref = anchor_ts or now`: tier (a) sibling row in
         this batch (`_model_sibling_anchor_closes`, no DB — a sibling
         row's own `prev_close` is ALREADY anchored to the same session
         by construction), else tier (b)/(c) DB fallback (`_model_fetch_
         unheld_anchor_baseline`, ONE batched round trip per tier, never
         per-row), tier (b) bounded by `_model_session_boundary_cutoff(ref)`,
         tier (c) bounded by the exact `prior_trading_day` from step 3.
      5. Each option leg priced via `_model_price_one_option_candidate`,
         gated on `_model_leg_has_resolved_baseline` (same new-position
         guard as futures) — returns `(model_price, model_day_pnl)`
         TOGETHER from the SAME σ calibration (an option leg's raw price
         has no existence apart from a resolved baseline, unlike a
         futures leg's — see `PositionRow.model_price`'s own docstring),
         reusing `row.underlying_ltp` (already stamped by `_enrich_
         position_greeks` moments earlier) as S_now — no second broker
         quote call — and real wall-clock `now` for T_now.

    A leg that can't be priced (no resolved baseline, missing S_base,
    calibration failure, reprice failure) is simply left at the schema
    default `None` for whichever field(s) couldn't resolve — never a
    fabricated 0. Any unexpected exception at the top level is caught and
    logged; these fields are additive and must never 500 (or blank) the
    whole positions response."""
    if not rows:
        return
    try:
        from backend.shared.helpers.date_time_utils import timestamp_indian, INDIAN_TIMEZONE
        from datetime import datetime as _dt, time as _time

        now = timestamp_indian()
        # `anchor_ts` (when supplied) is `PositionsResponse.as_of`,
        # documented as an ISO-8601 UTC timestamp — `.astimezone(IST)`
        # normalises it (and `now`, a harmless no-op since it's already
        # IST) BEFORE any session-date/cutoff derivation below. Without
        # this, `session_date_of()`/`_model_session_boundary_cutoff()`
        # would compute against the WRONG calendar day/hour for a UTC
        # timestamp (e.g. Friday 15:30 IST arrives as 10:00 UTC — a bare
        # `.replace(hour=8)` on that UTC value would land on 08:00 UTC =
        # 13:30 IST, not 08:00 IST), reopening the exact mis-anchoring bug
        # `anchor_ts` exists to fix.
        ref = (anchor_ts or now).astimezone(INDIAN_TIMEZONE)
        fut_idx, opt_candidates, anchor_pairs_needed = _model_classify_rows(rows)

        for i in fut_idx:
            price_now = _model_price_futures_leg_now(rows[i])
            if price_now is not None:
                rows[i].model_price = price_now
            delta = _model_price_futures_leg(rows[i])
            if delta is not None:
                rows[i].model_day_pnl = delta

        if not opt_candidates:
            return

        # Resolved ONCE and reused for BOTH the tier (c) exact-date match
        # inside `_model_resolve_option_s_base_map` AND `baseline_ts`
        # below — never two independent calls that could disagree about
        # which prior session is meant (fixed 2026-12-03).
        prior_day = await _model_prior_trading_day(ref)

        S_base_map = await _model_resolve_option_s_base_map(
            rows, anchor_pairs_needed, ref, prior_day,
        )
        # Same-session entry-baseline tier (2026-12-03 addition) — a leg
        # with NO daily_book settlement baseline (opened/added-to THIS
        # session) still prices via a real fill captured earlier today.
        # Fetched regardless of whether S_base_map resolved anything —
        # the two tiers cover DIFFERENT legs (settlement-baseline legs
        # vs. same-session legs), so one being present/absent says
        # nothing about the other.
        entry_map = await _model_resolve_entry_map(rows, opt_candidates, ref)
        # Fixed 2026-12-03 — the blanket `if not S_base_map: return`
        # used to skip the WHOLE per-leg loop (including this new tier)
        # on a book where every leg opened today (no daily_book baseline
        # for ANY of them, so S_base_map is legitimately empty even
        # though entry_map may have everything needed).
        if not S_base_map and not entry_map:
            return

        baseline_ts = _dt.combine(prior_day, _time(15, 30), tzinfo=ref.tzinfo)

        for i, (p, anchor_exch, anchor_sym) in opt_candidates.items():
            price_now, delta = _model_price_one_option_candidate(
                rows[i], p, anchor_exch, anchor_sym, S_base_map, baseline_ts, now, entry_map,
            )
            if price_now is not None:
                rows[i].model_price = price_now
            if delta is not None:
                rows[i].model_day_pnl = delta
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] per-row enrichment failed: {exc}")


async def _resolve_positions_source(
    request: Request,
    fresh: bool,
    skip_ltp: bool,
) -> PositionsResponse:
    """Resolve whether to serve a DB snapshot or a live broker fetch.

    Encapsulates the closed_hours_or_broker gate, ?fresh=1 cache invalidation,
    ?skip_ltp=1 bypass, and the first-deploy fallback (snapshot returns None).
    Returns a PositionsResponse — caller applies scope/mask afterwards.
    """
    async def _snapshot_fn() -> PositionsResponse:
        snap = await _positions_snapshot()
        if snap is None:
            return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())
        return snap

    async def _broker_fn() -> PositionsResponse:
        if fresh:
            invalidate("positions")
            try:
                from backend.brokers.broker_apis import (
                    _raw_cache_invalidate, dhan_next_poll_clear,
                    _use_conn_service,
                )
                _raw_cache_invalidate("positions")
                # Reset the Dhan interval gate so ?fresh=1 bypasses
                # cold/warm cadence and always hits the broker.
                # Under conn-service the _dhan_next_poll dict lives in
                # conn_service's process — proxy the reset over UDS.
                if _use_conn_service():
                    from backend.brokers.client.api import dhan_poll_reset_remote
                    await dhan_poll_reset_remote()
                else:
                    dhan_next_poll_clear()
            except Exception:
                pass

        # Collapse the stacked caches (perf fix 2026-10-02). PEEK at
        # broker_apis's own raw-frame cache — a plain dict .get(), no
        # network/thread hop, and critically NOT a call into the
        # public fetch_positions() wrapper, which resets its
        # _positions_ssot_refresh_at TTL clock on EVERY successful
        # call (cache-hit or not) — calling that wrapper once per poll
        # would starve its own periodic auto-refresh for every OTHER
        # consumer (NAV, background tasks, algo.expiry, sim) that
        # shares it, since the "due for refresh" window would never
        # elapse. The peeked object is compared BY IDENTITY against
        # the frame this route's cached PositionsResponse was last
        # built from (_route_cache_built_from — object identity, not
        # a timestamp, because _raw_cache_invalidate("positions")
        # clears broker_apis's cached object without ever touching
        # that timestamp). A mismatch means broker_apis already holds
        # a newer (or invalidated/absent) frame than the one backing
        # this route's cached response — e.g. its own TTL fired, a
        # postback called _raw_cache_invalidate, or an explicit
        # force_refresh=True ran — so the route cache is provably
        # stale and must be rebuilt now via the real fetch inside
        # _fetch_scoped, instead of being served for up to another
        # full ttl_seconds=_TTL window on top of that staleness.
        global _route_cache_built_from
        _raw_peek = broker_apis._fetch_positions_cached._result_cache.get("positions")
        if _raw_peek is not _route_cache_built_from:
            invalidate("positions")

        # get_or_fetch() calls `fetcher()` with no args and checks
        # asyncio.iscoroutinefunction(fetcher) to decide whether to await
        # it directly or offload to a thread — a plain lambda wrapping
        # _fetch(...) would fail that check (it's a sync callable
        # returning a coroutine object) and get sent through
        # asyncio.to_thread, caching the un-awaited coroutine itself as
        # the "result". Must be a real `async def` closure.
        async def _fetch_scoped() -> PositionsResponse:
            resp = await _fetch(force_refresh=fresh)
            global _route_cache_built_from
            _route_cache_built_from = broker_apis._fetch_positions_cached._result_cache.get("positions")
            return resp

        return await get_or_fetch("positions", _fetch_scoped, ttl_seconds=_TTL)

    # ?skip_ltp=1 — RefreshButton's both-closed click. Runs the
    # normal broker path so metadata (qty / avg_cost / product /
    # intraday split) refreshes; the row-level overlay tags every
    # closed-exchange row as price_source='snapshot_*' and freezes
    # its last_price to the daily_book close_settled value.
    #
    # Guard: skip_ltp only bypasses the snapshot gate when the market
    # is actually open. Off-market, the broker may return an empty
    # positions frame (post-settlement clearing) which would blank
    # pulsePositionsStore. ?fresh=1 always bypasses (operator-explicit
    # refresh); ?skip_ltp=1 requires market to be open.
    if fresh:
        return await _broker_fn()
    import asyncio as _asyncio
    mkt_open = await _asyncio.to_thread(_any_segment_open)
    if skip_ltp and mkt_open:
        return await _broker_fn()

    resp, source = await closed_hours_or_broker(
        exchange="NSE",
        snapshot_fn=_snapshot_fn,
        broker_fn=_broker_fn,
        fallback_to_snapshot_on_broker_error=True,
        route_key="positions",
    )
    # When market is closed and the DB has a genuine snapshot (as_of
    # is set), return it directly — scope/mask applied by caller.
    if source not in ("live", "stale-live") and getattr(resp, "as_of", None):
        logger.debug(
            f"positions: market closed ({source}) — serving daily_book snapshot"
        )
        await _asyncio.to_thread(_enrich_position_greeks, resp.rows)   # stamp underlying_ltp on snapshot rows
        # Per-row model Day P&L — closed-hours path too. `anchor_ts`
        # MUST be the displayed batch's own session (`resp.as_of`), never
        # wall-clock now — see `_enrich_model_day_pnl`'s own
        # `anchor_ts` docstring for the Saturday-serving-Friday's-snapshot
        # mismatch this avoids.
        _model_anchor_ts = None
        if resp.as_of:
            try:
                from datetime import datetime as _model_dt
                _model_anchor_ts = _model_dt.fromisoformat(resp.as_of)
            except (TypeError, ValueError) as _model_exc:
                logger.warning(
                    f"[MODEL-DAY-PNL] couldn't parse snapshot as_of={resp.as_of!r}: {_model_exc}"
                )
        await _enrich_model_day_pnl(resp.rows, anchor_ts=_model_anchor_ts)
        return resp
    # Market is open or stale-live — resp is already the broker response.
    if source in ("live", "stale-live"):
        return resp
    # Market closed but no snapshot yet (first deploy) — fall back live.
    return await _broker_fn()


class PositionsController(Controller):
    path = "/api/positions"

    @get("/")
    async def get_positions(
        self,
        request: Request,
        fresh: bool = False,
        mode: Optional[str] = None,
        skip_ltp: bool = False,
    ) -> PositionsResponse:
        """Return positions.

        ?mode=paper — synthesized paper rows only (from filled AlgoOrder rows)
        ?mode=live  — broker-fetched rows only (current default behaviour)
        ?mode=both  — union of live + paper; each row carries a `mode` field
        ?skip_ltp=1 — force daily_book snapshot path even when a segment is
                     open (RefreshButton uses this during both-markets-closed
                     click so cash/margins refresh without a broker LTP fetch).
        (no param)  — same as 'live' for backward compatibility
        """
        # ── Paper-only fast path ─────────────────────────────────────────────
        if mode == "paper":
            try:
                resp = await _build_paper_positions_response()
                return await apply_scope_and_mask(resp, request)
            except Exception as e:
                logger.error(f"Paper positions API error: {e}")
                raise HTTPException(status_code=500, detail=str(e))

        try:
            resp = await _resolve_positions_source(request, fresh, skip_ltp)

            # ── mode=both — merge paper rows into the live response ─────────
            # Paper rows tagged mode='paper'; live rows default mode='live'.
            # Summary is recomputed over the combined set so totals are correct.
            if mode == "both":
                paper_resp = await _build_paper_positions_response()
                resp = merge_paper_into_live(resp, paper_resp)

            # Horizontal scoping + masking.
            # MUST run BEFORE masking — once accounts are masked to `ZG####`
            # the trader's assigned-account match can't run.
            # CRITICAL: apply_scope_and_mask uses msgspec.structs.replace so
            # the cached object reference is never mutated in place.
            return await apply_scope_and_mask(resp, request)
        except Exception as e:
            logger.error(f"Positions API error: {e}")
            if _is_broker_outage(e):
                raise HTTPException(
                    status_code=503,
                    detail="Broker (Kite) is temporarily unavailable. Try again shortly.",
                )
            raise HTTPException(status_code=500, detail=str(e))

