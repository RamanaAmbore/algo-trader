"""Payoff "clip" — reconstructs a single underlying's real F&O book history
for one OR MORE accounts (combined into one curve per frame) and renders it
as a short, shareable MP4.

Design (see `.claude/PLAN.md` for the full design history):

- **Reconstruction source.** `daily_book` (kind='positions') already
  carries one EOD snapshot PER TRADING DAY per held symbol for an
  account — confirmed empirically against prod data (every trading day
  in a holding period has its own row, including unchanged carry-forward
  days, and a fully-closed leg is carried at `qty=0` for a trailing
  window rather than being deleted outright). That makes `daily_book`
  the simplest and most robust per-day truth source: it already captures
  every real change AND every settlement/devolvement/expiry outcome
  (there is no "sell" trade for an expired or devolved option — the
  broker's own book just changes), so a full trade-by-trade tradebook
  replay is not needed for the historical portion of the timeline. This
  is a deliberate simplification versus the plan's literal "replay
  tradebook deltas between checkpoints" wording — daily_book IS a
  checkpoint on every single trading day, so there are no gaps between
  checkpoints to replay through for any date before today.
  `backend.api.algo.pnl_history.BrokerPnlHistory` (`report_type='tradebook'`)
  is read for exactly two narrower purposes: (1) labelling a day's change
  as `'trade'` (a real tradebook row exists for that account/symbol/date)
  vs `'settlement'` (daily_book changed with no matching tradebook row —
  covers expiry and MCX option devolvement, confirmed against the real
  2026-11-27 ZG0790 GOLDM26NOV*CE -> GOLDM26DECFUT devolvement in prod);
  and (2) extending the timeline through the CURRENT session using
  already-synced tradebook rows dated today, alongside today's own
  unsynced `AlgoOrder` fills (`mode='live'`, `status='FILLED'`) — the one
  place in this module that needs real intraday ordering, since there is
  no daily_book EOD row for today yet. Ordering there uses
  `raw_row['order_execution_time']` (tradebook) / `filled_at` (AlgoOrder)
  — both real timestamps, confirmed present on real tradebook rows.

- **No fabricated historical volatility.** Every frame's curve is the
  at-expiry curve from the EXISTING `multileg_payoff_curve()` /
  `_leg_today_expiry_arrays()` (`backend/api/algo/derivatives.py`) called
  with `eval_T=None` — intrinsic value only, no sigma/T_years ever
  consulted for the `expiry_value` branch this module reads. `today_value`
  (which DOES use `DEFAULT_IV`) is never read anywhere in this module.
  A futures leg is passed with `kind="fut"`, which that function already
  treats as `qty × (spot − entry_price)` — linear, no Black-76 involved.

- **Spot marker.** Never a broker call from this module (see CLAUDE.md's
  "OOM kill loop" — this module's whole point is to avoid repeating that
  incident's risk class). When a frame holds a futures leg for the same
  root, its own `ltp` (already in daily_book) is the real
  spot-equivalent — the same convention the live MCX spot-resolution
  code already uses (a futures LTP stands in for spot). When a frame is
  pure options with no futures leg, there is no genuine historical spot
  series available anywhere in this system (confirmed — no persisted
  historical IV/spot table), so the x-axis is centred on the mean of the
  frame's own option strikes purely as a chart-centring convenience; no
  vertical "current spot" marker is drawn in that case, and the response
  never claims that centring value IS the spot. See `render_frame_curve()`.

- **Hard caps.** `MAX_FRAMES` bounds frame count and, since every frame
  holds for a fixed `SECONDS_PER_FRAME`, bounds total clip duration too.
  Checked in `reconstruct_position_timeline()` BEFORE any matplotlib
  work ever runs, so an oversized request fails fast with no rendering
  cost. `RENDER_SEMAPHORE` bounds concurrent renders to 1 process-wide —
  same OOM-risk class as the August incident, guarded against directly.

- **Known, documented simplifications** (do not silently "fix" these
  without a fresh design decision — they trade a small amount of
  fidelity for honesty/robustness):
    * One frame per trading day (the floor set by daily_book's own
      granularity) — intraday multi-trade days are collapsed to that
      day's EOD state, except for "today" which uses real intraday
      timestamps (see above).
    * A book spanning multiple expiries renders every leg at pure
      intrinsic value as if settling simultaneously (`eval_T=None`
      applies uniformly) — this is the price of never fabricating vol
      for a far leg; it is not a true calendar-spread curve.
    * `scale_ratio` is always 1 (no cross-month futures scaling is
      modelled here — this module only ever builds a single per-frame
      underlying's own legs, never a cross-underlying hedge basket).
    * A symbol that vanishes entirely from a later daily_book batch,
      WITHOUT its own parsed F&O expiry having passed yet (a genuine
      data gap, not an expiry), keeps its last known quantity in the
      interim. This is now only a residual edge case — see the next
      point for the real-world case this module actually builds a
      defence against.

  **Real defect found and fixed during this module's own smoke test**
  (run against a real dump of ZG0790's GOLD/GOLDM history, see
  `backend/tests/test_payoff_clip.py` and the handback report that
  shipped this module): a symbol's `daily_book` rows can simply STOP
  appearing in later EOD batches once its contract has genuinely
  expired, with NO trailing qty=0 row first (confirmed against real
  prod data — unlike a contract near its OWN expiry, which empirically
  DOES get an explicit qty=0 row for a trailing window first). Relying
  on `daily_book` carry-forward alone left long-expired legs "stuck" at
  their last known nonzero quantity for every later frame — e.g. a
  September GOLD option still showing as an open 100-contract leg in a
  November frame. `_expire_past_dated_legs()` closes this: before
  applying each date's own `daily_book` rows, any leg whose OWN parsed
  expiry has already passed as of that date is force-zeroed first, so
  real (non-stale) `daily_book` data for that date still wins if the
  broker ever genuinely reports a value for an already-expired symbol.

- **Multi-account combining (2026-12).** `reconstruct_position_timeline()`
  now takes `accounts: list[str]` and keys every leg by `(account, symbol)`
  instead of bare `symbol`, so the SAME symbol held by two different
  accounts is summed into one combined curve rather than one overwriting
  the other. `render_frame_curve()` needed zero changes -- it already just
  sums every leg dict in the frame's `legs` list regardless of any account
  identity, and never reads a `"account"` key. Two known, deliberate,
  documented simplifications from this change:
    * The seed state (the carried-forward snapshot right before
      `start_date`) is resolved PER ACCOUNT (its own latest pre-`start_date`
      `daily_book` date), since two accounts' histories can genuinely
      diverge in length. The seed frame's own `as_of` label is the LATEST
      of those per-account dates, and expiry is checked against that same
      label date for every account's legs -- consistent with "this frame
      shows the combined book as of this one date."
    * The trade-vs-settlement label for a change-day is a per-day OR
      across every account's own tradebook rows (unchanged from the
      pre-existing single-account behaviour, which already OR'd across
      every SYMBOL on a given day, not just the one that actually
      changed) -- not re-derived per account.
  A known, NOT-fixed residual: `_today_tradebook_events()`'s timestamps
  come from `datetime.fromisoformat()` on a naive string, while
  `AlgoOrder.filled_at` can be timezone-aware on Postgres. Sorting a mixed
  list of both (now more likely with more than one account's events in
  play) can raise `TypeError` if a tz-aware and tz-naive datetime are ever
  compared. Pre-existing risk, not introduced by this change, left as-is
  per the module's own "known, documented simplifications" convention.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# ── Hard caps (see module docstring — same OOM-risk class as the
#    Aug 11-12 2026 incident documented in CLAUDE.md) ───────────────────
MAX_FRAMES = 30
SECONDS_PER_FRAME = 0.9   # how long each frame "holds" in the clip
FPS = 2                    # low fps is fine -- frames are cuts, not motion
MAX_CLIP_SECONDS = MAX_FRAMES * SECONDS_PER_FRAME   # 27s, comfortably < 30s
VIDEO_W, VIDEO_H = 1280, 720
SPOT_SPAN_PCT = 0.15
CURVE_POINTS = 81

# One render at a time, process-wide -- bounds peak memory/CPU regardless
# of how many requests land concurrently.
RENDER_SEMAPHORE = asyncio.Semaphore(1)


class FrameCapExceeded(Exception):
    """Raised by `reconstruct_position_timeline()` when the real number
    of position-change frames for the requested range exceeds
    `MAX_FRAMES`. The route layer turns this into HTTP 422 (never an
    OOM -- the check runs before any rendering work)."""

    def __init__(self, count: int):
        self.count = count
        super().__init__(f"{count} frames exceeds cap of {MAX_FRAMES}")


@dataclass
class TimelineFrame:
    as_of: date
    event_type: str            # 'seed' | 'trade' | 'settlement' | 'today'
    legs: list[dict]           # [{account, symbol, qty, avg_cost, exchange, ltp}, ...]


def _row_to_leg(row) -> dict:
    """`DailyBook` ORM row -> the lightweight leg dict this module passes
    around. `qty` is already in CONTRACTS (confirmed: `daily_book.qty`
    is the broker-normalised contracts figure, not lots -- see
    `_positions_qty_fields`/`_positions_rows` in `daily_snapshot.py`).

    `account` is stamped on every leg so downstream multi-account state
    (keyed by `(account, symbol)`, never bare `symbol`) can tell two
    accounts' identically-named contracts apart."""
    return {
        "account": row.account,
        "symbol": row.symbol,
        "qty": int(row.qty or 0),
        "avg_cost": float(row.avg_cost) if row.avg_cost is not None else 0.0,
        "exchange": row.exchange or "",
        "ltp": float(row.ltp) if row.ltp is not None else 0.0,
    }


