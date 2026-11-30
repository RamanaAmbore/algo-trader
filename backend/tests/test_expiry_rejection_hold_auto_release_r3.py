"""
R3 audit fix (2026-11-29) — bounded auto-release for the SECONDARY
repeated-rejection hold (`HoldCategory.AGENT_ORDER`,
`chase.py:_ch_hold_on_repeated_rejection`) on an expiry-close chase.

Pre-fix: a released expiry-close row that hit two consecutive price-
shaped rejections fell into this secondary hold with NO auto-release
deadline at all — near close, it just waited for a human, even though
the PRIMARY `EXPIRY_CLOSE` hold already has a bounded deadline
(`_EXPIRY_HOLD_RELEASE_POLICY`).

Covers:
  - `ChaseConfig.rejection_hold_policy`/`rejection_hold_close_time_utc`
    default to `None` — every chase that doesn't opt in is unaffected.
  - `_ch_hold_on_repeated_rejection` resolves and persists `auto_release_at`
    into `hold_json` ONLY when both cfg fields are set; omits it
    otherwise (byte-identical to pre-fix).
  - `expiry.py:_resolve_exchange_close_utc`/`_resolve_segment_close_times`/
    `_close_time_utc_for_exchange` — the module-level extraction usable
    without an `ExpiryEngine` instance.
  - `order_release.py:_chase_released` sets the cfg fields ONLY when
    `rejection_hold_eligible=True` (the EXPIRY_CLOSE release path) —
    never for AGENT_CLOSE or any other category falling through the
    same default handler.
  - `background.py`'s `_AUTO_RELEASE_CATEGORIES`/SQL filter widening —
    an `agent_order` row WITHOUT `auto_release_at` is still never
    auto-released (the Python-level presence check is untouched and
    does the real gating).
"""
from __future__ import annotations

from datetime import datetime, time as dtime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _cfg(**kw):
    from backend.api.algo.chase import ChaseConfig
    defaults = dict(interval_seconds=0, max_attempts=5, exchange="NFO")
    defaults.update(kw)
    return ChaseConfig(**defaults)


def _mock_session(row):
    _result = MagicMock()
    _result.scalar_one_or_none.return_value = row
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=_result)
    mock_session.commit = AsyncMock()
    return mock_session


# ─────────────────────────────────────────────────────────────────────────
# ChaseConfig — new fields default to None (every other chase unaffected)
# ─────────────────────────────────────────────────────────────────────────

def test_chase_config_rejection_hold_fields_default_none():
    cfg = _cfg()
    assert cfg.rejection_hold_policy is None
    assert cfg.rejection_hold_close_time_utc is None


# ─────────────────────────────────────────────────────────────────────────
# _ch_hold_on_repeated_rejection — auto_release_at threading
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_hold_resolves_auto_release_at_when_policy_and_close_time_set():
    from backend.api.algo import chase as m
    from backend.api.algo.order_hold import parse_hold_record

    close_time_utc = datetime.now(timezone.utc).replace(hour=23, minute=55, second=0, microsecond=0)
    cfg = _cfg(
        rejection_hold_policy={"after_min": 10, "floor_tier": "high"},
        rejection_hold_close_time_utc=close_time_utc,
    )
    mock_row = SimpleNamespace(id=50, status="OPEN", detail="", hold_json=None)
    mock_session = _mock_session(mock_row)
    result = m.ChaseResult()

    with patch.object(m, "_async_session", return_value=mock_session), \
         patch.object(m, "_ch_write_order_event", new_callable=AsyncMock), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()):
        await m._ch_hold_on_repeated_rejection(
            result, "ZG0790", "CRUDEOIL26DECFUT", "SELL", 1,
            "OID50", cfg, 50, MagicMock(),
        )

    rec = parse_hold_record(mock_row.hold_json)
    assert rec is not None
    assert rec.get("auto_release_at") is not None, (
        "a cfg with rejection_hold_policy + rejection_hold_close_time_utc "
        "set must resolve a real auto_release_at for the secondary hold"
    )


