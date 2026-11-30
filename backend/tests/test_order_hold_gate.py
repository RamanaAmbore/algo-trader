"""Expiry-close gate: held by default, released only by the global setting."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.algo import order_hold_gate as gate
from backend.api.algo.order_hold import HoldCategory, parse_hold_record


def test_expiry_close_held_by_default(monkeypatch):
    monkeypatch.setattr(gate, "get_bool", lambda key, default=False: default)
    assert gate.expiry_close_held() is True


def test_expiry_close_released_when_setting_on(monkeypatch):
    monkeypatch.setattr(gate, "get_bool",
                        lambda key, default=False: True if key == gate.EXPIRY_CLOSE_RELEASED_KEY else default)
    assert gate.expiry_close_held() is False


def test_record_held_order_returns_none_on_db_failure(monkeypatch):
    import backend.api.database as db

    class _Boom:
        def __call__(self):
            raise RuntimeError("db down")

    monkeypatch.setattr(db, "async_session", _Boom())
    out = asyncio.run(gate.record_held_order(
        HoldCategory.EXPIRY_CLOSE,
        account="ZG0790", symbol="CRUDEOIL26OCT8600CE", exchange="MCX",
        side="SELL", qty=200, product="NRML", reason="test"))
    assert out is None


# `test_cutoff_is_close_minus_default_lead_nfo` / `test_cutoff_uses_
# mcx_lead_default` / `test_before_cutoff_true_until_cutoff` removed
# (2026-11-24, audit finding #17) — exercised the now-deleted
# `cutoff_for()`/`before_cutoff()`, confirmed to have zero live
# callers.


# test_template_exit_held_by_default removed (Bracket/Template-GTT
# removal, T3.1, 2026-11) — order_hold_gate.template_exit_held was deleted.


# ── held_for: generic hold-check, exact parity with the specific wrapper ──

def test_held_for_expiry_close_matches_specific_wrapper(monkeypatch):
    monkeypatch.setattr(gate, "get_bool", lambda key, default=False: default)
    assert gate.held_for(HoldCategory.EXPIRY_CLOSE) is True
    monkeypatch.setattr(gate, "get_bool",
                        lambda key, default=False: True if key == gate.EXPIRY_CLOSE_RELEASED_KEY else default)
    assert gate.held_for(HoldCategory.EXPIRY_CLOSE) is False


# test_held_for_template_exit_matches_specific_wrapper removed (Bracket/
# Template-GTT removal, T3.1, 2026-11) — order_hold_gate.template_exit_held
# was deleted; held_for()'s own override-vs-switch precedence is covered
# generically by test_held_for_expiry_close_matches_specific_wrapper above.


def test_held_for_queries_the_categorys_own_released_key(monkeypatch):
    """held_for must build 'hold.<category>_released', not a stringified
    enum repr — regression guard against f-string-ing the Enum member
    itself instead of `.value`. Uses AGENT_ORDER as the second category
    (TEMPLATE_EXIT no longer exists — Bracket/Template-GTT removal, T3.1,
    2026-11) — any second HoldCategory member proves the same thing."""
    seen_keys = []

    def _get_bool(key, default=False):
        seen_keys.append(key)
        return default

    monkeypatch.setattr(gate, "get_bool", _get_bool)
    gate.held_for(HoldCategory.EXPIRY_CLOSE)
    assert seen_keys[-1] == gate.EXPIRY_CLOSE_RELEASED_KEY
    gate.held_for(HoldCategory.AGENT_ORDER)
    assert seen_keys[-1] == "hold.agent_order_released"


# ── record_held_order: generic hold-creation, parameterised by category ──────

def _mock_session_for_insert():
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.add = MagicMock()

    # `record_held_order`'s dedup guard (2026-10-29) does
    # `(await s.execute(select(...).with_for_update())).scalars().first()`
    # BEFORE the insert. SQLAlchemy's real `AsyncSession.execute()` is
    # awaited but returns a plain sync `Result` — `.scalars()`/`.first()`
    # are sync calls on it. A bare `AsyncMock()`'s child attributes are
    # themselves `AsyncMock` recursively, so `result.scalars()` would
    # return a coroutine (not a value) and `.first()` would fail on it.
    # Build the execute-result chain as plain `MagicMock` so it mirrors
    # the real sync `Result` shape; "no existing HELD row" (`None`) is
    # the correct simulation for every test here — none of them are
    # exercising the dedup-hit path.
    _scalars = MagicMock()
    _scalars.first.return_value = None
    _result = MagicMock()
    _result.scalars.return_value = _scalars
    mock_session.execute = AsyncMock(return_value=_result)

    async def _commit():
        # Simulate the DB assigning a primary key on commit/flush, the
        # way the real AsyncSession would for an autoincrement PK.
        for call in mock_session.add.call_args_list:
            call.args[0].id = 123

    mock_session.commit = _commit
    return mock_session


def test_record_held_order_creates_row_with_requested_category_expiry_close(monkeypatch):
    mock_session = _mock_session_for_insert()
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock):
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="expiry close"))

    assert row_id == 123
    created = mock_session.add.call_args.args[0]
    rec = parse_hold_record(created.hold_json)
    assert rec["category"] == "expiry_close"
    assert rec["price_policy"] == "CHASE_MED"
    assert created.status == "HELD"


def test_record_held_order_creates_row_with_requested_category_agent_order(monkeypatch):
    mock_session = _mock_session_for_insert()
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock):
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.AGENT_ORDER, account="ZJ6294", symbol="NIFTY24APR25000CE",
            exchange="NFO", side="BUY", qty=50, product="NRML", reason="repeated rejection",
            price_policy="n/a"))

    assert row_id == 123
    created = mock_session.add.call_args.args[0]
    rec = parse_hold_record(created.hold_json)
    assert rec["category"] == "agent_order"
    assert rec["price_policy"] == "n/a"


def test_record_held_order_detail_uses_pending_not_held(monkeypatch):
    """2026-11 'Pending' rename — the template-exit-hold mechanism's own
    vocabulary ('HELD' collides with the unrelated covered-call feature's
    'Held' label). `record_held_order`'s AlgoOrder.detail must read
    'Pending: {reason}', never the old 'HELD: {reason}'."""
    mock_session = _mock_session_for_insert()
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock):
        asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="expiry close"))

    created = mock_session.add.call_args.args[0]
    assert created.detail == "Pending: expiry close"
    assert "HELD" not in created.detail


# test_hold_template_exit_write_event_message_uses_pending_not_held
# removed (Bracket/Template-GTT removal, T3.1, 2026-11) —
# order_hold_gate.hold_template_exit was deleted.


def test_record_held_order_dedup_returns_existing_row_id_without_inserting(monkeypatch):
    """2026-10-29 audit fix — up to 3 independent sources (legacy bg-expiry
    task, its own 30-min re-scan, and the new expiry-day-itm-auto-close
    agent) can legitimately try to hold the SAME leg. The second caller
    must get back the FIRST caller's existing HELD row id, not insert a
    duplicate — see the function's own docstring for why a duplicate is
    a real double-close hazard, not just noise."""
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.add = MagicMock()

    _existing_row = MagicMock(id=456, detail="HELD: already staged")
    _scalars = MagicMock()
    _scalars.first.return_value = _existing_row
    _result = MagicMock()
    _result.scalars.return_value = _scalars
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()

    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="expiry close"))

    assert row_id == 456
    mock_session.add.assert_not_called()
    mock_write.assert_not_called()


def _dedup_session(existing_row):
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()
    _scalars = MagicMock()
    _scalars.first.return_value = existing_row
    _result = MagicMock()
    _result.scalars.return_value = _scalars
    mock_session.execute = AsyncMock(return_value=_result)
    return mock_session


def test_record_held_order_tightens_a_looser_existing_deadline(monkeypatch):
    """Audit finding #10 (2026-11-24): a second category's close for the
    SAME leg must never be silently absorbed with the wrong (looser)
    deadline — dedup stays identity-only (no HoldCategory filter, per
    the function's own docstring), but a tighter incoming deadline must
    win."""
    from datetime import datetime, timedelta, timezone
    import json as _json
    held_at = datetime.now(timezone.utc)
    looser_deadline = held_at + timedelta(minutes=30)
    existing_hold_json = _json.dumps({
        "category": "expiry_close", "reason": "expiry close",
        "price_policy": "CHASE_HIGH", "override": None,
        "held_at": held_at.isoformat(),
        "auto_release_at": looser_deadline.isoformat(),
    }, sort_keys=True)
    existing_row = MagicMock(id=777, detail="HELD: expiry close", hold_json=existing_hold_json)
    mock_session = _dedup_session(existing_row)

    tighter_deadline = held_at + timedelta(minutes=5)
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.AGENT_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="exit-tp-90 close",
            auto_release_at=tighter_deadline,
        ))

    assert row_id == 777
    mock_session.add.assert_not_called()
    rec = parse_hold_record(existing_row.hold_json)
    assert rec["auto_release_at"] == tighter_deadline.isoformat()
    assert rec["category"] == "expiry_close", "the ORIGINAL row's own category is never changed"
    mock_write.assert_called_once()


def test_record_held_order_never_widens_an_existing_tighter_deadline(monkeypatch):
    from datetime import datetime, timedelta, timezone
    import json as _json
    held_at = datetime.now(timezone.utc)
    tighter_deadline = held_at + timedelta(minutes=5)
    existing_hold_json = _json.dumps({
        "category": "agent_close", "reason": "exit-tp-90 close",
        "price_policy": "CHASE_MED", "override": None,
        "held_at": held_at.isoformat(),
        "auto_release_at": tighter_deadline.isoformat(),
    }, sort_keys=True)
    existing_row = MagicMock(id=778, detail="HELD: exit-tp-90", hold_json=existing_hold_json)
    mock_session = _dedup_session(existing_row)

    looser_deadline = held_at + timedelta(minutes=30)
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="expiry close",
            auto_release_at=looser_deadline,
        ))

    assert row_id == 778
    rec = parse_hold_record(existing_row.hold_json)
    assert rec["auto_release_at"] == tighter_deadline.isoformat(), \
        "a looser incoming deadline must never widen an existing tighter one"
    mock_write.assert_not_called()


def test_record_held_order_same_category_dedup_is_unaffected(monkeypatch):
    """The ordinary same-category re-fire case (the original 2026-10-29
    fix this dedup exists for) must stay a pure no-op — no tightening
    logic runs when the absorbing call is the SAME category."""
    from datetime import datetime, timedelta, timezone
    import json as _json
    held_at = datetime.now(timezone.utc)
    deadline = held_at + timedelta(minutes=30)
    existing_hold_json = _json.dumps({
        "category": "expiry_close", "reason": "expiry close",
        "price_policy": "CHASE_HIGH", "override": None,
        "held_at": held_at.isoformat(), "auto_release_at": deadline.isoformat(),
    }, sort_keys=True)
    existing_row = MagicMock(id=779, detail="HELD: expiry close", hold_json=existing_hold_json)
    mock_session = _dedup_session(existing_row)

    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)
    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=200, product="NRML", reason="expiry close",
            auto_release_at=held_at + timedelta(minutes=1),
        ))

    assert row_id == 779
    mock_write.assert_not_called()
    mock_session.commit.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────
# R5 (2026-11-29 audit fix) — `product` IS part of the dedup match, unlike
# category. Two different products on the same (account, symbol, exchange,
# side) are genuinely separate positions and must get independent HELD
# rows, never one absorbed into the other's.
# ─────────────────────────────────────────────────────────────────────────

def _extract_eq_where_params(stmt) -> dict:
    """Walk a `select(...).where(col == val, ...)` statement's WHERE
    clause and return {column_key: bound_value} — used so the fake
    session below can filter on the SAME predicate `record_held_order`
    actually issues, rather than ignoring it like `_dedup_session`
    above (which returns one canned row regardless of WHERE content —
    fine for the pre-existing tests, but would make a product-dimension
    test vacuously true)."""
    out: dict = {}

    def _walk(clause):
        if hasattr(clause, "clauses"):
            for sub in clause.clauses:
                _walk(sub)
            return
        try:
            out[clause.left.key] = clause.right.value
        except AttributeError:
            pass

    _walk(stmt.whereclause)
    return out


def _product_aware_dedup_session(existing_rows: list):
    """Fake session whose `execute()` filters `existing_rows` (plain
    dicts) by the REAL WHERE-clause params of the SELECT
    `record_held_order` issues, returning the first match as a
    MagicMock row — or None when nothing matches."""
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()

    async def _execute(stmt):
        params = _extract_eq_where_params(stmt)
        match = None
        for row in existing_rows:
            if all(row.get(k) == v for k, v in params.items()):
                match = row
                break
        result = MagicMock()
        scalars = MagicMock()
        scalars.first.return_value = (
            MagicMock(id=match["id"], detail=match.get("detail", ""),
                      hold_json=match.get("hold_json"))
            if match is not None else None
        )
        result.scalars.return_value = scalars
        return result

    mock_session.execute = AsyncMock(side_effect=_execute)
    return mock_session


def test_record_held_order_dedup_is_product_aware_two_products_get_two_rows(monkeypatch):
    """A symbol held under BOTH NRML and MIS must get TWO independent
    HELD rows — the NRML leg's existing row must never absorb the MIS
    leg's close (and vice versa)."""
    existing_nrml_row = {
        "id": 501, "account": "ZG0790", "symbol": "CRUDEOIL26OCT8600CE",
        "exchange": "MCX", "transaction_type": "SELL", "product": "NRML",
        "status": "HELD", "detail": "HELD: NRML leg", "hold_json": None,
    }
    mock_session = _product_aware_dedup_session([existing_nrml_row])
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)

    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        # The MIS leg (DIFFERENT product, same everything else) must NOT
        # find the NRML row — add() must be called, a genuinely new row
        # inserted (its id comes from the ORM-assigned row.id after
        # commit, which this fake session doesn't model — asserting
        # `add` was called, and that NO existing row was absorbed, is
        # the correct-level assertion here).
        mock_session.add.side_effect = lambda row: setattr(row, "id", 999)
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=5, product="MIS", reason="expiry close"))

    assert row_id == 999, "MIS leg must insert a genuinely new row, not absorb the NRML one"
    mock_session.add.assert_called_once()
    mock_write.assert_called_once()  # "held" timeline event for the new row


def test_record_held_order_dedup_still_absorbs_same_product_re_fire(monkeypatch):
    """Regression guard: the ORIGINAL 2026-10-29 same-product re-fire
    case (three sources legitimately trying to hold the identical leg)
    must still dedup to the existing row — this fix narrows the match
    by product, it does not remove the dedup itself."""
    existing_nrml_row = {
        "id": 501, "account": "ZG0790", "symbol": "CRUDEOIL26OCT8600CE",
        "exchange": "MCX", "transaction_type": "SELL", "product": "NRML",
        "status": "HELD", "detail": "HELD: NRML leg", "hold_json": None,
    }
    mock_session = _product_aware_dedup_session([existing_nrml_row])
    monkeypatch.setattr("backend.api.database.async_session", lambda: mock_session)

    with patch("backend.api.algo.order_events.write_event", new_callable=AsyncMock) as mock_write:
        row_id = asyncio.run(gate.record_held_order(
            HoldCategory.EXPIRY_CLOSE, account="ZG0790", symbol="CRUDEOIL26OCT8600CE",
            exchange="MCX", side="SELL", qty=5, product="NRML", reason="expiry close"))

    assert row_id == 501
    mock_session.add.assert_not_called()
    mock_write.assert_not_called()