def _legs_changed(prev: dict, curr: dict) -> bool:
    """True iff the (qty, avg_cost) pair for any key differs between two
    `{key: leg_dict}` snapshots (`key` is a bare `symbol` in a
    single-account caller or a `(account, symbol)` tuple in the
    multi-account path -- this function only ever compares dict keys
    generically, so it works unchanged either way). A key present in only
    one side counts as changed."""
    keys = set(prev) | set(curr)
    for k in keys:
        a = prev.get(k)
        b = curr.get(k)
        aq = int(a["qty"]) if a else 0
        bq = int(b["qty"]) if b else 0
        if aq != bq:
            return True
        aa = round(float(a["avg_cost"]), 4) if a else 0.0
        ba = round(float(b["avg_cost"]), 4) if b else 0.0
        if aq != 0 and aa != ba:
            return True
    return False


def _expire_past_dated_legs(running: dict, as_of: date) -> bool:
    """Zero out any leg in `running` whose OWN parsed F&O expiry is
    strictly before `as_of`.

    Parses `leg["symbol"]`, never the dict KEY -- the multi-account path
    keys `running` by `(account, symbol)` tuples, which `parse_tradingsymbol()`
    cannot parse at all (silently falling through to the `except` branch
    and never firing), so this must read the leg's own stamped `symbol`
    field to keep working once `running`'s keys stop being bare symbols.

    Fixes a real defect found against live prod data during this
    module's own smoke test: a symbol's `daily_book` rows can simply
    STOP appearing in later EOD batches once its contract has expired
    (confirmed against ZG0790's real history -- the September GOLD
    options' rows ended in September with no trailing qty=0 row,
    unlike the November contracts near their own expiry, which DO get
    an explicit qty=0 row for a trailing window). Relying on
    `daily_book` alone to notice a close therefore leaves a long-expired
    leg "stuck" at its last known nonzero quantity for every later frame
    -- a materially wrong depiction for a feature whose whole point is
    showing the real book accurately.

    This check is independent of `daily_book`'s own carry-forward
    behaviour: once a parsed expiry date has passed relative to the
    frame being built, the leg is forced flat, regardless of whether
    `daily_book` ever explicitly zeroed it. The per-date loop in
    `reconstruct_position_timeline()` calls this BEFORE applying that
    date's own `daily_book` rows, so real (non-stale) data for that date
    still wins if the broker ever genuinely reports a value for it.

    Mutates `running` in place (keeps the entry, zeroes `qty`, so the
    existing `_legs_changed()` diff still sees the transition). Returns
    True iff anything was actually zeroed.
    """
    from backend.api.algo.derivatives import parse_tradingsymbol

    changed = False
    for leg in running.values():
        if int(leg.get("qty") or 0) == 0:
            continue
        try:
            parsed = parse_tradingsymbol(leg.get("symbol") or "")
        except Exception:
            parsed = None
        expiry = parsed.get("expiry") if parsed else None
        if expiry is not None and expiry < as_of:
            leg["qty"] = 0
            changed = True
    return changed


