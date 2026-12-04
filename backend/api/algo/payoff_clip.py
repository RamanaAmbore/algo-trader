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
  the other. `render_frame_curve()` still just sums every leg dict in the
  frame's `legs` list regardless of any account identity, and never reads
  a `"account"` key for the payoff MATH itself. Two known, deliberate,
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

  **Three real bugs found and fixed against this multi-account path by a
  code-review audit (2026-12-01):**
    * The spot anchor (`fut_ltp`) was last-write-wins across whichever
      FUT leg iterated last in `legs` -- a plain dict/list visitation
      order with no financial meaning, so two accounts holding
      different-month futures for the same root made the x-axis centre,
      spot marker, and every FUT leg's linear payoff depend on
      insertion order. Fixed via `_select_anchor_future_symbol()`,
      which routes through the shared
      `derivatives.resolve_mcx_option_underlying_future()` rule (fed
      the option's own REAL expiry, exactly like
      `expiry._mcx_devolvement_future_symbol()` does) when an option
      leg is present, and otherwise deterministically picks the
      earliest-expiry ("front month") held future -- never the
      resolver's own best-effort fallback used as if it were a
      confirmed answer on a cold cache.
    * `_apply_events_to_state()`'s `sorted(events, key=lambda e: e[0])`
      raised `TypeError` whenever the merged `events` list held BOTH a
      naive datetime (every `_tradebook_event_timestamp()` value) and a
      tz-aware one (`AlgoOrder.filled_at`/`created_at`, always real UTC
      on Postgres) -- the normal case once more than one account's
      events are in play. Fixed via `_coerce_aware_ist()`, which also
      gets the ORDER right (not merely crash-free) by interpreting a
      naive value as IST wall-clock time, never UTC.
    * `_today_tradebook_events(masked_account)` filtered
      `BrokerPnlHistory.account == masked_account` -- safe only when
      that mask is provably unique. An UNREGISTERED account's mask (the
      `_scalar_mask()` digit-stripping fallback) is NOT provably
      unique: it can coincidentally collide with another unregistered
      account's mask, including one that was never even requested here,
      leaking that other, unrequested account's tradebook rows into the
      requested one's curve. Fixed: `_apply_today_fills()` now skips
      TRADEBOOK attribution for any account that isn't currently
      registered (`utils.is_account_registered()`), a per-account check
      that no longer depends on which OTHER accounts happen to be in
      the same request. `_fetch_trade_dates()` has the SAME lossy
      masked-key filter (it decides a historical change-day's
      trade-vs-settlement label, not a leg value) -- its own call site
      in `reconstruct_position_timeline()` applies the identical
      registered-only filter before building `masked_accounts`, for
      the same reason.

- **Chart-parity enhancements (2026-12-03).** Six additive items bringing
  each rendered frame closer to the live Payoff chart
  (`frontend/src/lib/OptionsPayoff.svelte`), all explicitly scoped by the
  operator to EXCLUDE any "today curve" / historical-implied-vol work --
  that remains a separate, deferred design decision and nothing here
  touches it (see "No fabricated historical volatility" above, unchanged).
    1. A legend labelling the expiry curve "Exp P&L" -- the exact label
       text the live chart's own legend uses for that curve.
    2. Breakeven marker(s), computed by `_compute_breakevens()` from the
       frame's own curve via the IDENTICAL linear-interpolation-between-
       bracketing-points derivation `OptionsPayoff.svelte`'s
       `adjustedBreakevens` uses (never snapped to the nearest grid
       point), each drawn with its ₹ spot level.
    3. A position overlay showing the leg(s) that actually CAUSED each
       frame's transition -- NOT the full held book. A trading-day
       transition is (almost always) one real trade/settlement/
       devolvement on one symbol, so `TimelineFrame.changed_legs`
       (built by diffing consecutive snapshots via `_changed_leg_keys()`,
       the same per-key test `_legs_changed()` already used) carries
       just that. `render_frame_curve()`'s `transition_legs` masks the
       account via `mask_account()` before anything reaches
       `_build_frame_figure()`. The curve itself is unaffected -- it is
       always built from the frame's FULL `legs` (the combined book),
       never narrowed to just what changed.
    4. The zero-P&L line -- already present; re-verified correctly
       positioned/styled (now the live chart's own literal
       `rgba(255,255,255,0.25)` solid, not an approximation).
    5. Colour/style polish pulled from `OptionsPayoff.svelte`'s own
       literals, never guessed: expiry curve `#7dd3fc` dashed, breakeven
       `#fbbf24` dashed, muted axis labels `#7e97b8`.
    6. The spot vertical line -- changed from amber/dotted to cyan
       `#22d3ee` solid to match the live chart's own spot line. This is
       a real fix, not just polish: amber/dotted was visually
       indistinguishable from the (also amber) breakeven marker above.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass, field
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
    # The leg(s) that actually CAUSED this frame -- i.e. the one(s) whose
    # (qty, avg_cost) genuinely differ from the PRIOR frame's state (see
    # `_changed_leg_keys()`). A real-world transition day is overwhelmingly
    # a single trade/settlement/devolvement on ONE symbol, so this is almost
    # always a one-element list; `render_frame_curve()`'s position overlay
    # shows exactly these legs, never the full currently-held book in
    # `legs` above (that full list is still what the PAYOFF CURVE itself is
    # built from -- the combined book, not just what moved today). Always
    # `[]` for the 'seed' frame, which represents the starting snapshot,
    # not a transition caused by any one leg.
    changed_legs: list[dict] = field(default_factory=list)
    # Both populated by `_enrich_frames_with_order_overlay()` AFTER this
    # frame is built (2026-12-03 addition) -- NEVER by `_build_history_
    # frames()`/the "today" block themselves, which stay pure/I-O-free.
    # `order_overlay` -- the REAL fo_entry_baselines fill row(s) (side,
    # quantity TRADED, fill price) for this frame's own changed leg(s) on
    # this frame's own day, when any were captured; `[]` when none were
    # (every frame before this feature shipped, or a capture miss -- see
    # `entry_baseline.py`'s "known coverage gaps"). `render_frame_curve()`
    # prefers these ORDER-shaped rows over `changed_legs`' POSITION-shaped
    # ones when present, falling back to `changed_legs` exactly as before
    # when empty -- see `_build_transition_rows()`.
    order_overlay: list[dict] = field(default_factory=list)
    # The real underlying price at the moment of whichever `order_overlay`
    # fill is most recent (ties broken by `filled_at`), when any
    # `order_overlay` row resolved a spot; `None` otherwise.
    # `render_frame_curve()` uses this to override the fabricated
    # strike-mean placeholder -- never a real futures LTP, which always
    # wins (see that function's docstring).
    entry_spot: Optional[float] = None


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