@pytest.mark.asyncio
async def test_hold_omits_auto_release_at_when_policy_not_set():
    """THE no-regression guard — every chase that does NOT opt in
    (manual, basket, loss-agent, etc.) must get byte-identical pre-fix
    behaviour: no auto_release_at at all."""
    from backend.api.algo import chase as m
    from backend.api.algo.order_hold import parse_hold_record

    cfg = _cfg()  # no rejection_hold_policy/close_time set
    mock_row = SimpleNamespace(id=51, status="OPEN", detail="", hold_json=None)
    mock_session = _mock_session(mock_row)
    result = m.ChaseResult()

    with patch.object(m, "_async_session", return_value=mock_session), \
         patch.object(m, "_ch_write_order_event", new_callable=AsyncMock), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()):
        await m._ch_hold_on_repeated_rejection(
            result, "ZG0790", "NIFTY25CE", "BUY", 50,
            "OID51", cfg, 51, MagicMock(),
        )

    rec = parse_hold_record(mock_row.hold_json)
    assert rec is not None
    assert "auto_release_at" not in rec, (
        "a chase that never opted into rejection_hold_policy must never "
        "get a fabricated auto_release_at"
    )


@pytest.mark.asyncio
async def test_hold_resolver_failure_degrades_to_no_deadline():
    """A malformed policy dict (e.g. close_time present but no
    after_min/before_close_min) resolves to None — the hold still
    stages successfully, just without a deadline, never raising."""
    from backend.api.algo import chase as m
    from backend.api.algo.order_hold import parse_hold_record

    cfg = _cfg(
        rejection_hold_policy={"nonsense_key": 1},
        rejection_hold_close_time_utc=datetime.now(timezone.utc),
    )
    mock_row = SimpleNamespace(id=52, status="OPEN", detail="", hold_json=None)
    mock_session = _mock_session(mock_row)
    result = m.ChaseResult()

    with patch.object(m, "_async_session", return_value=mock_session), \
         patch.object(m, "_ch_write_order_event", new_callable=AsyncMock), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", MagicMock()):
        await m._ch_hold_on_repeated_rejection(
            result, "ZG0790", "NIFTY25CE", "BUY", 50,
            "OID52", cfg, 52, MagicMock(),
        )

    rec = parse_hold_record(mock_row.hold_json)
    assert rec is not None
    assert "auto_release_at" not in rec


# ─────────────────────────────────────────────────────────────────────────
# expiry.py — module-level close-time resolvers
# ─────────────────────────────────────────────────────────────────────────

def test_resolve_segment_close_times_matches_instance_method():
    """The extracted module-level function and the (now thin-wrapper)
    instance method must agree byte-for-byte — this is a pure
    refactor, not a behaviour change."""
    from backend.api.algo.expiry import ExpiryEngine, _resolve_segment_close_times
    from datetime import date

    engine = ExpiryEngine(agent_id=1, agent_slug="test")
    today = date(2026, 12, 15)
    assert engine._parse_segment_close_times(today) == _resolve_segment_close_times(today)


def test_close_time_utc_for_exchange_mcx_vs_nfo():
    from backend.api.algo.expiry import _close_time_utc_for_exchange

    eq = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    mcx = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
    assert _close_time_utc_for_exchange("MCX", eq, mcx) == mcx
    assert _close_time_utc_for_exchange("NCO", eq, mcx) == mcx
    assert _close_time_utc_for_exchange("NFO", eq, mcx) == eq
    assert _close_time_utc_for_exchange("NSE", eq, mcx) == eq


def test_resolve_exchange_close_utc_returns_aware_datetime():
    from backend.api.algo.expiry import _resolve_exchange_close_utc
    from datetime import date

    result = _resolve_exchange_close_utc("MCX", today=date(2026, 12, 15))
    assert result.tzinfo is not None