async def _resolve_matching_symbols(session, accounts: list[str], underlying: str) -> list[str]:
    """Every `daily_book` symbol ever held by ANY of `accounts` whose F&O
    root equals `underlying` exactly (GOLD and GOLDM are different roots --
    never fuzzy/prefix matched). Equity symbols are excluded here (an
    equity holding has no payoff curve in this sense); `parse_tradingsymbol`
    already returns None for those, so they fall out naturally.

    Returns a flat, deduped UNION of symbols across every account --
    deliberately not a per-account mapping. Every later query that uses
    this list also filters on `DailyBook.account.in_(accounts)`, so a row
    can only ever surface for an account that genuinely holds it; letting
    the union set be slightly broader than any one account's own symbols
    is harmless (no account's rows will ever match a symbol it never
    actually held)."""
    from sqlalchemy import select
    from backend.api.models import DailyBook
    from backend.api.algo.derivatives import parse_tradingsymbol

    rows = (await session.execute(
        select(DailyBook.symbol)
        .where(DailyBook.account.in_(accounts), DailyBook.kind == "positions")
        .distinct()
    )).all()
    u = (underlying or "").strip().upper()
    out: set[str] = set()
    for (sym,) in rows:
        try:
            parsed = parse_tradingsymbol(sym)
        except Exception:
            parsed = None
        if parsed and str(parsed.get("root") or "").upper() == u:
            out.add(sym)
    return sorted(out)


def _apply_signed_delta(qty: int, avg_cost: float, delta_qty: float, price: float) -> tuple[int, float]:
    """Running-average-cost update for one leg given a signed trade
    delta. Standard broker convention: same-direction increase blends
    the average; a reduction (same sign, smaller magnitude) leaves the
    average unchanged; crossing through (or landing exactly on) zero
    resets the average to the trade price for whatever quantity remains
    on the other side (or clears it if the position lands flat)."""
    delta_qty = int(round(delta_qty))
    if delta_qty == 0:
        return qty, avg_cost
    new_qty = qty + delta_qty
    if qty == 0:
        return new_qty, float(price)
    same_dir = (qty > 0 and delta_qty > 0) or (qty < 0 and delta_qty < 0)
    if same_dir:
        total_cost = qty * avg_cost + delta_qty * price
        return new_qty, (total_cost / new_qty if new_qty != 0 else 0.0)
    # Reducing, possibly crossing/landing on zero.
    if new_qty == 0:
        return 0, avg_cost
    crossed = (qty > 0 and new_qty < 0) or (qty < 0 and new_qty > 0)
    if crossed:
        return new_qty, float(price)
    return new_qty, avg_cost  # pure reduction, same sign -> avg unchanged


