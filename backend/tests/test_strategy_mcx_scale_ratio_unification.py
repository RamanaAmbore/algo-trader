"""
P2-C regression (2026-11-29 audit) — `/strategy-analytics`'s per-leg MCX
SCALING future must resolve via the SAME unified
`derivatives.resolve_mcx_option_underlying_future()` rule the spot anchor
already uses, never a second, independently-reimplemented same-month-only
resolver.

Confirmed bug (pre-fix): `_lookup_mcx_future()` picked the scaling future
purely by the leg's APPROXIMATE calendar month (`_lookup_mcx_same_month`).
For GOLD/GOLDM/SILVER/SILVERM (whose futures trade on a wider-than-monthly
cycle), this can diverge from the spot-anchor future the rest of the curve
is priced against — e.g. a December GOLD option's real devolvement future
is February, not December — throwing the per-leg scale_ratio off by the
real futures basis while the spot anchor itself (resolved independently via
`option_underlying_quote_key`) was already correct.

Five quality dimensions:
  SSOT         — `_lookup_mcx_future` now calls the identical
                 `resolve_mcx_option_underlying_future()` the spot anchor
                 uses, never a second, hand-rolled "same month" rule as
                 the PRIMARY path.
  Performance  — reuses the already-fetched `items` list; no extra I/O
                 beyond the existing single `get_or_fetch` call.
  Stale code   — `_lookup_mcx_same_month` is kept ONLY as the documented
                 fallback for a cold cache / unresolvable exact symbol,
                 never silently reinstated as the primary path.
  Reusable     — `_mcx_collect_month_keys`/`_mcx_resolve_fut_symbols`'s
                 new `month_to_leg_sym` threading is additive; omitting it
                 preserves the exact prior month-key-only behaviour.
  Correctness  — the GOLD Dec-option-devolves-into-Feb-future fixture
                 (same real divergence the sibling MCX unification tests
                 use) resolves to the SAME future the spot anchor would.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _fut(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="FUT", x=expiry)


def _opt(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="CE", x=expiry)


def _fake_instruments_resp(items):
    fake = MagicMock()
    fake.items = items
    return fake


# GOLD's real Dec-2026 option expiry (2026-12-31) devolves into the
# FEBRUARY future (2027-02-04) — the real GOLD futures cycle skips
# January — never the December future (2026-12-04), which has ALREADY
# expired by the option's own real expiry. Same divergence fixture the
# sibling `test_mcx_option_future_resolver_unification.py` uses.
_GOLD_OPT_SYM = "GOLD26DEC125000CE"
_GOLD_OPT_REAL_EXPIRY = "2026-12-31"
_GOLD_DEC_FUT = _fut("GOLD26DECFUT", "GOLD", "2026-12-04")
_GOLD_FEB_FUT = _fut("GOLD27FEBFUT", "GOLD", "2027-02-04")
_GOLD_OPT_INST = _opt(_GOLD_OPT_SYM, "GOLD", _GOLD_OPT_REAL_EXPIRY)


# ---------------------------------------------------------------------------
# _lookup_mcx_future — THE unified-resolver wiring
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_lookup_mcx_future_with_option_symbol_resolves_via_unified_rule():
    """THE P2-C regression. Given the exact option symbol, the real
    devolvement future (February) is returned — never the same-month
    (December) future the approximate-month-only resolver would have
    picked."""
    from backend.api.routes.options import _lookup_mcx_future
    from datetime import date

    items = [_GOLD_DEC_FUT, _GOLD_FEB_FUT, _GOLD_OPT_INST]
    with patch(
        "backend.api.cache.get_or_fetch",
        new=AsyncMock(return_value=_fake_instruments_resp(items)),
    ):
        result = await _lookup_mcx_future(
            "GOLD", date(2026, 12, 1), option_symbol=_GOLD_OPT_SYM)

    assert result == "GOLD27FEBFUT", (
        "the scaling future must resolve via the unified "
        "resolve_mcx_option_underlying_future() rule (February), not the "
        "approximate same-month (December) future"
    )


@pytest.mark.asyncio
async def test_lookup_mcx_future_without_option_symbol_keeps_prior_behaviour():
    """Omitting `option_symbol` (every pre-fix caller) preserves the EXACT
    prior same-month-or-nearest behaviour — December, the same-month
    future, since there's no exact-expiry lookup to prefer."""
    from backend.api.routes.options import _lookup_mcx_future
    from datetime import date

    items = [_GOLD_DEC_FUT, _GOLD_FEB_FUT]
    with patch(
        "backend.api.cache.get_or_fetch",
        new=AsyncMock(return_value=_fake_instruments_resp(items)),
    ):
        result = await _lookup_mcx_future("GOLD", date(2026, 12, 1))
    assert result == "GOLD26DECFUT"


