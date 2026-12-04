"""Entry-baseline capture — records the real underlying-market price at
the moment of an F&O (option OR future) fill, for use as a durable
σ-calibration / spot-anchor tier by two downstream consumers:

  1. `positions.py:_enrich_model_day_pnl` — a same-day-opened OPTION leg
     has no `daily_book` settlement baseline to calibrate implied vol
     against; this module's captured rows fill that gap.
  2. `payoff_clip.py` — overlays the REAL order (side/qty/fill price)
     that caused a transition frame, and anchors that frame's chart spot
     marker to the real underlying price at fill time.

See `backend.api.models.FoEntryBaseline`'s own docstring for the full
design rationale (capture-every-fill, read-time side-matching, nullable
spot fields, futures-own-price convention). This module owns both the
write-side capture (`schedule_entry_baseline_capture` / `_capture_one`)
and the read-side batched lookup (`fetch_entry_baseline_rows`), shared by
both consumers so the resolution logic isn't duplicated.

**Capture is never a correctness gate** — every function here is
best-effort: a missed capture degrades a leg to today's existing
null/placeholder behavior in both consumers, nothing more. Nothing in
this module may ever raise out to its caller's hot path.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, date, timezone
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Staleness guard for the OPTION anchor-resolve + quote-fetch step only
# (see module/model docstring) — a capture running this long after the
# real fill can no longer be trusted to represent "the spot at fill
# time". Does NOT apply to a futures fill, which needs no second fetch
# at all (its own `fill_price` IS the underlying reference).
_STALENESS_GUARD_SECONDS = 180.0

# Strong-ref set so a scheduled task isn't garbage-collected mid-await —
# same pattern as `orders_postback.py:_PB_FOLLOWUP_TASKS`.
_ENTRY_BASELINE_TASKS: set = set()


def schedule_entry_baseline_capture(fill_specs: list[dict]) -> None:
    """Fire-and-forget: schedule `_capture_one()` for every spec in
    *fill_specs* and return immediately. Plain SYNC function (mirrors
    `orders_postback.py:_pb_schedule_followup_verify`) — callers that are
    about to close their own DB session, and callers that `await` their
    writer inline, both get a non-blocking schedule either way; nothing
    here ever awaits a capture task itself."""
    for spec in fill_specs or []:
        task = asyncio.create_task(_capture_one(spec))
        _ENTRY_BASELINE_TASKS.add(task)
        task.add_done_callback(_ENTRY_BASELINE_TASKS.discard)


def _cb_resolve_filled_at(spec: dict) -> tuple[Optional[datetime], datetime]:
    """Returns `(real_filled_at_or_None, filled_at_for_storage)`. The
    real value (possibly `None`) is used for the staleness check; the
    storage value falls back to "now" so the NOT NULL `filled_at` column
    always gets a real timestamp even when the caller's own row hadn't
    stamped one yet."""
    real = spec.get("filled_at")
    if isinstance(real, datetime):
        storage = real
    else:
        real = None
        storage = datetime.now(timezone.utc)
    return real, storage


async def _cb_resolve_future_underlying(spec: dict) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """A futures fill's own traded price IS the underlying reference —
    this codebase's own established convention (see
    `positions.py:_model_price_futures_leg`'s "a future's basis to spot
    is assumed constant" docstring, applied there to every exchange, not
    just MCX). No second quote fetch, no staleness gating — the price is
    already in hand from the fill itself."""
    fill_price = spec.get("fill_price")
    if fill_price is None or fill_price <= 0:
        return None, None, None
    return str(spec.get("exchange") or ""), str(spec.get("symbol") or ""), float(fill_price)


async def _cb_resolve_option_underlying(
    spec: dict, real_filled_at: Optional[datetime],
) -> tuple[Optional[str], Optional[str], Optional[float]]:
    """An option fill's underlying anchor + spot, gated by the staleness
    guard. Returns `(None, None, None)` on ANY failure (no anchor, no
    real `filled_at` to verify freshness, stale capture, broker quote
    failure) — the caller still inserts the row with order-shape fields
    populated; only the spot stays NULL."""
    if real_filled_at is None:
        return None, None, None
    now = datetime.now(timezone.utc)
    filled_at_aware = real_filled_at if real_filled_at.tzinfo else real_filled_at.replace(tzinfo=timezone.utc)
    age_s = (now - filled_at_aware).total_seconds()
    if age_s > _STALENESS_GUARD_SECONDS:
        return None, None, None

    from backend.api.algo.derivatives import option_underlying_quote_key

    try:
        u_key = option_underlying_quote_key(str(spec.get("symbol") or ""))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ENTRY-BASELINE] anchor resolve failed for {spec.get('symbol')}: {exc}")
        return None, None, None
    if not u_key or ":" not in u_key:
        return None, None, None
    u_exch, u_sym = u_key.split(":", 1)

    try:
        from backend.brokers.registry import get_market_data_broker
        broker = get_market_data_broker()
        quote = await asyncio.to_thread(broker.quote, [u_key])
        spot = float((quote or {}).get(u_key, {}).get("last_price") or 0.0)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ENTRY-BASELINE] spot quote failed for {u_key}: {exc}")
        return None, None, None
    if spot <= 0:
        return None, None, None
    return u_exch.upper(), u_sym, spot


async def _capture_one(spec: dict) -> None:
    """One qualifying fill's entry-baseline row, fully wrapped in
    try/except — never raises. *spec* is a plain-primitive dict (never a
    bound ORM row — the caller's own DB session may have already closed
    by the time this task runs). Expected keys: `algo_order_id`,
    `account`, `symbol`, `exchange`, `side`, `quantity`, `fill_price`,
    `mode`, `filled_at`, `source`.

    Write-time filter (see module docstring for why there is
    deliberately NO "is this the opening/closing fill" check here):
      1. `mode != "live"` → skip entirely (sim/paper fill prices are
         fabricated; this feature only ever serves real broker fills).
      2. `fill_price <= 0` or `quantity <= 0` → skip (nothing meaningful
         to show or calibrate against).
      3. Parse the symbol; skip if it's neither an option nor a future
         (equity, or unparseable).
      4. Resolve the underlying reference — futures: own `fill_price`,
         no fetch; options: anchor + batched quote, gated by the
         staleness guard. Either may resolve to `(None, None, None)`;
         the row is still inserted with order-shape fields intact.
      5. `INSERT ... ON CONFLICT (algo_order_id) DO NOTHING`.
    """
    try:
        if str(spec.get("mode") or "live") != "live":
            return
        try:
            fill_price = float(spec.get("fill_price") or 0.0)
        except (TypeError, ValueError):
            return
        try:
            quantity = int(spec.get("quantity") or 0)
        except (TypeError, ValueError):
            return
        if fill_price <= 0 or quantity <= 0:
            return

        from backend.api.algo.derivatives import parse_tradingsymbol
        symbol = str(spec.get("symbol") or "")
        try:
            parsed = parse_tradingsymbol(symbol)
        except Exception:
            parsed = None
        if not parsed or parsed.get("kind") not in ("opt", "fut"):
            return

        real_filled_at, filled_at_storage = _cb_resolve_filled_at(spec)

        if parsed.get("kind") == "fut":
            u_exch, u_sym, u_price = await _cb_resolve_future_underlying(spec)
        else:
            u_exch, u_sym, u_price = await _cb_resolve_option_underlying(spec, real_filled_at)

        from backend.api.algo.expiry_freeze import session_date_of
        session_date = session_date_of(filled_at_storage)

        await _cb_insert_row(
            algo_order_id=int(spec["algo_order_id"]),
            account=str(spec.get("account") or ""),
            symbol=symbol,
            exchange=str(spec.get("exchange") or ""),
            side=str(spec.get("side") or "BUY"),
            quantity=quantity,
            fill_price=fill_price,
            underlying_exchange=u_exch,
            underlying_symbol=u_sym,
            underlying_price=u_price,
            filled_at=filled_at_storage,
            session_date=session_date,
            source=str(spec.get("source") or "unknown"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE] capture failed for spec={spec!r}: {exc}")


async def _cb_insert_row(**fields) -> None:
    """`INSERT ... ON CONFLICT (algo_order_id) DO NOTHING` for one
    resolved capture. Extracted so `_capture_one`'s own try/except is the
    single place a DB failure here is swallowed."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.database import async_session
    from backend.api.models import FoEntryBaseline

    async with async_session() as session:
        stmt = pg_insert(FoEntryBaseline).values(**fields)
        stmt = stmt.on_conflict_do_nothing(index_elements=["algo_order_id"])
        await session.execute(stmt)
        await session.commit()