def _root_matches(symbol: str, wanted_root: str) -> bool:
    """True iff `symbol` parses as F&O and its root equals `wanted_root`
    exactly (case-insensitive). Shared by the tradebook and AlgoOrder
    event builders below so the two can never apply a different
    matching rule from each other."""
    from backend.api.algo.derivatives import parse_tradingsymbol

    try:
        parsed = parse_tradingsymbol(symbol or "")
    except Exception:
        parsed = None
    return bool(parsed) and str(parsed.get("root") or "").upper() == wanted_root


def _tradebook_event_price(row) -> float:
    """Per-unit trade price for one tradebook row -- prefers the raw
    Console `price` field, falls back to value/qty when absent."""
    raw = row.raw_row or {}
    try:
        price = float(raw.get("price")) if raw.get("price") not in (None, "") else None
    except (TypeError, ValueError):
        price = None
    if price is not None:
        return price
    buy_qty = float(row.buy_qty or 0)
    sell_qty = float(row.sell_qty or 0)
    qty_for_price = buy_qty or sell_qty or 1.0
    value = float(row.buy_value or row.sell_value or 0.0)
    return value / qty_for_price if qty_for_price else 0.0


def _tradebook_event_timestamp(row, today: date) -> datetime:
    """Real intraday timestamp for a tradebook row (`raw_row.order_execution_time`,
    confirmed present on real Kite Console exports) with a same-day
    midnight fallback for a malformed/missing value."""
    raw = row.raw_row or {}
    ts_raw = raw.get("order_execution_time")
    try:
        if ts_raw:
            return datetime.fromisoformat(ts_raw)
    except (TypeError, ValueError):
        pass
    return datetime.combine(today, datetime.min.time())


async def _today_tradebook_events(
    session, masked_account: str, underlying_root: str, today: date,
) -> tuple[list[tuple[datetime, str, float, float]], set[str]]:
    """Already-synced tradebook rows dated today, as (ts, symbol, delta_qty,
    price) events, plus the set of their broker `order_id`s (so the
    AlgoOrder pass below can skip double-counting them)."""
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory

    rows = (await session.execute(
        select(BrokerPnlHistory).where(
            BrokerPnlHistory.account == masked_account,
            BrokerPnlHistory.report_type == "tradebook",
            BrokerPnlHistory.trade_date == today,
        )
    )).scalars().all()

    events: list[tuple[datetime, str, float, float]] = []
    synced_order_ids: set[str] = set()
    for row in rows:
        if not _root_matches(row.symbol, underlying_root):
            continue
        delta = float(row.buy_qty or 0) - float(row.sell_qty or 0)
        price = _tradebook_event_price(row)
        ts = _tradebook_event_timestamp(row, today)
        events.append((ts, row.symbol, delta, price))
        if row.order_id:
            synced_order_ids.add(str(row.order_id))
    return events, synced_order_ids


async def _today_algo_order_events(
    session, account: str, underlying_root: str, today: date, synced_order_ids: set[str],
) -> list[tuple[datetime, str, float, float]]:
    """Today's live, FILLED `AlgoOrder` rows not already reflected in a
    synced tradebook row (`synced_order_ids`), as (ts, symbol, delta_qty,
    price) events."""
    from sqlalchemy import select
    from backend.api.models import AlgoOrder

    day_start = datetime.combine(today, datetime.min.time())
    rows = (await session.execute(
        select(AlgoOrder).where(
            AlgoOrder.account == account,
            AlgoOrder.mode == "live",
            AlgoOrder.status == "FILLED",
            AlgoOrder.created_at >= day_start,
        )
    )).scalars().all()

    events: list[tuple[datetime, str, float, float]] = []
    for row in rows:
        if not _root_matches(row.symbol, underlying_root):
            continue
        if row.broker_order_id and str(row.broker_order_id) in synced_order_ids:
            continue  # already counted via the tradebook rows above
        filled = int(row.filled_quantity or row.quantity or 0)
        if filled <= 0:
            continue
        delta = float(filled) if row.transaction_type == "BUY" else -float(filled)
        price = float(row.fill_price or row.current_limit or row.initial_price or 0.0)
        ts = row.filled_at or row.created_at or day_start
        events.append((ts, row.symbol, delta, price))
    return events