def _changed_leg_keys(prev: dict, curr: dict) -> list:
    """Every key whose (qty, avg_cost) pair genuinely differs between two
    `{key: leg_dict}` snapshots (`key` is a bare `symbol` in a
    single-account caller or a `(account, symbol)` tuple in the
    multi-account path -- this function only ever compares dict keys
    generically, so it works unchanged either way). A key present in only
    one side counts as changed.

    This is the SAME per-key test `_legs_changed()` used to perform
    inline (collapsing to a bool at the first hit); it now returns every
    changed key instead, because `_build_history_frames()` /
    `reconstruct_position_timeline()` need to know WHICH leg(s) actually
    caused a given day's frame -- see `TimelineFrame.changed_legs`'s own
    docstring for why. Deterministic (sorted) key order, never
    dict/set iteration order -- matters because this becomes the display
    order of the position-overlay rows."""
    changed: list = []
    for k in sorted(set(prev) | set(curr), key=lambda t: tuple(str(x) for x in t) if isinstance(t, tuple) else (str(t),)):
        a = prev.get(k)
        b = curr.get(k)
        aq = int(a["qty"]) if a else 0
        bq = int(b["qty"]) if b else 0
        if aq != bq:
            changed.append(k)
            continue
        aa = round(float(a["avg_cost"]), 4) if a else 0.0
        ba = round(float(b["avg_cost"]), 4) if b else 0.0
        if aq != 0 and aa != ba:
            changed.append(k)
    return changed


def _legs_changed(prev: dict, curr: dict) -> bool:
    """True iff ANY leg's (qty, avg_cost) pair differs between two
    `{key: leg_dict}` snapshots -- a thin wrapper over
    `_changed_leg_keys()`, which both this function and the per-leg
    `TimelineFrame.changed_legs` builder now share, so the two can never
    disagree about what counts as "changed"."""
    return bool(_changed_leg_keys(prev, curr))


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


def _coerce_aware_ist(dt: datetime) -> datetime:
    """Make `dt` timezone-AWARE, interpreting an already-naive value as
    IST wall-clock time (never UTC) -- the shape every naive datetime
    in this module is built from: `_tradebook_event_timestamp()`'s
    `order_execution_time` parse and its same-day-midnight fallback,
    and `_today_algo_order_events()`'s `day_start` fallback, are ALL
    IST wall-clock values (the Kite Console export convention; `today`
    itself is always `timestamp_indian().date()`). An already-aware
    value (`AlgoOrder.filled_at`/`created_at`, which Postgres always
    returns as real UTC -- see `orders_postback.py`/`chase.py`) passes
    through unchanged.

    Exists solely to make `_apply_events_to_state()`'s sort safe AND
    correct: `sorted(events, key=lambda e: e[0])` previously compared
    these two kinds of datetime directly, which raises `TypeError`
    whenever BOTH a naive and an aware timestamp appear in the same
    `events` list -- the normal case for a multi-account request where
    one account has an already-synced tradebook row today and another
    has an unsynced live `AlgoOrder` fill today (see the module
    docstring's "Multi-account combining" section; fixed here, no
    longer a documented residual). Blindly tagging a naive value as
    UTC instead of IST would stop the crash but silently get the
    ORDER wrong by up to 5.5 hours -- a 09:13 IST trade is really
    ~03:43 UTC, nowhere near its naive clock-digits read as UTC."""
    if dt.tzinfo is None:
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
        return dt.replace(tzinfo=INDIAN_TIMEZONE)
    return dt