def _eb_row_to_dict(row) -> dict:
    """`FoEntryBaseline` ORM row -> the plain dict both consumers read."""
    return {
        "algo_order_id": row.algo_order_id,
        "account": row.account,
        "symbol": row.symbol,
        "exchange": row.exchange,
        "side": row.side,
        "quantity": int(row.quantity or 0),
        "fill_price": float(row.fill_price) if row.fill_price is not None else None,
        "underlying_exchange": row.underlying_exchange,
        "underlying_symbol": row.underlying_symbol,
        "underlying_price": float(row.underlying_price) if row.underlying_price is not None else None,
        "filled_at": row.filled_at,
        "session_date": row.session_date,
        "source": row.source,
    }


async def fetch_entry_baseline_rows(
    session, keys: set[tuple[str, str, date]],
) -> dict[tuple[str, str, date], list[dict]]:
    """Batched lookup for every `(account, symbol, session_date)` key in
    *keys* — returns ALL matching rows per key (not just the best one;
    callers pick what they need), sorted by `filled_at` DESCENDING
    within each key's list so index `[0]` is always the most recent.

    Deliberately NOT keyed by exchange — a flat→nonzero leg's in-memory
    state dict (`payoff_clip.py:_apply_events_to_state`) seeds a new
    leg's `exchange` as `""`, so an exchange-inclusive key would silently
    miss exactly that primary case. `(account, symbol)` is already a
    sufficiently specific key for F&O tradingsymbols in this codebase
    (`daily_book`'s own unique constraint is `(date, account, kind,
    symbol)` — no exchange either).

    Uses loose SQL `IN` filters on each column (never a single exact
    4-tuple match in SQL) and narrows to the exact tuple in Python —
    same "coarse SQL filter + exact Python re-check" convention this
    module's sibling batched-lookup helpers in `positions.py` already
    use. Returns `{}` (never raises) on any DB error, so a baseline-
    resolution problem degrades to "no entry-baseline tier available",
    never a 500/crash for either consumer."""
    out: dict[tuple[str, str, date], list[dict]] = {}
    if not keys:
        return out
    accounts = sorted({k[0] for k in keys})
    symbols = sorted({k[1] for k in keys})
    sessions = sorted({k[2] for k in keys})

    from sqlalchemy import select
    from backend.api.models import FoEntryBaseline

    try:
        result = await session.execute(
            select(FoEntryBaseline).where(
                FoEntryBaseline.account.in_(accounts),
                FoEntryBaseline.symbol.in_(symbols),
                FoEntryBaseline.session_date.in_(sessions),
            )
        )
        rows = result.scalars().all()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[ENTRY-BASELINE] fetch_entry_baseline_rows query failed: {exc}")
        return out

    grouped: dict[tuple[str, str, date], list] = {}
    for row in rows:
        key = (row.account, row.symbol, row.session_date)
        if key not in keys:
            continue
        grouped.setdefault(key, []).append(row)

    for key, group in grouped.items():
        group.sort(key=lambda r: r.filled_at, reverse=True)
        out[key] = [_eb_row_to_dict(r) for r in group]
    return out