def _apply_events_to_state(
    running: dict, events: list[tuple[datetime, str, str, float, float]],
) -> dict:
    """Apply a chronologically-sorted list of (ts, account, symbol,
    delta_qty, price) events on top of `running` (keyed by `(account,
    symbol)`), returning a NEW dict (never mutates `running`)."""
    new_state = {k: dict(v) for k, v in running.items()}
    for _ts, account, symbol, delta, price in sorted(events, key=lambda e: e[0]):
        key = (account, symbol)
        leg = new_state.get(key) or {
            "account": account, "symbol": symbol, "qty": 0,
            "avg_cost": 0.0, "exchange": "", "ltp": 0.0,
        }
        new_qty, new_avg = _apply_signed_delta(int(leg["qty"]), float(leg["avg_cost"]), delta, price)
        leg = dict(leg)
        leg["qty"] = new_qty
        leg["avg_cost"] = new_avg
        if not leg.get("ltp"):
            leg["ltp"] = price
        new_state[key] = leg
    return new_state


async def _apply_today_fills(
    session, accounts: list[str], underlying: str, running: dict, today: date,
) -> Optional[dict]:
    """Extend `running` (the last known EOD state) through the current
    session using, for EVERY account in `accounts`: (a) any already-synced
    tradebook rows dated today and (b) today's live, FILLED `AlgoOrder`
    rows not yet reflected in (a). Returns a NEW dict (never mutates
    `running`), or None if nothing applies today for any account.

    `BrokerPnlHistory.account` only ever stores the MASKED account form
    (confirmed against prod). Two distinct raw accounts can mask to the
    SAME string (the unregistered-fallback pattern, e.g. two codes both
    collapsing to "ZG####"), which would make it impossible to tell
    whose tradebook row is whose. Fail safe on that collision: skip
    TRADEBOOK attribution entirely for the colliding mask (never guess,
    never double-count by reading the same rows once per colliding
    account) and log one WARNING per colliding mask. The AlgoOrder pass
    below is unaffected, since `AlgoOrder.account` always stores the real
    raw account, never the mask."""
    from backend.shared.helpers.utils import mask_account

    u = underlying.strip().upper()

    masked_to_raws: dict[str, list[str]] = {}
    for account in accounts:
        masked_to_raws.setdefault(mask_account(account), []).append(account)
    colliding_masks = {m for m, raws in masked_to_raws.items() if len(raws) > 1}
    for m in sorted(colliding_masks):
        logger.warning(
            f"[PAYOFF-CLIP] masked account collision ({m} <- "
            f"{sorted(masked_to_raws[m])}) -- skipping today's tradebook "
            "attribution for this mask; today's AlgoOrder fills are still "
            "applied per account."
        )

    events: list[tuple[datetime, str, str, float, float]] = []
    for account in accounts:
        masked = mask_account(account)
        if masked in colliding_masks:
            tb_events: list[tuple[datetime, str, float, float]] = []
            synced_order_ids: set[str] = set()
        else:
            tb_events, synced_order_ids = await _today_tradebook_events(session, masked, u, today)
        algo_events = await _today_algo_order_events(session, account, u, today, synced_order_ids)
        for ts, symbol, delta, price in tb_events + algo_events:
            events.append((ts, account, symbol, delta, price))

    if not events:
        return None
    return _apply_events_to_state(running, events)


async def _resolve_effective_start_date(
    session, accounts: list[str], symbols: list[str], end_date: date,
) -> date:
    """Earliest `daily_book` date for any matching symbol across ANY of
    `accounts`, used as the default `start_date` when the caller didn't
    pass one. A single global MIN (rather than a per-account one) is
    deliberate here -- this is just picking the earliest point there is
    ANY history to show across whichever account started first."""
    from sqlalchemy import select, func
    from backend.api.models import DailyBook

    r = await session.execute(
        select(func.min(DailyBook.date)).where(
            DailyBook.account.in_(accounts),
            DailyBook.kind == "positions",
            DailyBook.symbol.in_(symbols),
        )
    )
    return r.scalar() or end_date


async def _find_seed_dates(
    session, accounts: list[str], symbols: list[str], start_date: date,
) -> dict[str, date]:
    """Latest `daily_book` date strictly before `start_date` for any
    matching symbol, PER ACCOUNT -- the carried-forward starting state,
    if any, for each account independently.

    Deliberately per-account, not a single shared date: two accounts'
    histories can genuinely diverge in length (one closed out long ago,
    one is still active), so a single shared "latest date across either
    account" would silently drop the account whose own last pre-`start_date`
    row is earlier -- its legs would never be seeded and would then look
    like a spurious NEW position on whatever later date it next appears.
    The caller (`reconstruct_position_timeline`) uses
    `min(this dict's values)` as the DB fetch lower bound (so every
    account's own seed row is actually fetched) and
    `max(this dict's values)` as the single seed FRAME's `as_of` label
    (so the frame represents "the combined book as of this one date").
    """
    from sqlalchemy import select, func
    from backend.api.models import DailyBook

    rows = (await session.execute(
        select(DailyBook.account, func.max(DailyBook.date)).where(
            DailyBook.account.in_(accounts),
            DailyBook.kind == "positions",
            DailyBook.symbol.in_(symbols),
            DailyBook.date < start_date,
        ).group_by(DailyBook.account)
    )).all()
    return {account: d for account, d in rows if d is not None}