@pytest.mark.asyncio
async def test_lookup_mcx_future_falls_back_when_option_symbol_not_listed():
    """A symbol absent from the instruments cache (purged/unknown) must
    fall back to the same-month-or-nearest logic, never raise or return
    None outright when a reasonable fallback exists."""
    from backend.api.routes.options import _lookup_mcx_future
    from datetime import date

    items = [_GOLD_DEC_FUT, _GOLD_FEB_FUT]  # no option instrument present
    with patch(
        "backend.api.cache.get_or_fetch",
        new=AsyncMock(return_value=_fake_instruments_resp(items)),
    ):
        result = await _lookup_mcx_future(
            "GOLD", date(2026, 12, 1), option_symbol="GOLD26DEC125000CE")
    assert result == "GOLD26DECFUT", (
        "an unresolvable exact symbol must fall back to the prior "
        "same-month logic, not raise or silently return None"
    )


@pytest.mark.asyncio
async def test_lookup_mcx_future_cold_cache_returns_none():
    """Cold instruments cache (both the exact lookup AND the fallback
    have nothing to work with) returns None, matching pre-fix
    behaviour."""
    from backend.api.routes.options import _lookup_mcx_future
    from datetime import date

    with patch(
        "backend.api.cache.get_or_fetch",
        new=AsyncMock(return_value=_fake_instruments_resp([])),
    ):
        result = await _lookup_mcx_future(
            "GOLD", date(2026, 12, 1), option_symbol=_GOLD_OPT_SYM)
    assert result is None


# ---------------------------------------------------------------------------
# _mcx_collect_month_keys / _mcx_resolve_fut_symbols — the threading
# ---------------------------------------------------------------------------

def test_mcx_collect_month_keys_returns_representative_leg_symbol():
    """Each needs-lookup bucket carries one representative leg symbol —
    the additive third return value this fix introduces."""
    from backend.api.routes.options import _mcx_collect_month_keys

    class _Leg:
        def __init__(self, symbol):
            self.symbol = symbol
            self.expiry = None

    data = SimpleNamespace(legs=[_Leg(_GOLD_OPT_SYM)])
    parsed_by_sym = {
        _GOLD_OPT_SYM: {"kind": "opt", "expiry": __import__("datetime").date(2026, 12, 31),
                        "root": "GOLD", "strike": 125000.0, "opt_type": "CE"},
    }
    with patch("backend.api.routes.options._mcx_fut_cache_get", return_value=None):
        month_to_cached, month_to_fut_sym, month_to_leg_sym = _mcx_collect_month_keys(
            data, parsed_by_sym, "GOLD")

    assert (2026, 12) in month_to_fut_sym
    assert month_to_leg_sym.get((2026, 12)) == _GOLD_OPT_SYM


@pytest.mark.asyncio
async def test_mcx_resolve_fut_symbols_threads_leg_symbol_into_lookup():
    """`_mcx_resolve_fut_symbols` must pass the bucket's representative
    leg symbol through to `_lookup_mcx_future` as `option_symbol` —
    proving the orchestration wiring, not just the leaf function."""
    from backend.api.routes.options import _mcx_resolve_fut_symbols

    month_to_fut_sym = {(2026, 12): None}
    month_to_leg_sym = {(2026, 12): _GOLD_OPT_SYM}

    captured = {}

    async def _fake_lookup(underlying, expiry_hint, option_symbol=None):
        captured["option_symbol"] = option_symbol
        return "GOLD27FEBFUT"

    with patch("backend.api.routes.options._lookup_mcx_future", side_effect=_fake_lookup):
        await _mcx_resolve_fut_symbols("GOLD", month_to_fut_sym, month_to_leg_sym)

    assert captured["option_symbol"] == _GOLD_OPT_SYM
    assert month_to_fut_sym[(2026, 12)] == "GOLD27FEBFUT"


@pytest.mark.asyncio
async def test_mcx_resolve_fut_symbols_omitted_leg_map_is_backward_compatible():
    """Calling without `month_to_leg_sym` at all (the shape every pre-fix
    call site used) must still work — `option_symbol` resolves to None."""
    from backend.api.routes.options import _mcx_resolve_fut_symbols

    month_to_fut_sym = {(2026, 12): None}
    captured = {}

    async def _fake_lookup(underlying, expiry_hint, option_symbol=None):
        captured["option_symbol"] = option_symbol
        return "GOLD26DECFUT"

    with patch("backend.api.routes.options._lookup_mcx_future", side_effect=_fake_lookup):
        await _mcx_resolve_fut_symbols("GOLD", month_to_fut_sym)

    assert captured["option_symbol"] is None
    assert month_to_fut_sym[(2026, 12)] == "GOLD26DECFUT"
