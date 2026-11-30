"""Gate for automated closes: record a held order instead of sending it."""
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_bool

from backend.api.algo.order_hold import HoldCategory, effective_hold, hold_record, parse_hold_record

logger = get_logger(__name__)

EXPIRY_CLOSE_RELEASED_KEY = "hold.expiry_close_released"
# `TEMPLATE_EXIT_RELEASED_KEY` removed (Bracket/Template-GTT removal,
# T3.6, 2026-11) — `backend/api/routes/admin.py`'s `/admin/settings`
# toggle that read/wrote this settings key by name is removed in the
# same commit. It was already functionally inert: nothing in this
# module checked it, since `template_exit_held()` (the only reader) was
# removed along with `HoldCategory.TEMPLATE_EXIT` in T3.1. The orphaned
# `hold.template_exit_released` settings row itself is auto-pruned by
# `seed_settings()`'s existing `_prune_retired_keys()` sweep once the
# seed tuple is removed from `settings.py:SEEDS` (same commit) — no
# dedicated migration needed.


def held_for(category: HoldCategory, override: bool | None = None) -> bool:
    """Generic hold-check for any `HoldCategory`.

    A per-order override wins when given. Otherwise the category's own
    global release switch (`hold.<category>_released`) decides, and the
    default is held. `expiry_close_held()` is a thin wrapper over this
    for the one category that existed before this was generalised —
    kept so existing callers/tests that monkeypatch it by name keep
    working unchanged.
    """
    released = get_bool(f"hold.{category.value}_released", False)
    return effective_hold(category, override, {category.value: released})


def expiry_close_held() -> bool:
    """True when expiry closes must be held (global default is held)."""
    return held_for(HoldCategory.EXPIRY_CLOSE, None)