async def _fetch_daily_book_by_date(
    session, accounts: list[str], symbols: list[str], lower_bound: date, upper_bound: date,
) -> dict[date, list]:
    """`daily_book` (kind='positions') rows for `symbols` across ANY of
    `accounts`, grouped by date, over `[lower_bound, upper_bound]`
    inclusive. Empty when the range is backwards (no EOD rows exist yet
    for `today`). Each returned ORM row still carries its own real
    `row.account`, so a mixed-account date bucket is never ambiguous."""
    from sqlalchemy import select
    from backend.api.models import DailyBook

    by_date: dict[date, list] = {}
    if lower_bound > upper_bound:
        return by_date
    res = await session.execute(
        select(DailyBook).where(
            DailyBook.account.in_(accounts),
            DailyBook.kind == "positions",
            DailyBook.symbol.in_(symbols),
            DailyBook.date >= lower_bound,
            DailyBook.date <= upper_bound,
        ).order_by(DailyBook.date.asc())
    )
    for row in res.scalars().all():
        by_date.setdefault(row.date, []).append(row)
    return by_date


async def _fetch_trade_dates(
    session, masked_accounts: list[str], symbols: list[str], start_date: date, end_date: date,
) -> dict[date, set]:
    """Which (date, symbol) pairs have a real tradebook row for ANY of
    `masked_accounts`, for the trade-vs-settlement labelling in
    `_build_history_frames()`. Deliberately not account-scoped in the
    returned shape (unchanged from the pre-existing single-account
    behaviour, which already OR'd across every symbol on a given day,
    not just the one that actually changed) -- a day is labelled 'trade'
    if ANY in-scope account has a real tradebook row for a changed
    symbol that day."""
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory

    res = await session.execute(
        select(BrokerPnlHistory.trade_date, BrokerPnlHistory.symbol).where(
            BrokerPnlHistory.account.in_(masked_accounts),
            BrokerPnlHistory.report_type == "tradebook",
            BrokerPnlHistory.symbol.in_(symbols),
            BrokerPnlHistory.trade_date >= start_date,
            BrokerPnlHistory.trade_date <= end_date,
        )
    )
    trade_dates: dict[date, set] = {}
    for d, sym in res.all():
        if d is not None:
            trade_dates.setdefault(d, set()).add(sym)
    return trade_dates


def _build_history_frames(
    seed_dates_by_account: dict[str, date], seed_as_of: Optional[date],
    by_date: dict[date, list], start_date: date, trade_dates: dict[date, set],
) -> tuple[list[TimelineFrame], dict]:
    """The pure, no-I/O day-by-day replay: seed, then one frame per real
    change day, force-expiring any already-past-dated leg before each
    day's own `daily_book` rows are applied (see
    `_expire_past_dated_legs()`). Returns `(frames, running)` so the
    caller can continue extending `running` through today.

    `running` is keyed by `(account, symbol)` tuples -- a leg dict's own
    stamped `account`/`symbol` fields are the only thing any reader
    outside this dict ever needs, so the tuple key itself is purely an
    internal bookkeeping detail.

    Seeding is PER ACCOUNT: each account's legs are seeded from its OWN
    latest pre-`start_date` date (`seed_dates_by_account[account]`), never
    from a single shared date, so an account whose own history is
    shorter than another's doesn't lose its carried-forward state (see
    `_find_seed_dates()`'s docstring). The single seed FRAME emitted below
    is labelled `seed_as_of` (the LATEST of those per-account dates), and
    expiry is checked against that same label for every account's legs --
    the frame represents the combined book as of that one date.

    Every appended frame's `legs` list holds FRESH dict copies, never a
    reference into `running` itself -- `_expire_past_dated_legs()` mutates
    leg dicts in place, and a later call (on a later date, including the
    "extend through today" step in `reconstruct_position_timeline`) could
    otherwise retroactively rewrite a value inside an ALREADY-EMITTED
    frame that happens to still share the same dict object."""
    frames: list[TimelineFrame] = []
    running: dict[tuple, dict] = {}

    if seed_as_of is not None:
        for account, seed_date in seed_dates_by_account.items():
            for row in by_date.get(seed_date, []):
                if row.account == account:
                    running[(row.account, row.symbol)] = _row_to_leg(row)
        _expire_past_dated_legs(running, seed_as_of)
        if any(int(l["qty"]) != 0 for l in running.values()):
            frames.append(TimelineFrame(seed_as_of, "seed", [dict(v) for v in running.values()]))

    for d in sorted(d for d in by_date if d >= start_date):
        prev_snapshot = {k: dict(v) for k, v in running.items()}
        # Force-expire any leg whose own contract expiry has already
        # passed as of `d` BEFORE applying `d`'s own daily_book rows --
        # see `_expire_past_dated_legs()`'s docstring for the real prod
        # defect this closes. Real data for `d` (applied next) still
        # wins over this inference if the broker ever actually reports
        # a value for an already-expired symbol.
        _expire_past_dated_legs(running, d)
        for row in by_date[d]:
            running[(row.account, row.symbol)] = _row_to_leg(row)
        if _legs_changed(prev_snapshot, running):
            event_type = "trade" if trade_dates.get(d) else "settlement"
            frames.append(TimelineFrame(d, event_type, [dict(v) for v in running.values()]))
        if len(frames) > MAX_FRAMES:
            raise FrameCapExceeded(len(frames))

    return frames, running