# ─────────────────────────────────────────────────────────────────────────
# order_release.py — _chase_released only opts in for EXPIRY_CLOSE
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_chase_released_sets_rejection_hold_fields_when_eligible():
    from backend.api.algo import order_release as m

    captured_cfg = {}

    class _FakeCfg:
        def __init__(self):
            self.exchange = None
            self.rejection_hold_policy = None
            self.rejection_hold_close_time_utc = None

    fake_cfg = _FakeCfg()

    def _fake_live_chase_config(level, intent=None, product=None):
        return fake_cfg

    async def _fake_chase_order(**kwargs):
        captured_cfg["cfg"] = kwargs["cfg"]
        return None

    with patch("backend.api.routes.orders_helpers._live_chase_config",
               side_effect=_fake_live_chase_config), \
         patch("backend.api.algo.chase.chase_order", new=AsyncMock(side_effect=_fake_chase_order)), \
         patch("backend.api.algo.chase._ch_mark_chase_inactive"), \
         patch("backend.api.algo.expiry._resolve_exchange_close_utc",
               return_value=datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)):
        await m._chase_released(
            99, "ZG0790", "CRUDEOIL26DECFUT", "MCX", "SELL", 1, "NRML",
            level="high", agent_id=1, rejection_hold_eligible=True,
        )

    assert captured_cfg["cfg"].rejection_hold_policy is not None
    assert captured_cfg["cfg"].rejection_hold_close_time_utc is not None


@pytest.mark.asyncio
async def test_chase_released_leaves_rejection_hold_fields_unset_when_not_eligible():
    """THE scope guard — AGENT_CLOSE (and anything else falling through
    the default release handler) must NOT get the rejection-hold
    deadline treatment."""
    from backend.api.algo import order_release as m

    captured_cfg = {}

    class _FakeCfg:
        def __init__(self):
            self.exchange = None
            self.rejection_hold_policy = None
            self.rejection_hold_close_time_utc = None

    fake_cfg = _FakeCfg()

    def _fake_live_chase_config(level, intent=None, product=None):
        return fake_cfg

    async def _fake_chase_order(**kwargs):
        captured_cfg["cfg"] = kwargs["cfg"]
        return None

    with patch("backend.api.routes.orders_helpers._live_chase_config",
               side_effect=_fake_live_chase_config), \
         patch("backend.api.algo.chase.chase_order", new=AsyncMock(side_effect=_fake_chase_order)), \
         patch("backend.api.algo.chase._ch_mark_chase_inactive"):
        await m._chase_released(
            100, "ZG0790", "RELIANCE", "NSE", "SELL", 10, "CNC",
            level="med", agent_id=1, rejection_hold_eligible=False,
        )

    assert captured_cfg["cfg"].rejection_hold_policy is None
    assert captured_cfg["cfg"].rejection_hold_close_time_utc is None


@pytest.mark.asyncio
async def test_chase_released_resolver_failure_does_not_abort_chase():
    """A close-time resolution failure degrades to no deadline — it
    must never prevent the resumed chase itself from running."""
    from backend.api.algo import order_release as m

    called = {"chase": False}

    class _FakeCfg:
        def __init__(self):
            self.exchange = None
            self.rejection_hold_policy = None
            self.rejection_hold_close_time_utc = None

    def _fake_live_chase_config(level, intent=None, product=None):
        return _FakeCfg()

    async def _fake_chase_order(**kwargs):
        called["chase"] = True
        return None

    with patch("backend.api.routes.orders_helpers._live_chase_config",
               side_effect=_fake_live_chase_config), \
         patch("backend.api.algo.chase.chase_order", new=AsyncMock(side_effect=_fake_chase_order)), \
         patch("backend.api.algo.chase._ch_mark_chase_inactive"), \
         patch("backend.api.algo.expiry._resolve_exchange_close_utc",
               side_effect=RuntimeError("config read failed")):
        await m._chase_released(
            101, "ZG0790", "CRUDEOIL26DECFUT", "MCX", "SELL", 1, "NRML",
            level="high", agent_id=1, rejection_hold_eligible=True,
        )

    assert called["chase"] is True, (
        "a rejection-hold resolver failure must never abort the resumed "
        "chase itself"
    )


# ─────────────────────────────────────────────────────────────────────────
# order_release.py — release_held_order computes is_expiry_close_release
# ─────────────────────────────────────────────────────────────────────────

def test_hold_category_expiry_close_value_matches_rec_gate():
    """Pin the exact string this gate compares against — a silent
    rename of HoldCategory.EXPIRY_CLOSE would otherwise make the gate
    permanently False without any test catching it."""
    from backend.api.algo.order_hold import HoldCategory
    assert HoldCategory.EXPIRY_CLOSE.value == "expiry_close"


