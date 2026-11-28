"""
The MCX option→future resolver unification (2026-11-28).

Confirmed bug: an MCX commodity option's real underlying future is NOT
always the same-month future. The rule, confirmed against a live Kite
instruments-cache sweep and real put-call parity (see
`derivatives.resolve_mcx_option_underlying_future`'s own docstring and
the 2026-11-28 CLAUDE.md entry): the real devolvement/pricing partner is
the EARLIEST listed future for the same root whose own expiry is ON OR
AFTER the option's own real expiry. This reduces to "same month" for
every verified monthly-cycle commodity (CRUDEOIL, NATURALGAS, ...), and
differs only for GOLD/GOLDM/SILVER/SILVERM's wider-than-monthly future
cycle.

This file is the cross-resolver invariant test the task explicitly
requires: for a given option symbol, `derivatives.lookup_future_for_option()`,
`derivatives.option_underlying_quote_key()` and
`expiry._mcx_devolvement_future_symbol()` must all agree on the SAME
future — never a second, independently-reimplemented answer.

Known, documented divergence (not a bug): the ASYNC path
(`lookup_future_for_option`) additionally runs the resolved target
through `_matched_or_roll()`, which can roll PAST an expired target to
the next listed contract (the "is this future still tradeable right
now" continuity rule — see `_matched_or_roll`'s own docstring). The SYNC
mirrors (`option_underlying_quote_key`'s `_mcx_nearest_future_symbol`,
and `expiry._mcx_devolvement_future_symbol`) have no such rollover —
they answer "which contract would this option settle into", a
structural question with no time dependency, not "which contract is
tradeable right now". The three functions therefore agree on IDENTITY
resolution always, but only the async path also performs the
continuity roll. Every fixture below uses a target future whose own
expiry is safely in the future (relative to the real wall clock), with
`is_mcx_future_still_current()` additionally patched to always report
"current" — so this divergence point is never exercised here and the
three functions are compared on pure identity resolution only.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo.derivatives import (
    lookup_future_for_option,
    option_underlying_quote_key,
)
from backend.api.algo.expiry import _mcx_devolvement_future_symbol


def _fut(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="FUT", x=expiry)


def _opt(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="CE", x=expiry)


def _resp(items: list) -> SimpleNamespace:
    return SimpleNamespace(items=items)


# Each case: (label, option_symbol, option_real_expiry, [(fut_sym, fut_underlying, fut_expiry), ...], expected_future)
#
# All future/option expiry dates are real values confirmed against a
# live Kite instruments-cache sweep (2026-11-28) — see this repo's
# CLAUDE.md "MCX option-to-future devolvement" entry for the sweep
# methodology.
CASES = [
    (
        "gold_nov_to_dec",
        "GOLD26NOV130000PE", "2026-11-27",
        [("GOLD26DECFUT", "GOLD", "2026-12-04"),
         ("GOLD27FEBFUT", "GOLD", "2027-02-05")],
        "GOLD26DECFUT",
    ),
    (
        "gold_dec_to_feb",
        "GOLD26DEC125000CE", "2026-12-31",
        [("GOLD26DECFUT", "GOLD", "2026-12-04"),
         ("GOLD27FEBFUT", "GOLD", "2027-02-05")],
        "GOLD27FEBFUT",
    ),
    (
        "goldm_dec_to_jan",
        "GOLDM26DEC1180CE", "2026-12-29",
        [("GOLDM26DECFUT", "GOLDM", "2026-12-04"),
         ("GOLDM27JANFUT", "GOLDM", "2027-01-05")],
        "GOLDM27JANFUT",
    ),
    (
        "silver_dec_to_mar",
        "SILVER26DEC150000CE", "2026-12-28",
        [("SILVER26DECFUT", "SILVER", "2026-12-04"),
         ("SILVER27MARFUT", "SILVER", "2027-03-05")],
        "SILVER27MARFUT",
    ),
    (
        "silverm_dec_to_feb_naive_symbol_missing",
        "SILVERM26DEC150000CE", "2026-12-28",
        [("SILVERM27FEBFUT", "SILVERM", "2027-02-26"),
         ("SILVERM27APRFUT", "SILVERM", "2027-04-30")],
        "SILVERM27FEBFUT",
    ),
    (
        "crudeoil_dec_to_dec_no_regression",
        "CRUDEOIL26DEC5800CE", "2026-12-16",
        [("CRUDEOIL26DECFUT", "CRUDEOIL", "2026-12-18"),
         ("CRUDEOIL27JANFUT", "CRUDEOIL", "2027-01-19")],
        "CRUDEOIL26DECFUT",
    ),
    (
        "naturalgas_jan_to_jan_no_regression",
        "NATURALGAS27JAN250CE", "2027-01-21",
        [("NATURALGAS27JANFUT", "NATURALGAS", "2027-01-25"),
         ("NATURALGAS27FEBFUT", "NATURALGAS", "2027-02-23")],
        "NATURALGAS27JANFUT",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("label,opt_sym,opt_x,futs,expected", CASES, ids=[c[0] for c in CASES])
async def test_all_three_resolvers_agree(label, opt_sym, opt_x, futs, expected):
    underlying = opt_sym_root = futs[0][1]
    items = [_fut(s, u, x) for s, u, x in futs] + [_opt(opt_sym, underlying, opt_x)]

    with patch("backend.api.cache.get_or_fetch", new=AsyncMock(return_value=_resp(items))), \
         patch("backend.api.cache.peek_stale", return_value=_resp(items)), \
         patch("backend.api.algo.expiry_freeze.is_mcx_future_still_current",
               new=AsyncMock(return_value=True)):
        via_lookup = await lookup_future_for_option(opt_sym)
        via_quote_key = option_underlying_quote_key(opt_sym)
        via_devolvement = _mcx_devolvement_future_symbol(opt_sym)

    assert via_lookup == expected, f"{label}: lookup_future_for_option disagreed"
    assert via_quote_key == f"MCX:{expected}", f"{label}: option_underlying_quote_key disagreed"
    assert via_devolvement == expected, f"{label}: _mcx_devolvement_future_symbol disagreed"


def test_naturalgas_quote_key_never_applies_approximate_expiry_to_the_rule():
    """`option_underlying_quote_key()`'s own approximate-expiry hazard,
    through `_mcx_nearest_future_symbol()`: a January 2027 NATURALGAS
    option's `parse_tradingsymbol()`-approximated expiry (2027-01-29)
    is AFTER the real January future's own real expiry (2027-01-25).
    If that approximation were ever compared directly against
    `resolve_mcx_option_underlying_future()`, NATURALGAS would wrongly
    roll to February. The real fix path (an exact instrument-cache
    lookup via `option_symbol=`) must resolve the option's REAL January
    expiry (2027-01-21) instead, landing correctly on January."""
    from backend.api.algo.derivatives import _monthly_expiry

    approx_expiry = _monthly_expiry("NATURALGAS", 2027, 1)
    real_jan_future_expiry = "2027-01-25"
    assert approx_expiry.isoformat() > real_jan_future_expiry, (
        "fixture assumption broken — re-verify against a fresh "
        "instruments dump before trusting this test"
    )

    opt_sym = "NATURALGAS27JAN250CE"
    items = [
        _fut("NATURALGAS27JANFUT", "NATURALGAS", real_jan_future_expiry),
        _fut("NATURALGAS27FEBFUT", "NATURALGAS", "2027-02-23"),
        _opt(opt_sym, "NATURALGAS", "2027-01-21"),  # the option's REAL expiry
    ]

    with patch("backend.api.cache.peek_stale", return_value=_resp(items)):
        key = option_underlying_quote_key(opt_sym)

    assert key == "MCX:NATURALGAS27JANFUT", (
        "must resolve the real January future, not roll to February via "
        "the approximate expiry"
    )


def _future_month(months_out: int, day: int = 18):
    """Relative-date helper, matching the convention used elsewhere in
    this test suite — the async path's `_matched_or_roll` reads the
    real IST clock, so a hardcoded absolute date would date-rot."""
    from zoneinfo import ZoneInfo
    import datetime as _dt_mod
    from datetime import date as _date
    today = _dt_mod.datetime.now(ZoneInfo("Asia/Kolkata")).date()
    if months_out == 0:
        d = today
    else:
        total = today.month + months_out - 1
        yr = today.year + total // 12
        mo = total % 12 + 1
        d = _date(yr, mo, day)
    return f"{d.year % 100:02d}", d.strftime("%b").upper(), d.isoformat()


@pytest.mark.asyncio
async def test_purged_option_row_degrades_to_naive_same_month_not_none():
    """A monthly-cycle commodity (CRUDEOIL) whose OWN option row has
    been purged from the instruments cache (post-expiry) must still
    resolve via the naive same-month fallback — NOT `None` — so
    `lookup_future_for_option` and `option_underlying_quote_key` stay
    in agreement on identity whenever a fallback is reached, matching
    the invariant both resolvers commit to. The netting-path mirror,
    `_mcx_devolvement_future_symbol`, has no such fallback and
    correctly stays `None` (fail-closed) — it is used for a real-money
    decision, not a best-effort quote."""
    yy, mon, fut_x = _future_month(1)
    fut_sym = f"CRUDEOIL{yy}{mon}FUT"
    opt_sym = f"CRUDEOIL{yy}{mon}5800CE"
    # Deliberately NO option row in `items` — this is the purged case.
    items = [_fut(fut_sym, "CRUDEOIL", fut_x)]

    with patch("backend.api.cache.get_or_fetch", new=AsyncMock(return_value=_resp(items))), \
         patch("backend.api.cache.peek_stale", return_value=_resp(items)), \
         patch("backend.api.algo.expiry_freeze.is_mcx_future_still_current",
               new=AsyncMock(return_value=True)):
        via_lookup = await lookup_future_for_option(opt_sym)
        via_quote_key = option_underlying_quote_key(opt_sym)
        via_devolvement = _mcx_devolvement_future_symbol(opt_sym)

    assert via_lookup == fut_sym, (
        "a purged option's own row must degrade to the naive same-month "
        "fallback, never None, for a verified-monthly commodity"
    )
    assert via_quote_key == f"MCX:{fut_sym}"
    assert via_devolvement is None, (
        "the netting-path mirror must stay fail-closed on a purged "
        "option row — it has no best-effort fallback by design"
    )