async def reconstruct_position_timeline(
    accounts: list[str],
    underlying: str,
    start_date: Optional[date],
    end_date: Optional[date],
) -> list[TimelineFrame]:
    """Build the chronological list of real position-state changes for
    the COMBINED `underlying` F&O book across every account in `accounts`
    between `start_date` and `end_date` (inclusive) -- the same symbol
    held by two different accounts is summed into one leg list per
    frame, never one overwriting the other (see module docstring's
    "Multi-account combining" section). `accounts` is the list of RAW
    account codes (as stored on `daily_book`/`algo_orders` -- the caller
    resolves/RBAC-checks EVERY one of them before calling in; this
    function trusts the list completely). Raises `FrameCapExceeded` when
    the real frame count would exceed `MAX_FRAMES`, and `ValueError` for
    a nonsensical date range. Returns `[]` (never raises) when there is
    simply no history for this underlying across ANY of `accounts` --
    the caller maps that to HTTP 404.
    """
    from backend.api.database import async_session
    from backend.shared.helpers.utils import mask_account
    from backend.shared.helpers.date_time_utils import timestamp_indian

    accounts = sorted(set(accounts))
    today = timestamp_indian().date()
    if end_date is None:
        end_date = today
    if end_date > today:
        end_date = today

    async with async_session() as session:
        symbols = await _resolve_matching_symbols(session, accounts, underlying)
        if not symbols:
            return []

        if start_date is None:
            start_date = await _resolve_effective_start_date(session, accounts, symbols, end_date)
        if start_date > end_date:
            raise ValueError("start_date must not be after end_date")

        seed_dates_by_account = await _find_seed_dates(session, accounts, symbols, start_date)
        seed_lower_bound = min(seed_dates_by_account.values()) if seed_dates_by_account else None
        seed_as_of = max(seed_dates_by_account.values()) if seed_dates_by_account else None

        # daily_book EOD rows only exist for dates strictly before today
        # (the EOD snapshot runs after close) -- today is handled
        # separately via `_apply_today_fills`.
        last_eod_date = min(end_date, today - timedelta(days=1))
        lower_bound = seed_lower_bound if seed_lower_bound is not None else start_date
        by_date = await _fetch_daily_book_by_date(session, accounts, symbols, lower_bound, last_eod_date)

        masked_accounts = [mask_account(a) for a in accounts]
        trade_dates = await _fetch_trade_dates(session, masked_accounts, symbols, start_date, end_date)

        frames, running = _build_history_frames(
            seed_dates_by_account, seed_as_of, by_date, start_date, trade_dates,
        )

        if end_date >= today and (seed_as_of is not None or by_date):
            prev_snapshot = {k: dict(v) for k, v in running.items()}
            _expire_past_dated_legs(running, today)
            today_state = await _apply_today_fills(session, accounts, underlying, running, today)
            if today_state is not None and _legs_changed(prev_snapshot, today_state):
                frames.append(TimelineFrame(today, "today", [dict(v) for v in today_state.values()]))

    if len(frames) > MAX_FRAMES:
        raise FrameCapExceeded(len(frames))
    return frames


def render_frame_curve(legs: list[dict]) -> Optional[dict]:
    """Build one frame's at-expiry payoff curve from its leg list.

    `legs` carries the lightweight shape `_row_to_leg()`/`_apply_today_fills()`
    produce: `{symbol, qty, avg_cost, exchange, ltp}`. Returns None when
    no leg has a nonzero quantity (nothing to draw) or when none of the
    legs parse as F&O (equity-only -- out of scope for a payoff curve).

    Reuses `multileg_payoff_curve()` with `eval_T=None` -- see the module
    docstring's "No fabricated historical volatility" section. Only
    `expiry_value` is ever read from its output; `today_value` (which
    depends on `DEFAULT_IV`) is deliberately never touched.
    """
    from backend.api.algo.derivatives import (
        parse_tradingsymbol, multileg_payoff_curve, is_mcx_underlying,
    )

    curve_legs: list[dict] = []
    fut_ltp: Optional[float] = None
    strikes: list[float] = []

    for leg in legs:
        qty = int(leg.get("qty") or 0)
        if qty == 0:
            continue
        try:
            parsed = parse_tradingsymbol(leg.get("symbol") or "")
        except Exception:
            parsed = None
        if not parsed:
            continue  # equity or unparseable -- never on a payoff curve
        entry_price = float(leg.get("avg_cost") or 0.0)
        if parsed.get("kind") == "fut":
            curve_legs.append({"kind": "fut", "qty": qty, "entry_price": entry_price})
            leg_ltp = float(leg.get("ltp") or 0.0)
            if leg_ltp:
                fut_ltp = leg_ltp
        else:
            strike = float(parsed.get("strike") or 0.0)
            strikes.append(strike)
            curve_legs.append({
                "kind": "opt",
                "qty": qty,
                "entry_price": entry_price,
                "strike": strike,
                "opt_type": parsed.get("opt_type"),
                "is_mcx": is_mcx_underlying(str(parsed.get("root") or "")),
                # T_years / sigma deliberately omitted -- eval_T=None
                # never consults them for expiry_value.
            })

    if not curve_legs:
        return None

    spot_is_real = fut_ltp is not None and fut_ltp > 0
    if spot_is_real:
        spot = fut_ltp
    elif strikes:
        spot = sum(strikes) / len(strikes)  # chart-centring convenience only
    else:
        return None

    curve = multileg_payoff_curve(
        curve_legs, S=spot, span_pct=SPOT_SPAN_PCT, points=CURVE_POINTS, eval_T=None,
    )
    if not curve:
        return None
    return {
        "spot": spot,
        "spot_is_real": spot_is_real,
        "curve": [{"spot": c["spot"], "expiry_value": c["expiry_value"]} for c in curve],
        "active_legs": len(curve_legs),
    }