# ─────────────────────────────────────────────────────────────────────────
# order_hold.py — the shared constant
# ─────────────────────────────────────────────────────────────────────────

def test_expiry_rejection_hold_release_policy_shape():
    from backend.api.algo.order_hold import EXPIRY_REJECTION_HOLD_RELEASE_POLICY
    assert EXPIRY_REJECTION_HOLD_RELEASE_POLICY == {"after_min": 10, "floor_tier": "high"}


# ─────────────────────────────────────────────────────────────────────────
# background.py — agent_order widening, auto_release_at presence still gates
# ─────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_agent_order_row_without_auto_release_at_is_never_released():
    """THE safety guard — merely widening _AUTO_RELEASE_CATEGORIES must
    NOT auto-release every pre-existing AGENT_ORDER hold. A row whose
    hold_json carries no auto_release_at at all (the common case —
    every chase outside the two R3 opt-in call sites) must still be
    skipped."""
    import json
    from backend.api.background import _agent_close_auto_release_sweep_once

    held_at = datetime.now(timezone.utc).isoformat()
    row = SimpleNamespace(
        id=200, status="HELD", account="ZG0790", symbol="NIFTY25CE",
        exchange="NFO", transaction_type="BUY", quantity=50, agent_id=1,
        hold_json=json.dumps({
            "category": "agent_order", "reason": "x", "price_policy": "CHASE_MED",
            "override": None, "held_at": held_at,
            # no auto_release_at key at all
        }),
    )

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [row]
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_result)

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.algo.order_release.get_release_handler") as mock_handler:
        released = await _agent_close_auto_release_sweep_once(now=datetime.now(timezone.utc))

    assert released == 0
    mock_handler.assert_not_called()


@pytest.mark.asyncio
async def test_agent_order_row_with_due_auto_release_at_is_released():
    """The positive case — an agent_order row carrying a genuine, due
    auto_release_at (the two R3 opt-in call sites' own rows) IS
    released through the normal dispatch."""
    import json
    from backend.api.background import _agent_close_auto_release_sweep_once

    now = datetime.now(timezone.utc)
    held_at = (now.replace(hour=0, minute=0, second=0, microsecond=0)).isoformat()
    past_deadline = (now.replace(hour=0, minute=0, second=0, microsecond=0)).isoformat()
    row = SimpleNamespace(
        id=201, status="HELD", account="ZG0790", symbol="CRUDEOIL26DECFUT",
        exchange="MCX", transaction_type="SELL", quantity=1, agent_id=1,
        hold_json=json.dumps({
            "category": "agent_order", "reason": "x", "price_policy": "CHASE_HIGH",
            "override": None, "held_at": held_at, "auto_release_at": past_deadline,
        }),
    )

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [row]
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.execute = AsyncMock(return_value=mock_result)

    agent_row = SimpleNamespace(id=1, status="active")
    agent_result = MagicMock()
    agent_result.scalar_one_or_none.return_value = agent_row
    agent_session = AsyncMock()
    agent_session.__aenter__ = AsyncMock(return_value=agent_session)
    agent_session.__aexit__ = AsyncMock(return_value=False)
    agent_session.execute = AsyncMock(return_value=agent_result)

    call_count = {"n": 0}

    def _session_factory():
        call_count["n"] += 1
        return mock_session if call_count["n"] == 1 else agent_session

    fake_handler = AsyncMock(return_value={"ok": True, "reason": "released", "status": "OPEN"})

    with patch("backend.api.database.async_session", side_effect=_session_factory), \
         patch("backend.api.algo.order_release.get_release_handler", return_value=fake_handler):
        released = await _agent_close_auto_release_sweep_once(now=now)

    assert released == 1
    fake_handler.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────
# R6 (2026-11-29 audit) — BFO/NCO positions must alert loudly and be
# skipped, never silently misrouted into the MCX instrument list.
# ─────────────────────────────────────────────────────────────────────────