def _apply_events_to_state(
    running: dict, events: list[tuple[datetime, str, str, float, float]],
) -> dict:
    """Apply a chronologically-sorted list of (ts, account, symbol,
    delta_qty, price) events on top of `running` (keyed by `(account,
    symbol)`), returning a NEW dict (never mutates `running`).

    Sorts via `_coerce_aware_ist()`, never the raw `ts` directly --
    see that function's own docstring for why a bare `e[0]` sort key
    is both a guaranteed crash and, if "fixed" by a naive tz tag, a
    silently wrong chronological order."""
    new_state = {k: dict(v) for k, v in running.items()}
    for _ts, account, symbol, delta, price in sorted(
        events, key=lambda e: _coerce_aware_ist(e[0]),
    ):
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
    (confirmed against prod) -- there is no raw-account column on that
    table to filter by instead. A REGISTERED account's mask is
    guaranteed unique across every OTHER registered account (see
    `register_accounts()`'s own ordinal-disambiguation algorithm), so
    filtering `BrokerPnlHistory.account == mask_account(account)` is
    safe for it. An UNREGISTERED account's mask (the `_scalar_mask()`
    fallback) carries NO such guarantee -- it can coincidentally
    collide with ANY other unregistered account's mask, including one
    that isn't even in `accounts` at all. A collision check scoped to
    only the REQUESTED accounts (the prior implementation) misses
    exactly that case: it would still issue
    `BrokerPnlHistory.account == masked`, pulling in a genuinely
    different, UNREQUESTED real account's tradebook rows and
    misattributing them to the one actually requested -- a real
    account-scope leak, not merely a double-count.

    Fail safe on that: skip TRADEBOOK attribution entirely for ANY
    account that isn't currently registered (never guess, never
    attribute a row that might belong to a different real account) and
    log one WARNING per such account. This check is per-account and
    does NOT depend on what else is in `accounts` -- an unregistered
    account is skipped whether its collision partner was requested
    alongside it, or never requested at all. The AlgoOrder pass below
    is unaffected, since `AlgoOrder.account` always stores the real raw
    account, never the mask."""
    from backend.shared.helpers.utils import mask_account, is_account_registered

    u = underlying.strip().upper()

    unsafe_accounts = sorted(a for a in accounts if not is_account_registered(a))
    for a in unsafe_accounts:
        logger.warning(
            f"[PAYOFF-CLIP] account {mask_account(a)} is not in the live "
            "account-mask registry -- its mask cannot be proven unique "
            "across the full account universe, so today's tradebook "
            "attribution is skipped for it (today's AlgoOrder fills are "
            "still applied per account)."
        )
    unsafe_set = set(unsafe_accounts)

    events: list[tuple[datetime, str, str, float, float]] = []
    for account in accounts:
        if account in unsafe_set:
            tb_events: list[tuple[datetime, str, float, float]] = []
            synced_order_ids: set[str] = set()
        else:
            masked = mask_account(account)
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
        changed_keys = _changed_leg_keys(prev_snapshot, running)
        if changed_keys:
            event_type = "trade" if trade_dates.get(d) else "settlement"
            changed_legs = [dict(running[k]) for k in changed_keys]
            frames.append(TimelineFrame(
                d, event_type, [dict(v) for v in running.values()], changed_legs,
            ))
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
    from backend.shared.helpers.utils import mask_account, is_account_registered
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

        # Sibling of the Bug 3 fix in `_apply_today_fills()`: an
        # UNREGISTERED account's mask is not provably unique (see
        # `utils.is_account_registered()`'s own docstring), so it must
        # never be used as a `BrokerPnlHistory.account` filter key here
        # either -- doing so could leak whether some OTHER, possibly
        # unrequested, account traded on a given day into THIS
        # request's trade-vs-settlement label for that day. Excluding
        # an unregistered account here only ever makes a day's label
        # MORE conservative (falls back to 'settlement' instead of a
        # possibly-borrowed 'trade'), never drops a frame.
        masked_accounts = [mask_account(a) for a in accounts if is_account_registered(a)]
        trade_dates = await _fetch_trade_dates(session, masked_accounts, symbols, start_date, end_date)

        frames, running = _build_history_frames(
            seed_dates_by_account, seed_as_of, by_date, start_date, trade_dates,
        )

        if end_date >= today and (seed_as_of is not None or by_date):
            prev_snapshot = {k: dict(v) for k, v in running.items()}
            _expire_past_dated_legs(running, today)
            today_state = await _apply_today_fills(session, accounts, underlying, running, today)
            if today_state is not None:
                changed_keys = _changed_leg_keys(prev_snapshot, today_state)
                if changed_keys:
                    changed_legs = [dict(today_state[k]) for k in changed_keys]
                    frames.append(TimelineFrame(
                        today, "today", [dict(v) for v in today_state.values()], changed_legs,
                    ))

        # 2026-12-03 addition -- still inside the open session so this
        # is ONE extra batched round trip, not a second session. See
        # `_enrich_frames_with_order_overlay()`'s own docstring for why
        # this covers EVERY frame (historical going forward, and
        # "today") uniformly, with no special-casing here.
        await _enrich_frames_with_order_overlay(session, frames)

    if len(frames) > MAX_FRAMES:
        raise FrameCapExceeded(len(frames))
    return frames


async def _enrich_frames_with_order_overlay(session, frames: list[TimelineFrame]) -> None:
    """Batch-fetch `fo_entry_baselines` for every frame's own changed-leg
    (account, symbol) keys on that frame's own `as_of` day, and attach
    the result as each frame's `order_overlay`/`entry_spot` (2026-12-03
    addition).

    ONE query total across every frame in *frames* (never per-frame) --
    the `(account, symbol, session_date)` key naturally scopes to EXACTLY
    this frame's own day for EXACTLY the leg(s) that changed on it, so no
    heuristic is needed to decide "which fill caused this frame": every
    `fo_entry_baselines` row matching that key genuinely is one of this
    frame's own real fills, whether this is the "today" frame or any
    historical trading day going forward from whenever this feature
    shipped (a day from before that has nothing captured, by
    construction -- see `entry_baseline.py`'s module docstring).

    Deliberately a POST-processing pass over already-built frames, never
    threaded into `_build_history_frames()`'s own loop -- that function
    stays pure/I-O-free (see its own docstring), and the "today" block in
    `reconstruct_position_timeline()` needed no special-casing either:
    this single pass covers both uniformly.

    Mutates *frames* in place. Swallows its own fetch failure (via
    `fetch_entry_baseline_rows()`'s own `{}`-on-error contract) -- a
    lookup problem here degrades every frame back to its existing
    position-shaped `changed_legs` display, never a 500/crash for the
    whole clip."""
    from backend.api.algo.entry_baseline import fetch_entry_baseline_rows

    keys: set = set()
    for fr in frames:
        for leg in fr.changed_legs:
            account = str(leg.get("account") or "")
            symbol = str(leg.get("symbol") or "").upper()
            if account and symbol:
                keys.add((account, symbol, fr.as_of))
    if not keys:
        return

    raw = await fetch_entry_baseline_rows(session, keys)
    if not raw:
        return

    for fr in frames:
        overlay: list[dict] = []
        spot_candidates: list[dict] = []
        for leg in fr.changed_legs:
            account = str(leg.get("account") or "")
            symbol = str(leg.get("symbol") or "").upper()
            for row in raw.get((account, symbol, fr.as_of)) or []:
                overlay.append(row)
                if row.get("underlying_price") is not None:
                    spot_candidates.append(row)
        if overlay:
            fr.order_overlay = overlay
        if spot_candidates:
            best = max(spot_candidates, key=lambda r: r["filled_at"])
            fr.entry_spot = float(best["underlying_price"])


def _select_anchor_future_symbol(
    root: str, fut_symbols: list[str], opt_symbols: list[str],
) -> Optional[str]:
    """Deterministically choose which FUT leg anchors the x-axis when a
    frame holds MORE THAN ONE distinct futures contract for the same
    root -- now a real possibility once a frame combines legs across
    more than one account (see module docstring's "Multi-account
    combining" section): account A's own GOLD future and account B's
    own GOLD future can genuinely be different contract months.

    Fixes a real bug: the prior code simply kept overwriting a single
    `fut_ltp` variable with whichever FUT leg was visited LAST while
    iterating `legs` -- a plain Python dict/list iteration order with
    no defined relationship to anything financial, so the clip's whole
    x-axis centring, spot marker, and every FUT leg's linear payoff
    depended on account dict-insertion order rather than on any real
    rule. `fut_symbols`/`opt_symbols` are each already deduped,
    nonzero-qty leg symbols for this one frame.

    Resolution order (never iteration-order-dependent):
      1. 0 or 1 distinct FUT symbol -- trivial, nothing to choose.
      2. >=1 option leg, an MCX root, and a warm instruments cache:
         resolve the devolvement future of the EARLIEST-real-expiry
         option via the SAME shared rule every other MCX option/future
         resolver in this codebase uses
         (`derivatives.resolve_mcx_option_underlying_future()`, fed the
         option's own REAL expiry from an exact instrument-cache
         lookup -- never `parse_tradingsymbol()`'s approximate guess,
         per that function's own docstring) -- if the resolved target
         is itself one of the FUT legs actually held, that is the
         anchor.
      3. Otherwise (no options, a non-MCX root, or a cold/cold-miss
         cache -- fail CLOSED on the resolver rather than guess with
         it): the held FUT leg with the EARLIEST own expiry ("front
         month" -- the same convention `lookup_mcx_front_month_future()`
         already uses elsewhere), using the real instrument-cache
         expiry when available, else `parse_tradingsymbol()`'s
         approximate one. A stable sort key, never visitation order.

    Pure except for one non-blocking `cache.peek_stale("instruments")`
    read (same convention as `expiry._mcx_devolvement_future_symbol()`)
    -- never fetches, never blocks, never raises."""
    if len(fut_symbols) <= 1:
        return fut_symbols[0] if fut_symbols else None

    from backend.api.algo.derivatives import (
        parse_tradingsymbol, is_mcx_underlying, resolve_mcx_option_underlying_future,
        _instrument_index,
    )

    items = None
    if is_mcx_underlying(root):
        from backend.api import cache as _cache
        cached = _cache.peek_stale("instruments")
        if cached is not None:
            items = cached.items

    if items and opt_symbols:
        index = _instrument_index(items)
        resolved: list[tuple[str, str]] = []  # (option's real expiry iso, target fut symbol)
        for opt_sym in opt_symbols:
            exact = index.get(opt_sym.upper())
            if exact is None or not exact.x:
                continue
            target = resolve_mcx_option_underlying_future(root, exact.x, items)
            # `resolve_mcx_option_underlying_future()` falls back to the
            # FARTHEST listed future when nothing genuinely qualifies --
            # a "best we can do" quoting convenience, not a confirmed
            # devolvement answer (see that function's own docstring).
            # Reject that fallback here exactly like
            # `expiry._mcx_devolvement_future_symbol()` does: only
            # accept a target whose own real expiry really is >= the
            # option's.
            if (
                target is not None
                and target.s in fut_symbols
                and (target.x or "") >= exact.x
            ):
                resolved.append((exact.x, target.s))
        if resolved:
            resolved.sort(key=lambda t: t[0])
            return resolved[0][1]

    def _fut_expiry_key(sym: str) -> str:
        if items:
            inst = _instrument_index(items).get(sym.upper())
            if inst is not None and inst.x:
                return inst.x
        try:
            parsed = parse_tradingsymbol(sym)
        except Exception:
            parsed = None
        expiry = parsed.get("expiry") if parsed else None
        return expiry.isoformat() if expiry else "9999-99-99"

    return sorted(fut_symbols, key=_fut_expiry_key)[0]


@dataclass
class _ClassifiedCurveLegs:
    curve_legs: list[dict]
    fut_ltp_by_symbol: dict[str, float]
    opt_symbols: list[str]
    strikes: list[float]
    root: str


def _classify_curve_legs(legs: list[dict]) -> _ClassifiedCurveLegs:
    """Walk `legs` once, splitting into `multileg_payoff_curve()`'s
    input shape plus the bookkeeping `render_frame_curve()` needs to
    pick a spot anchor. Extracted purely to keep `render_frame_curve()`
    itself under the complexity gate -- no behavioural seam here.

    Iterates in a stable, account-then-symbol sorted order -- never
    the caller's own dict/list order -- so which account's `ltp` is
    kept for a given FUT symbol (when two accounts somehow disagree on
    it) is deterministic too, not just the anchor SYMBOL choice
    `_select_anchor_future_symbol()` makes afterward."""
    from backend.api.algo.derivatives import parse_tradingsymbol, is_mcx_underlying

    curve_legs: list[dict] = []
    fut_ltp_by_symbol: dict[str, float] = {}
    opt_symbols: list[str] = []
    strikes: list[float] = []
    root: Optional[str] = None

    for leg in sorted(legs, key=lambda l: (str(l.get("account") or ""), str(l.get("symbol") or ""))):
        qty = int(leg.get("qty") or 0)
        if qty == 0:
            continue
        try:
            parsed = parse_tradingsymbol(leg.get("symbol") or "")
        except Exception:
            parsed = None
        if not parsed:
            continue  # equity or unparseable -- never on a payoff curve
        if root is None:
            root = str(parsed.get("root") or "").upper()
        entry_price = float(leg.get("avg_cost") or 0.0)
        symbol = str(leg.get("symbol") or "").upper()
        if parsed.get("kind") == "fut":
            curve_legs.append({"kind": "fut", "qty": qty, "entry_price": entry_price})
            leg_ltp = float(leg.get("ltp") or 0.0)
            if leg_ltp and symbol not in fut_ltp_by_symbol:
                fut_ltp_by_symbol[symbol] = leg_ltp
        else:
            strike = float(parsed.get("strike") or 0.0)
            strikes.append(strike)
            opt_symbols.append(symbol)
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

    return _ClassifiedCurveLegs(curve_legs, fut_ltp_by_symbol, opt_symbols, strikes, root or "")


def _resolve_curve_spot(classified: _ClassifiedCurveLegs) -> tuple[Optional[float], bool]:
    """Pick the spot price (and whether it's a REAL FUT-ltp-anchored
    value vs a chart-centring strike average) for one frame's curve.
    See `_select_anchor_future_symbol()`'s docstring for the anchor
    rule. Returns `(None, False)` when there's nothing to anchor on at
    all (no FUT leg and no option strikes -- callers treat that as
    "nothing renderable")."""
    anchor_symbol = _select_anchor_future_symbol(
        classified.root, list(classified.fut_ltp_by_symbol),
        list(dict.fromkeys(classified.opt_symbols)),
    )
    fut_ltp = classified.fut_ltp_by_symbol.get(anchor_symbol) if anchor_symbol else None

    if fut_ltp is not None and fut_ltp > 0:
        return fut_ltp, True
    if classified.strikes:
        # Chart-centring convenience only -- never claimed as a real spot.
        return sum(classified.strikes) / len(classified.strikes), False
    return None, False


def _compute_breakevens(curve: list[dict]) -> list[float]:
    """Breakeven spot level(s) where the curve's own `expiry_value`
    crosses zero -- mirrors `OptionsPayoff.svelte`'s `adjustedBreakevens`
    derivation exactly (see that component's `<script>` block): linear
    interpolation between the two curve SAMPLE POINTS that bracket each
    zero-crossing, never snapped to the nearest grid point. This module
    never applies a realised-P&L vertical offset to its curve (unlike the
    live chart, which recomputes breakevens from an OFFSET curve when
    `realizedPnl`/`expiryPnlOffset` are nonzero) -- there is nothing to
    shift here, so this always reads the curve exactly as rendered.

    When a sample point lands exactly on zero, both the segment before
    it and the segment after it satisfy the bracket test and would
    otherwise yield the identical breakeven twice (the JS reference has
    this same property -- it never dedupes either, since a chart marker
    rendered twice at the same pixel is invisible there); dedupe here so
    the clip's overlay never draws two markers/labels on top of each
    other for one spot level."""
    bes: list[float] = []
    for i in range(1, len(curve)):
        a, b = curve[i - 1], curve[i]
        ay, by = a["expiry_value"], b["expiry_value"]
        if (ay <= 0 and by >= 0) or (ay >= 0 and by <= 0):
            dy = by - ay
            if dy == 0:
                continue
            t = -ay / dy
            be = a["spot"] + t * (b["spot"] - a["spot"])
            if not any(abs(be - existing) < 1e-6 for existing in bes):
                bes.append(be)
    return bes


MAX_TRANSITION_LEGS = 4


def _build_order_overlay_rows(order_overlay: list[dict]) -> list[dict]:
    """ORDER-shaped transition rows from real `fo_entry_baselines` fills
    -- the ACTION that caused this frame (side, quantity TRADED, fill
    price), never the resulting position state. `qty` carries the TRADE
    size signed by `side` (never the resultant leg quantity), and
    `avg_cost` carries the fill's own traded price (never a resultant
    average cost) -- deliberately reusing `_build_transition_rows()`'s
    existing dict SHAPE (`symbol`/`qty`/`avg_cost`/`side`/`account`) so
    every downstream reader (`_format_transition_row()`,
    `_draw_transition_overlay()`, any test) keeps working unchanged; a
    `kind: "order"` tag is the only new key, letting the formatter
    render these differently from a position-shaped row.

    `account` is masked via `mask_account()` BEFORE anything leaves this
    function -- the raw account code from `fo_entry_baselines` must never
    reach `_build_frame_figure()`, same guarantee this module's other
    masked-account callers already give."""
    from backend.shared.helpers.utils import mask_account

    rows: list[dict] = []
    for fill in order_overlay[:MAX_TRANSITION_LEGS]:
        side = str(fill.get("side") or "")
        qty = int(fill.get("quantity") or 0)
        signed_qty = qty if side == "BUY" else -qty
        rows.append({
            "symbol": str(fill.get("symbol") or ""),
            "qty": signed_qty,
            "avg_cost": float(fill.get("fill_price") or 0.0),
            "side": side,
            "account": mask_account(str(fill.get("account") or "")),
            "kind": "order",
        })
    extra = len(order_overlay) - MAX_TRANSITION_LEGS
    if extra > 0:
        rows.append({
            "symbol": f"+{extra} more", "qty": None, "avg_cost": None,
            "side": "", "account": "", "kind": "order",
        })
    return rows


def _build_transition_rows(
    changed_legs: list[dict], order_overlay: Optional[list[dict]] = None,
) -> list[dict]:
    """Display-safe rows for the frame's TRANSITION leg(s). Prefers the
    REAL `order_overlay` fill(s) (2026-12-03 addition -- see
    `_build_order_overlay_rows()`) when present; falls back to the
    existing POSITION-shaped `changed_legs` reading EXACTLY as before
    (byte-identical) when `order_overlay` is empty/`None` -- every frame
    from before this feature existed, and any frame with a capture miss,
    keeps today's display unchanged.

    `account` is masked via `mask_account()` BEFORE anything leaves this
    function -- the raw account code must never reach
    `_build_frame_figure()` (same guarantee the rest of this module
    already gives its masked-account callers).

    The overwhelmingly common case is exactly one row (one real trade /
    settlement / devolvement on one symbol). `MAX_TRANSITION_LEGS` is a
    defensive cap only, for the rare day that genuinely touches more than
    one symbol for the same underlying (e.g. two separate fills) -- it is
    never the expected path, and the excess is summarised as one
    '+N more' pseudo-row rather than silently dropped."""
    if order_overlay:
        return _build_order_overlay_rows(order_overlay)

    # Byte-identical to this function's pre-2026-12-03 behaviour -- no
    # `kind` key at all on a position-shaped row (`_format_transition_
    # row()`/`_draw_transition_overlay()` treat a MISSING `kind` as the
    # legacy "position" rendering, never a third literal value here).
    from backend.shared.helpers.utils import mask_account

    rows: list[dict] = []
    for leg in changed_legs[:MAX_TRANSITION_LEGS]:
        qty = int(leg.get("qty") or 0)
        side = "BUY" if qty > 0 else ("SELL" if qty < 0 else "CLOSED")
        rows.append({
            "symbol": str(leg.get("symbol") or ""),
            "qty": qty,
            "avg_cost": float(leg.get("avg_cost") or 0.0),
            "side": side,
            "account": mask_account(str(leg.get("account") or "")),
        })
    extra = len(changed_legs) - MAX_TRANSITION_LEGS
    if extra > 0:
        rows.append({"symbol": f"+{extra} more", "qty": None, "avg_cost": None, "side": "", "account": ""})
    return rows


def render_frame_curve(
    legs: list[dict], changed_legs: Optional[list[dict]] = None,
    entry_spot: Optional[float] = None, order_overlay: Optional[list[dict]] = None,
) -> Optional[dict]:
    """Build one frame's at-expiry payoff curve from its FULL combined
    leg list (`legs`) -- the curve always reflects the whole held book,
    never just whatever changed this frame.

    `legs` carries the lightweight shape `_row_to_leg()`/`_apply_today_fills()`
    produce: `{symbol, qty, avg_cost, exchange, ltp}`. Returns None when
    no leg has a nonzero quantity (nothing to draw) or when none of the
    legs parse as F&O (equity-only -- out of scope for a payoff curve).

    `changed_legs` (default `None`, treated as empty) is the SEPARATE,
    much narrower list of just the leg(s) that actually caused this
    frame's transition (`TimelineFrame.changed_legs`) -- it drives only
    the returned `transition_legs` display rows (via
    `_build_transition_rows()`), never the curve/spot math above, which
    always reads `legs` in full.

    `entry_spot`/`order_overlay` (2026-12-03 addition, both default
    `None`, both from `TimelineFrame`'s own fields of the same name --
    see `_enrich_frames_with_order_overlay()`) are the REAL captured
    data for this frame's transition, when any was found:
      - `order_overlay`, when non-empty, REPLACES `changed_legs` as the
        source `_build_transition_rows()` reads -- the real fill(s)
        (side/qty-traded/fill-price), not the resulting position state.
      - `entry_spot`, when not `None`, overrides the spot resolved below
        ONLY when that resolution was NOT already real (i.e. only ever
        replaces the fabricated strike-mean placeholder; a real futures
        LTP from `_resolve_curve_spot()` always wins).

    Reuses `multileg_payoff_curve()` with `eval_T=None` -- see the module
    docstring's "No fabricated historical volatility" section. Only
    `expiry_value` is ever read from its output; `today_value` (which
    depends on `DEFAULT_IV`) is deliberately never touched.

    When more than one distinct FUT contract is present -- whether from
    a single account's own calendar spread or from combining more than
    one account's legs (see module docstring's "Multi-account
    combining" section) -- the spot anchor is resolved via
    `_select_anchor_future_symbol()`, never by "whichever FUT leg
    iterated last" (see that function's docstring). Leg classification
    and spot resolution are split into `_classify_curve_legs()` /
    `_resolve_curve_spot()` purely to keep this function itself under
    the complexity gate -- no behavioural seam at that split.
    """
    from backend.api.algo.derivatives import multileg_payoff_curve

    classified = _classify_curve_legs(legs)
    if not classified.curve_legs:
        return None

    spot, spot_is_real = _resolve_curve_spot(classified)
    if entry_spot is not None and not spot_is_real:
        spot, spot_is_real = float(entry_spot), True
    if spot is None:
        return None

    curve = multileg_payoff_curve(
        classified.curve_legs, S=spot, span_pct=SPOT_SPAN_PCT, points=CURVE_POINTS, eval_T=None,
    )
    if not curve:
        return None
    curve_for_payload = [{"spot": c["spot"], "expiry_value": c["expiry_value"]} for c in curve]
    return {
        "spot": spot,
        "spot_is_real": spot_is_real,
        "curve": curve_for_payload,
        "active_legs": len(classified.curve_legs),
        "breakevens": _compute_breakevens(curve_for_payload),
        "transition_legs": _build_transition_rows(changed_legs or [], order_overlay),
    }


# Fixed figure-fraction geometry reserved at the bottom of a frame for
# the transition-leg overlay, drawn via `fig.text()` OUTSIDE the plot
# Axes. FIXED regardless of how many rows a given frame actually has
# (almost always exactly one -- see `TimelineFrame.changed_legs`), so
# the plot area's own size never jitters frame-to-frame in the finished
# clip. `_OVERLAY_BAND` is sized to comfortably fit the WORST case --
# the header line plus every row `_build_transition_rows()` can ever
# return (`MAX_TRANSITION_LEGS` real rows + one optional "+N more" row)
# -- never just the common one-row case, so a rare multi-leg transition
# day never has its bottom row clipped off the bottom of the frame.
_OVERLAY_TOP_PAD = 0.02
_OVERLAY_HEADER_H = 0.035
_OVERLAY_ROW_H = 0.028
_OVERLAY_BOTTOM_PAD = 0.02
_OVERLAY_MAX_ROWS = MAX_TRANSITION_LEGS + 1
_OVERLAY_BAND = (
    _OVERLAY_TOP_PAD + _OVERLAY_HEADER_H
    + _OVERLAY_MAX_ROWS * _OVERLAY_ROW_H + _OVERLAY_BOTTOM_PAD
)


def _draw_curve_and_refs(ax, payload: dict) -> None:
    """Plot the expiry curve + zero-P&L reference line. Colours/styles
    are read directly from `OptionsPayoff.svelte`'s own literals, never
    guessed: the expiry curve is `#7dd3fc` dashed (`pathExpiry`, the
    live chart's "Exp P&L" curve -- same label used in the `label=`
    here, so the clip's legend matches the live chart's legend text
    exactly), and the zero-P&L baseline is solid white at 0.25 alpha
    (the live chart's own literal `stroke="rgba(255,255,255,0.25)"` for
    that exact line, not the shared `.chart-grid-zero` CSS token other
    charts use)."""
    xs = [c["spot"] for c in payload["curve"]]
    ys = [c["expiry_value"] for c in payload["curve"]]
    ax.plot(
        xs, ys, color="#7dd3fc", linewidth=1.8, linestyle=(0, (4, 3)),
        alpha=0.9, label="Exp P&L", gid="exp-curve",
    )
    ax.axhline(0, color="white", linewidth=1.1, alpha=0.25, gid="zero-line")


def _draw_breakevens(ax, payload: dict) -> None:
    """Draw every computed breakeven as a vertical marker plus a
    ₹-labelled price -- amber `#fbbf24` dashed, matching
    `OptionsPayoff.svelte`'s own breakeven vertical
    (`stroke="#fbbf24" ... stroke-dasharray="6 3"`). Only the FIRST
    marker carries a `label=`, so the legend shows one "Breakeven" entry
    no matter how many markers this frame draws -- the live chart's own
    legend never advertises a marker count, just the marker kind, and
    it never shows a "Breakeven" entry at all for a frame with none
    (see `_style_axes()`'s legend, which only ever shows what was
    actually drawn)."""
    from matplotlib.transforms import blended_transform_factory

    trans = blended_transform_factory(ax.transData, ax.transAxes)
    for i, be in enumerate(payload.get("breakevens") or []):
        ax.axvline(
            be, color="#fbbf24", linewidth=1.4, alpha=0.65, linestyle=(0, (6, 3)),
            label="Breakeven" if i == 0 else None, gid=f"breakeven-{i}",
        )
        ax.text(
            be, 0.93, f"₹{be:,.0f}", transform=trans, color="#fbbf24",
            fontsize=8, ha="center", va="top",
            bbox={"boxstyle": "round,pad=0.2", "facecolor": "#0b0f14", "edgecolor": "none", "alpha": 0.7},
        )


def _draw_spot_marker(ax, payload: dict) -> None:
    """Vertical spot reference -- cyan `#22d3ee` solid, matching the
    live chart's own current-spot vertical line exactly. The prior
    version of this renderer drew the spot marker amber + dotted, which
    is the SAME colour as the breakeven marker above -- the two were
    visually indistinguishable on a rendered frame. This is a real fix,
    not merely a cosmetic pass."""
    if payload.get("spot_is_real"):
        ax.axvline(
            payload["spot"], color="#22d3ee", linewidth=1.5, alpha=0.65,
            label="Spot", gid="spot-marker",
        )


def _style_axes(ax, payload: dict, *, underlying: str, masked_account: str) -> None:
    """Title/axis/legend chrome. `masked_account` MUST already be
    masked (`mask_account()`) -- rendered verbatim into the title,
    never consulting any other account source (same guarantee the
    pre-existing title logic always carried). The legend only ever
    shows labels actually set on a drawn artist (see
    `_draw_curve_and_refs()` / `_draw_breakevens()` / `_draw_spot_marker()`),
    so it never advertises a marker this frame didn't draw."""
    ax.set_title(
        f"{underlying} — {masked_account} — {payload.get('as_of', '')} "
        f"({payload.get('event_type', '')})",
        color="#e2e8f0", fontsize=13,
    )
    ax.set_xlabel("Spot (approx.)" if not payload.get("spot_is_real") else "Spot", color="#7e97b8")
    ax.set_ylabel("P&L at expiry", color="#7e97b8")
    ax.tick_params(colors="#7e97b8")
    for spine in ax.spines.values():
        spine.set_color("#334155")
    legend = ax.legend(
        loc="upper right", fontsize=8.5, facecolor="#0b0f14", edgecolor="#334155",
        labelcolor="#e2e8f0", framealpha=0.85,
    )
    if legend is not None:
        legend.set_zorder(5)


def _format_transition_row(row: dict) -> str:
    """One monospace display line for a single transition-leg row. The
    '+N more' pseudo-row (`qty is None`) renders as just its own
    `symbol` text. `qty` is ALREADY in contracts, never lots (see
    `_row_to_leg()`'s own docstring) -- labelled plainly "qty" here, not
    "lot", so this overlay can never be misread as a lot count (see
    CLAUDE.md's "Option qty vs lot_size" guard).

    `row.get("kind") == "order"` (2026-12-03 addition, from
    `_build_order_overlay_rows()`) renders the ACTION -- side, quantity
    TRADED, fill price -- e.g. "SELL   40 @ ₹125,001.00". A row with no
    `kind` key at all (every pre-existing position-shaped row) keeps the
    EXACT prior "qty ±N avg ₹X SIDE account" line, byte-identical."""
    if row.get("qty") is None:
        return str(row.get("symbol") or "")
    qty = row["qty"]
    avg = row.get("avg_cost") or 0.0
    if row.get("kind") == "order":
        return (
            f"{row.get('symbol', ''):<16} {row.get('side', ''):<4} {abs(qty):>5d} "
            f"@ ₹{avg:,.2f}  {row.get('account', '')}"
        )
    return (
        f"{row.get('symbol', ''):<16} qty {qty:>+6d}  avg ₹{avg:,.2f}  "
        f"{row.get('side', ''):<6} {row.get('account', '')}"
    )


def _draw_transition_overlay(fig, rows: list[dict]) -> None:
    """Draw the frame's TRANSITION leg(s) -- the one(s) that actually
    caused it (`render_frame_curve()`'s `transition_legs`, already
    masked by `_build_transition_rows()`) -- as plain `fig.text()` lines
    in the bottom margin, OUTSIDE the plot Axes. Deliberately never an
    `ax.table()`: with almost always exactly one row, a couple of text
    lines is simpler and reads more clearly on a 720p video frame than
    a table widget would.

    Header text (2026-12-03) reflects which shape `rows` actually is --
    "Order this frame:" for the real-fill overlay, the EXACT prior
    "Position change this frame:" otherwise. All rows in one call share
    one shape (they come from one `_build_transition_rows()` call), so
    checking the first row is enough."""
    if not rows:
        return
    header_y = _OVERLAY_BAND - _OVERLAY_TOP_PAD
    header_text = "Order this frame:" if rows[0].get("kind") == "order" else "Position change this frame:"
    fig.text(
        0.02, header_y, header_text,
        color="#7e97b8", fontsize=9, fontweight="bold",
        va="top", ha="left", family="monospace",
    )
    for i, row in enumerate(rows):
        y = header_y - _OVERLAY_HEADER_H - i * _OVERLAY_ROW_H
        if y < _OVERLAY_BOTTOM_PAD:
            break  # defensive only -- `_OVERLAY_BAND` is sized for `_OVERLAY_MAX_ROWS`,
            # so this never fires for any row `_build_transition_rows()` can actually return.
        fig.text(
            0.02, y, _format_transition_row(row),
            color="#e2e8f0", fontsize=9.5, va="top", ha="left", family="monospace",
        )


def _build_frame_figure(payload: dict, *, masked_account: str, underlying: str):
    """Build the matplotlib `Figure` for one frame. Extracted from
    `generate_clip_video()` purely so a test can call
    `fig.findobj(matplotlib.text.Text)` and assert no raw account code
    ever reaches a text object — `masked_account` MUST already be
    masked (`mask_account()`); `_style_axes()` renders it verbatim into
    the title and never consults any other account source. The real
    drawing work is split across `_draw_curve_and_refs()` /
    `_draw_breakevens()` / `_draw_spot_marker()` / `_style_axes()` /
    `_draw_transition_overlay()` purely to keep this function itself
    (and each of theirs) under the complexity gate -- no behavioural
    seam at any of those splits."""
    from matplotlib.figure import Figure

    fig = Figure(figsize=(VIDEO_W / 100, VIDEO_H / 100), dpi=100, facecolor="#0b0f14")
    ax = fig.add_subplot(111)
    ax.set_facecolor("#0b0f14")

    _draw_curve_and_refs(ax, payload)
    _draw_breakevens(ax, payload)
    _draw_spot_marker(ax, payload)
    _style_axes(ax, payload, underlying=underlying, masked_account=masked_account)

    # `rect` reserves the SAME bottom band unconditionally, whether or
    # not this particular frame has a transition leg to show there
    # (e.g. the 'seed' frame, which always has `changed_legs == []`) --
    # a conditional rect here would make the plot area a different
    # height on the seed frame vs every frame after it, a visible jump
    # at the first cut that would directly contradict `_OVERLAY_BAND`'s
    # own "FIXED regardless of how many rows" docstring above.
    rows = payload.get("transition_legs") or []
    fig.tight_layout(rect=(0, _OVERLAY_BAND, 1, 1))
    _draw_transition_overlay(fig, rows)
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