async def record_held_order(category: HoldCategory, *, account: str, symbol: str,
                            exchange: str, side: str, qty: int, product: str,
                            reason: str, price_policy: str = "CHASE_MED",
                            agent_id: "int | None" = None,
                            auto_release_at: "datetime | None" = None) -> int | None:
    """Persist one HELD AlgoOrder for any hold category. Returns the row id.

    `auto_release_at` (Sprint 3, generic auto-release infra, reused by
    any future `Agent.require_release` category — not only `AGENT_CLOSE`)
    — an absolute UTC timestamp, already computed by the CALLER (e.g.
    `held_at_for_deadline + timedelta(minutes=agent.release_timeout_
    minutes)`), snapshotted onto `hold_json` via `hold_record()`. `None`
    (the default) means "never auto-releases, stays held until an
    explicit operator action". This function never derives the value
    itself and never re-reads a live `Agent.release_timeout_minutes` —
    see `hold_record()`'s own docstring for why that matters.

    Generic form of the old `record_held_close` (which held one and only one
    category, `EXPIRY_CLOSE`, hardcoded). See the module docstring in
    `order_release.py` for how to wire up a new category end to end.

    `agent_id` — the firing agent's row id, when the caller is an agent
    action (e.g. ExpiryEngine, fired by expiry-day-*-itm-auto-close). Persisted
    on the row so a later release's resumed chase correctly labels its
    failure alerts "Agent"/"Agent Bracket" instead of defaulting to "Manual"
    — see `alert_utils._classify_order_origin_label`.

    Dedup guard (2026-10-29 audit fix): on the expiry-close path alone,
    up to three independent sources can legitimately try to hold the
    SAME leg — the legacy prod-only `bg-expiry` background task, its own
    30-min re-scan loop, and the agent-engine's `expiry-day-itm-auto-
    close`. Without a check here each one wrote its own HELD row for the
    same (account, symbol, exchange, side, product); `release_held_order`
    only verifies the live position still matches the HELD qty before
    chasing, which a SECOND duplicate row also still passes (the
    position hasn't moved yet, since the first chase hasn't filled) —
    releasing both placed two real closes, the second of which flips the
    position. Before inserting, this now locks and returns the id of an
    existing not-yet-resolved HELD row for the same (account, symbol,
    exchange, side, product) instead of creating a second one. Category
    is deliberately NOT part of the match — two different categories
    holding the exact same leg+side+product is the same real-world
    hazard this guard exists to prevent, not a legitimate distinct case.

    `product` IS part of the match (2026-11-29 fix, audit finding R5) —
    unlike category, two DIFFERENT products on the same leg+side are
    genuinely separate positions on the broker's own books (e.g. a
    symbol held under both NRML and MIS produces two independent
    `OptionPosition` rows in `expiry.py`). Without this, the second
    product's call here found the first product's existing HELD row and
    returned ITS id instead of creating a genuinely separate hold — the
    second product's close was silently absorbed into the first's row
    and never itself staged, even once the companion
    `_exp_leg_in_flight_this_session()` in-flight guard (above this
    call, in `close_positions()`'s loop) was ALSO made product-aware.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder

    held_at = datetime.now(timezone.utc)
    try:
        async with async_session() as s:
            existing = (await s.execute(
                select(AlgoOrder)
                .where(
                    AlgoOrder.account == account,
                    AlgoOrder.symbol == symbol,
                    AlgoOrder.exchange == exchange,
                    AlgoOrder.transaction_type == side,
                    AlgoOrder.product == product,
                    AlgoOrder.status == "HELD",
                )
                .with_for_update()
            )).scalars().first()
            if existing is not None:
                logger.info(
                    f"[HOLD] {category.value} held: {side} {qty} {symbol} "
                    f"acct={account} already has a HELD row id={existing.id} "
                    f"({existing.detail!r}) — not creating a duplicate"
                )
                # 2026-11-24 fix (audit finding #10): the dedup above is
                # deliberately identity-only (no HoldCategory filter —
                # see this function's own docstring). That means a
                # SECOND category's close for the same leg is silently
                # absorbed into the FIRST category's existing row,
                # inheriting its deadline. Left as-is, a tighter
                # auto_release_at from the absorbing call (e.g. a 5-min
                # exit-tp deadline landing on a 30-min expiry-close row)
                # would be silently lost. Never WIDEN the window, only
                # ever tighten it — and always surface the cross-
                # category absorption, since the operator reviewing the
                # row has no other way to know a second category's
                # close landed on it too.
                existing_rec = parse_hold_record(existing.hold_json) or {}
                existing_category = existing_rec.get("category")
                if existing_category != category.value and auto_release_at is not None:
                    from datetime import datetime as _dt
                    existing_deadline_raw = existing_rec.get("auto_release_at")
                    existing_deadline = None
                    if existing_deadline_raw:
                        try:
                            existing_deadline = _dt.fromisoformat(existing_deadline_raw)
                            if existing_deadline.tzinfo is None:
                                existing_deadline = existing_deadline.replace(tzinfo=timezone.utc)
                        except (TypeError, ValueError):
                            existing_deadline = None
                    if existing_deadline is None or auto_release_at < existing_deadline:
                        existing_rec["auto_release_at"] = auto_release_at.isoformat()
                        import json as _json
                        existing.hold_json = _json.dumps(existing_rec, sort_keys=True)
                        logger.warning(
                            f"[HOLD] {symbol} acct={account}: row id={existing.id} "
                            f"(category={existing_category}) deadline tightened to "
                            f"{auto_release_at.isoformat()} by a {category.value} "
                            f"close for the same leg"
                        )
                        await s.commit()
                        from backend.api.algo.order_events import write_event
                        await write_event(
                            existing.id, "held",
                            f"Pending: {category.value} close for the same leg "
                            f"tightened the auto-release deadline to "
                            f"{auto_release_at.isoformat()}",
                            {"absorbed_category": category.value},
                        )
                return existing.id
            row = AlgoOrder(
                account=account, symbol=symbol, exchange=exchange,
                transaction_type=side, quantity=qty, product=product,
                initial_price=None, status="HELD", engine="live", mode="live",
                broker_order_id="", detail=f"Pending: {reason}", agent_id=agent_id,
                hold_json=hold_record(category, reason, price_policy, None, held_at,
                                      auto_release_at=auto_release_at),
            )
            s.add(row)
            await s.commit()
            row_id = row.id
        logger.info(f"[HOLD] {category.value} held: {side} {qty} {symbol} acct={account} id={row_id}")
        from backend.api.algo.order_events import write_event
        await write_event(row_id, "held", f"Pending: {side} {qty} {symbol} ({reason})", {"reason": reason})
        return row_id
    except Exception as e:
        logger.error(f"[HOLD] could not record held order ({category.value}) for {symbol}: {e}")
        return None


# `template_exit_override`/`hold_template_exit` removed (Bracket/
# Template-GTT removal, T3.1, 2026-11) — both served only the deleted
# fill-triggered template-attach pipeline
# (`backend/api/algo/template_attach.py`) and `order_release.py`'s
# now-deleted `release_template_exit`. `AlgoOrder.template_hold_override`
# stays in the DB schema (schema drop is a later sub-sprint).


# `_CLOSE_HM`/`cutoff_for()`/`before_cutoff()` removed (2026-11-24,
# audit finding #17) — confirmed via grep to have zero live callers.
# The real pre-close lead time is the hardcoded `CLOSE_LEAD_MINUTES`
# constant in `grammar_tokens/metric_is_expiry_preclose_close_window.py`;
# `expiry-day-itm-auto-close`'s own condition gates timing, not a
# second, independently-configured gate inside the action (see that
# action's own docstring, actions_live.py, for why `before_cutoff()`
# was deliberately removed from its call path on 2026-10-29). The
# `hold.lead_minutes_mcx`/`hold.lead_minutes_nfo` settings these
# functions read are retired alongside them (settings.py, admin.py).