def test_exp_is_unsupported_exchange_detects_bfo_and_nco():
    from backend.api.algo.expiry import _exp_is_unsupported_exchange

    assert _exp_is_unsupported_exchange("BFO") is True
    assert _exp_is_unsupported_exchange("bfo") is True
    assert _exp_is_unsupported_exchange("NCO") is True
    assert _exp_is_unsupported_exchange("NFO") is False
    assert _exp_is_unsupported_exchange("MCX") is False
    assert _exp_is_unsupported_exchange("NSE") is False
    assert _exp_is_unsupported_exchange(None) is False
    assert _exp_is_unsupported_exchange("") is False


def test_fetch_option_positions_skips_bfo_row_loudly():
    """THE R6 regression. A BFO (SENSEX/BANKEX) option row must never
    reach `_get_instrument_info("MCX", ...)` at all — pre-fix it was
    silently misrouted there, missed, and vanished with zero
    visibility. Post-fix: skipped BEFORE the instrument lookup, with a
    loud CRITICAL log."""
    import pandas as pd
    from backend.api.algo.expiry import ExpiryEngine

    df = pd.DataFrame([{
        "exchange": "BFO", "tradingsymbol": "SENSEX26DEC85000CE",
        "quantity": 10, "product": "NRML", "account": "ZG0790",
    }])

    engine = ExpiryEngine()
    with patch("backend.api.algo.expiry.broker_apis.fetch_positions", return_value=[df]), \
         patch.object(engine, "_get_instrument_info") as mock_lookup, \
         patch("backend.api.algo.expiry.logger") as mock_logger:
        result = engine._fetch_option_positions()

    assert result == [], "a BFO row must never be classified or returned"
    mock_lookup.assert_not_called(), (
        "a BFO row must be skipped BEFORE the instrument-exchange "
        "lookup — never misrouted into the MCX instrument list"
    )
    mock_logger.critical.assert_called_once()
    assert "BFO" in mock_logger.critical.call_args[0][0]
    assert "SENSEX26DEC85000CE" in mock_logger.critical.call_args[0][0]


def test_fetch_future_positions_skips_nco_row_loudly():
    """Same guard, the futures-fetch sibling, NCO exchange."""
    import pandas as pd
    from backend.api.algo.expiry import ExpiryEngine

    df = pd.DataFrame([{
        "exchange": "NCO", "tradingsymbol": "SOMENCOFUT",
        "quantity": 5, "product": "NRML", "account": "ZG0790",
    }])

    engine = ExpiryEngine()
    with patch("backend.api.algo.expiry.broker_apis.fetch_positions", return_value=[df]), \
         patch.object(engine, "_get_instrument_info") as mock_lookup, \
         patch("backend.api.algo.expiry.logger") as mock_logger:
        result = engine._fetch_future_positions()

    assert result == []
    mock_lookup.assert_not_called()
    mock_logger.critical.assert_called_once()
    assert "NCO" in mock_logger.critical.call_args[0][0]


def test_fetch_option_positions_still_processes_a_normal_nfo_sibling_row():
    """Scope guard: the BFO skip must not collaterally affect a
    perfectly normal NFO row in the SAME batch."""
    import pandas as pd
    from datetime import date as _date
    from backend.api.algo.expiry import ExpiryEngine

    df = pd.DataFrame([
        {"exchange": "BFO", "tradingsymbol": "SENSEX26DEC85000CE",
         "quantity": 10, "product": "NRML", "account": "ZG0790"},
        {"exchange": "NFO", "tradingsymbol": "NIFTY26DEC25000CE",
         "quantity": 50, "product": "NRML", "account": "ZG0790"},
    ])
    fake_inst = {
        "tradingsymbol": "NIFTY26DEC25000CE", "instrument_type": "CE",
        "name": "NIFTY", "strike": 25000.0, "expiry": _date(2026, 12, 31),
    }

    engine = ExpiryEngine()
    with patch("backend.api.algo.expiry.broker_apis.fetch_positions", return_value=[df]), \
         patch.object(engine, "_get_instrument_info",
                       side_effect=lambda exch, sym: fake_inst if exch == "NFO" else None), \
         patch("backend.api.algo.expiry.logger") as mock_logger:
        result = engine._fetch_option_positions()

    assert len(result) == 1
    assert result[0].tradingsymbol == "NIFTY26DEC25000CE"
    mock_logger.critical.assert_called_once()  # only for the BFO row