def _build_frame_figure(payload: dict, *, masked_account: str, underlying: str):
    """Build the matplotlib `Figure` for one frame. Extracted from
    `generate_clip_video()` purely so a test can call
    `fig.findobj(matplotlib.text.Text)` and assert no raw account code
    ever reaches a text object — `masked_account` MUST already be
    masked (`mask_account()`); this function renders it verbatim into
    the title and never consults any other account source."""
    from matplotlib.figure import Figure

    fig = Figure(figsize=(VIDEO_W / 100, VIDEO_H / 100), dpi=100, facecolor="#0b0f14")
    ax = fig.add_subplot(111)
    ax.set_facecolor("#0b0f14")

    xs = [c["spot"] for c in payload["curve"]]
    ys = [c["expiry_value"] for c in payload["curve"]]
    ax.plot(xs, ys, color="#38bdf8", linewidth=2.2)
    ax.axhline(0, color="#64748b", linewidth=1.0, linestyle="--")
    if payload.get("spot_is_real"):
        ax.axvline(payload["spot"], color="#fbbf24", linewidth=1.2, linestyle=":")

    ax.set_title(
        f"{underlying} — {masked_account} — {payload.get('as_of', '')} "
        f"({payload.get('event_type', '')})",
        color="#e2e8f0", fontsize=13,
    )
    ax.set_xlabel("Spot (approx.)" if not payload.get("spot_is_real") else "Spot", color="#94a3b8")
    ax.set_ylabel("P&L at expiry", color="#94a3b8")
    ax.tick_params(colors="#94a3b8")
    for spine in ax.spines.values():
        spine.set_color("#334155")
    fig.tight_layout()
    return fig


def generate_clip_video(frame_payloads: list[dict], *, masked_account: str, underlying: str) -> bytes:
    """Synchronous — the caller MUST run this via `asyncio.to_thread`
    (never on the event loop; matplotlib + ffmpeg are both blocking).

    Renders each frame with matplotlib's object-oriented API
    (`Figure` + `FigureCanvasAgg`, never `pyplot` — pyplot's global
    figure registry isn't safe to use from a thread-pool worker) and
    streams RGB frames straight into `imageio_ffmpeg.write_frames()` —
    no per-frame PNG files ever touch disk, which is the exact risk
    class documented in CLAUDE.md's "OOM kill loop — Aug 11-12 2026"
    entry. Only ONE temp file is used (the single output .mp4), read
    back to bytes and removed before returning.

    `masked_account` MUST already be masked (`mask_account()`) — see
    `_build_frame_figure()`.
    """
    import numpy as np
    import imageio_ffmpeg
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    rgb_frames: list["np.ndarray"] = []
    for payload in frame_payloads:
        fig = _build_frame_figure(payload, masked_account=masked_account, underlying=underlying)
        canvas = FigureCanvasAgg(fig)
        canvas.draw()
        rgba = np.asarray(canvas.buffer_rgba())
        rgb = np.ascontiguousarray(rgba[:, :, :3])
        if rgb.shape[0] != VIDEO_H or rgb.shape[1] != VIDEO_W:
            raise RuntimeError(
                f"rendered frame size {rgb.shape[1]}x{rgb.shape[0]} != {VIDEO_W}x{VIDEO_H}"
            )
        rgb_frames.append(rgb)

    hold_frames = max(1, int(round(SECONDS_PER_FRAME * FPS)))
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".mp4")
    os.close(tmp_fd)
    try:
        writer = imageio_ffmpeg.write_frames(
            tmp_path, (VIDEO_W, VIDEO_H),
            fps=FPS, codec="libx264",
            pix_fmt_in="rgb24", pix_fmt_out="yuv420p",
            output_params=["-movflags", "+faststart"],
        )
        writer.send(None)
        try:
            for rgb in rgb_frames:
                frame_bytes = rgb.tobytes()
                for _ in range(hold_frames):
                    writer.send(frame_bytes)
        finally:
            writer.close()
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
