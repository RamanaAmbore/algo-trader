"""
D1 regression — the expiry pre-close/auto-close CONDITION-GATE resolvers must
resolve each row's REAL per-contract expiry from the instruments cache, never
trust `parse_tradingsymbol()`'s approximate monthly-expiry guess, for the
"is this symbol expiring today" decision.

Audit finding (2026-11-29): `_is_exchange_expiring_exactly_today()`
(`metric_is_expiry_preclose_alert_window.py`) and
`_scope_positions_expiring_today()` (`scope_positions_expiring_today.py`) used
to compare `ctx.now` against `parse_tradingsymbol(sym)['expiry']` directly —
the parser's own best-effort approximation (documented in
`derivatives.py:parse_tradingsymbol`'s own docstring as "best-effort for
monthly"). `ExpiryEngine.scan_positions()` (`expiry.py:945`) filters on the
REAL instrument expiry read from the instruments cache. When the two disagree
— the normal case for MCX options whose real expiry doesn't fall on the
parser's assumed weekday — the condition gate and the real scan can disagree
on which calendar day is "expiry day" for a given symbol, which the pre-close
alert, the auto-close action AND the morning preview (all three gate on
`_is_exchange_expiring_exactly_today` / `_expiry_preclose_exchanges`) must
never do.

Confirmed real-vs-approximate divergence used throughout this file (same
fixture value `test_mcx_bimonthly_option_underlying_spot_key.py` uses,
confirmed live on prod per the CLAUDE.md "MCX option-to-future resolution"
entry): GOLD's real December 2026 option expiry is 2026-12-31 (confirmed via
live instruments-cache sweep + put-call parity); `parse_tradingsymbol()`'s
approximation (`_last_friday(2026, 12)`) is 2026-12-25 — six days earlier.

Fix: both resolvers now call `grammar._real_expiry_date_for_symbol(sym)`
first — the SAME O(1), pure, never-fetches-or-blocks lookup mechanism
`expiry.py:_mcx_devolvement_future_symbol` already uses
(`cache.peek_stale("instruments")` + `_instrument_index(items).get(sym)`) —
and fall back to the parser's approximate date only on a genuine cache miss.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from backend.api.algo.agent_evaluator import Context
from backend.api.algo.derivatives import parse_tradingsymbol
from backend.api.algo.grammar import _real_expiry_date_for_symbol
from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
    _is_exchange_expiring_exactly_today,
)
from backend.api.algo.grammar_tokens.scope_positions_expiring_today import (
    _scope_positions_expiring_today,
)

# The exact divergence this file exercises throughout.
_GOLD_SYMBOL = "GOLD26DEC125000CE"
_GOLD_APPROX_EXPIRY = date(2026, 12, 25)   # parser's "last Friday of Dec" guess
_GOLD_REAL_EXPIRY = date(2026, 12, 31)     # confirmed-live real expiry


def _fake_instruments_cache(items):
    return SimpleNamespace(items=items)


def _gold_instrument(expiry_iso: str = "2026-12-31") -> SimpleNamespace:
    return SimpleNamespace(s=_GOLD_SYMBOL, u="GOLD", e="MCX", t="CE", x=expiry_iso)


def _ctx(*, position_rows=None, now=None) -> Context:
    return Context(
        sum_positions=pd.DataFrame(),
        position_rows=position_rows or [],
        spot_prices={},
        now=now or datetime.now(timezone.utc),
    )


def test_fixture_confirms_a_genuine_divergence_exists():
    """Sanity check on the fixture itself — if the parser's approximation
    ever changed to agree with the real expiry, every other assertion in
    this file would pass trivially and stop proving anything. Pin the
    divergence explicitly."""
    parsed = parse_tradingsymbol(_GOLD_SYMBOL)
    assert parsed["expiry"] == _GOLD_APPROX_EXPIRY
    assert parsed["expiry"] != _GOLD_REAL_EXPIRY


# ── `_real_expiry_date_for_symbol` (grammar.py) — the shared helper ──────

def test_real_expiry_lookup_prefers_cache_over_approximation():
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        resolved = _real_expiry_date_for_symbol(_GOLD_SYMBOL)
    assert resolved == _GOLD_REAL_EXPIRY
    assert resolved != _GOLD_APPROX_EXPIRY


def test_real_expiry_lookup_falls_back_to_none_on_cold_cache():
    """A cache miss (instruments cache not yet warm) must resolve None,
    never raise — callers are responsible for falling back to the
    parser's approximation on None, per this helper's own docstring."""
    with patch("backend.api.cache.peek_stale", return_value=None):
        assert _real_expiry_date_for_symbol(_GOLD_SYMBOL) is None


def test_real_expiry_lookup_falls_back_to_none_when_symbol_not_listed():
    """A purged/delisted contract (or any symbol not in the dump) is a
    genuine cache miss for THIS symbol, not a crash."""
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        assert _real_expiry_date_for_symbol("SOME26OTHERFUT") is None


# ── `_is_exchange_expiring_exactly_today` — the pre-close/auto-close/ ────
# ── morning-preview gate ──────────────────────────────────────────────

def test_gate_does_not_open_on_the_approximate_wrong_day():
    """On 2026-12-25 (the parser's WRONG approximate expiry day), with the
    real instruments cache available and showing the REAL expiry is
    2026-12-31, the gate must NOT treat today as expiry day — it must
    agree with `ExpiryEngine.scan_positions()`'s own real-expiry filter,
    which would find nothing six days early. Before the fix, this
    resolver trusted `parsed['expiry']` directly, which IS 2026-12-25 —
    so the pre-fix code opened the gate here (a same-day `d` of ~0,
    satisfying `d < 1.0`), producing the exact self-contradicting
    "expiring today" + "nothing to close" alert pair this agent family
    exists to avoid."""
    now_dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        assert _is_exchange_expiring_exactly_today(ctx, "MCX") is False


def test_gate_opens_on_the_real_expiry_day():
    """On the REAL expiry day (2026-12-31), with the real instruments
    cache available, the gate must open — resolved from the real
    instrument expiry, not from a coincidental floor-at-zero artifact of
    the stale approximation."""
    now_dt = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        assert _is_exchange_expiring_exactly_today(ctx, "MCX") is True


def test_gate_falls_back_to_approximation_on_cold_cache_fail_open():
    """A genuinely cold instruments cache (process just started, nothing
    warmed yet) must still degrade to the parser's approximate date
    rather than silently reporting 'not expiring' forever — same
    fail-open convention this resolver's pre-fix behaviour always had.
    On the approximate day itself, with NO real-expiry data available,
    the gate opens via the fallback (matches pre-fix behaviour exactly,
    confirming the fallback is a strict superset, not a regression)."""
    now_dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch("backend.api.cache.peek_stale", return_value=None):
        assert _is_exchange_expiring_exactly_today(ctx, "MCX") is True


# ── `_scope_positions_expiring_today` — feeds the MCX/NFO risk alerts ───

def test_scope_excludes_row_on_the_approximate_wrong_day():
    """Same divergence, `positions.expiring_today` scope: on 2026-12-25,
    with the real expiry resolving to 2026-12-31 (~6 days away), the row
    must NOT appear — `days_to_expiry` against the REAL expiry is well
    outside the scope's own `<= 1.5` day window. Pre-fix, this scope used
    `parsed['expiry']` (2026-12-25 == today) and wrongly included it."""
    now_dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        rows = _scope_positions_expiring_today(ctx)
    assert rows == []


def test_scope_includes_row_on_the_real_expiry_day():
    """On the REAL expiry day (2026-12-31), the row must appear —
    resolved from the real instrument expiry."""
    now_dt = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch(
        "backend.api.cache.peek_stale",
        return_value=_fake_instruments_cache([_gold_instrument()]),
    ):
        rows = _scope_positions_expiring_today(ctx)
    assert len(rows) == 1
    assert rows[0]["tradingsymbol"] == _GOLD_SYMBOL


def test_scope_falls_back_to_approximation_on_cold_cache():
    """Cold-cache fallback mirrors the pre-fix behaviour exactly (fail
    open to the approximate date), never a hard failure/empty-always
    result."""
    now_dt = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    ctx = _ctx(now=now_dt, position_rows=[
        {"tradingsymbol": _GOLD_SYMBOL, "exchange": "MCX", "quantity": -10},
    ])
    with patch("backend.api.cache.peek_stale", return_value=None):
        rows = _scope_positions_expiring_today(ctx)
    assert len(rows) == 1
