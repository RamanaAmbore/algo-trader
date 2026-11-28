"""
Tests for `option_underlying_quote_key()`'s MCX future resolution
(backend/api/algo/derivatives.py) — the "earliest future on or after
the option's own REAL expiry" rule.

Live incident (2026-11-20): GOLD options expire monthly on MCX, but GOLD
futures trade only on a wider-than-monthly cycle (Dec/Feb/Apr/Jun/Aug/Oct
— no November contract). `futures_symbol_for_expiry()` blindly built the
same-month symbol "GOLD26NOVFUT", which doesn't exist, so
`quote(['MCX:GOLD26NOVFUT'])` returned `{}` and every GOLD position's
`underlying_ltp` stayed 0 — collapsing Greeks and the Payoff chart for
every GOLD leg that month. Confirmed live against the real instruments
cache and a real quote() call on prod before the fix.

2026-11-28 follow-up fix (this file's rewrite): the 2026-11-20 fix had
its OWN bug — it kept comparing against `parse_tradingsymbol()`'s
APPROXIMATE expiry and returned the naive same-month symbol unconditionally
whenever that symbol happened to be listed at all, with no check on
whether its own expiry was actually >= the option's. GOLD's December
future IS listed (real expiry 2026-12-04) but a DECEMBER *option* expires
2026-12-31 — AFTER its own same-month future already settled — so the
naive match was real but WRONG; the option's true settlement partner is
the February future (confirmed via live put-call parity: GOLD26DEC125000
C-P implied forward landed within ₹6 of GOLD27FEBFUT's real LTP, nowhere
near GOLD26DECFUT's). Fixed by requiring the option's own exact
tradingsymbol (`option_symbol=`) so its REAL expiry can be read from the
instruments cache directly, then delegating to the shared
`resolve_mcx_option_underlying_future()` rule — never applying that rule
to the approximate `expiry` parameter, which is unsafe even for a
verified-monthly commodity like CRUDEOIL (its own approximate expiry can
land AFTER its real future's expiry — see
`test_approximate_expiry_never_fed_to_rule_crudeoil_would_break` below).

The hand-verified `_MCX_VERIFIED_MONTHLY_FUTURES` skip-list this file
used to pin is REMOVED (2026-11-28) — replaced by O(1)-ish per-root/
per-symbol index lookups that make every MCX commodity cheap to resolve,
not only three hand-verified names, closing the exact perf-vs-safety
tradeoff that skip-list represented (a correct answer for an unverified
root always cost one extra scan; a wrongly-verified root could silently
resurrect this bug).
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.algo.derivatives import (
    _mcx_nearest_future_symbol,
    option_underlying_quote_key,
)

# Note: the id(items)-cache-collision hazard across short-lived fixture
# lists is handled by the global autouse fixture
# `_reset_mcx_instrument_indexes()` in `backend/tests/conftest.py`.


def _make_fut(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="FUT", x=expiry)


def _make_opt(sym: str, underlying: str, expiry: str) -> SimpleNamespace:
    return SimpleNamespace(s=sym, u=underlying, e="MCX", t="CE", x=expiry)


# Real GOLD futures cycle confirmed live on prod 2026-11-20/28: Dec/Feb/
# Apr/Jun/Aug/Oct only — no November contract, and the December future's
# own real expiry (2026-12-04) is BEFORE a December OPTION's own real
# expiry (2026-12-31).
_GOLD_FUTS = [
    _make_fut("GOLD26DECFUT", "GOLD", "2026-12-04"),
    _make_fut("GOLD27FEBFUT", "GOLD", "2027-02-05"),
    _make_fut("GOLD27APRFUT", "GOLD", "2027-04-05"),
]

# CRUDEOIL trades every month — the naive same-month symbol always exists
# AND its own real expiry is always >= its same-month option's.
_CRUDEOIL_FUTS = [
    _make_fut("CRUDEOIL26NOVFUT", "CRUDEOIL", "2026-11-19"),
    _make_fut("CRUDEOIL26DECFUT", "CRUDEOIL", "2026-12-18"),
]


def _fake_cache_response(items):
    return SimpleNamespace(items=items)


def test_gold_november_option_resolves_to_real_december_future():
    """The reported bug: a November GOLD option must NOT resolve to the
    nonexistent 'GOLD26NOVFUT'. It should roll to the nearest real
    listed future (December), because December's own expiry (12-04) is
    on/after the November option's own real expiry (here, 11-27)."""
    opt = _make_opt("GOLD26NOV130000PE", "GOLD", "2026-11-27")
    items = _GOLD_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("GOLD26NOV130000PE")
    assert key == "MCX:GOLD26DECFUT"
    assert "GOLD26NOVFUT" not in (key or "")


def test_gold_december_option_resolves_to_real_february_future_not_december():
    """The 2026-11-28 bug this rewrite closes: a naive same-month match
    that IS listed but whose own expiry is BEFORE the option's real
    expiry must be rejected, not trusted. GOLD's Dec future (12-04)
    expires before a Dec OPTION's own real expiry (12-31) — the true
    partner is the Feb future (02-05 >= 12-31)."""
    opt = _make_opt("GOLD26DEC125000CE", "GOLD", "2026-12-31")
    items = _GOLD_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("GOLD26DEC125000CE")
    assert key == "MCX:GOLD27FEBFUT", (
        "a December GOLD option's real settlement partner is the "
        "February future, not the December future — confirmed via live "
        "put-call parity, see this file's module docstring"
    )


def test_gold_put_and_call_same_strike_month_agree():
    opt_pe = _make_opt("GOLD26NOV125000PE", "GOLD", "2026-11-27")
    opt_ce = _make_opt("GOLD26NOV125000CE", "GOLD", "2026-11-27")
    items = _GOLD_FUTS + [opt_pe, opt_ce]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        put_key = option_underlying_quote_key("GOLD26NOV125000PE")
        call_key = option_underlying_quote_key("GOLD26NOV125000CE")
    assert put_key == call_key == "MCX:GOLD26DECFUT"


def test_crudeoil_monthly_cycle_is_a_no_op():
    """CRUDEOIL has a future every month whose own expiry is already
    >= its same-month option's — resolution must land on the
    same-month future, no regression for commodities that already
    worked."""
    opt = _make_opt("CRUDEOIL26NOV5800CE", "CRUDEOIL", "2026-11-15")
    items = _CRUDEOIL_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("CRUDEOIL26NOV5800CE")
    assert key == "MCX:CRUDEOIL26NOVFUT"


def test_cold_instruments_cache_falls_back_to_naive_symbol():
    """No regression when the instruments cache has never been warmed —
    same degraded behaviour as before this fix, not a crash."""
    with patch("backend.api.cache.peek_stale", return_value=None):
        key = option_underlying_quote_key("GOLD26NOV130000PE")
    assert key == "MCX:GOLD26NOVFUT"


def test_option_itself_not_listed_falls_back_to_naive_symbol():
    """The option's OWN real expiry can't be read (e.g. a historical
    symbol already purged from the daily instruments dump, or a
    cache-warm race) — degrade to the naive same-month guess rather
    than guessing with an approximate date. This matches the function's
    pre-bimonthly-fix (2026-11-20) behaviour exactly."""
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(_GOLD_FUTS)):
        key = option_underlying_quote_key("GOLD26NOV130000PE")
    assert key == "MCX:GOLD26NOVFUT"


def test_no_futures_listed_for_underlying_falls_back_to_naive_symbol():
    opt = _make_opt("GOLD26NOV130000PE", "GOLD", "2026-11-27")
    items = _CRUDEOIL_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("GOLD26NOV130000PE")
    assert key == "MCX:GOLD26NOVFUT"


def test_all_candidates_expire_before_option_falls_back_to_farthest_listed():
    """Defensive edge case: every listed future for this root expires
    before the option's own expiry (stale/cold cache lag). Must return
    the farthest-out real contract rather than a dead symbol."""
    opt = _make_opt("GOLD26NOV130000PE", "GOLD", "2026-11-27")
    stale_futs = [
        _make_fut("GOLD25DECFUT", "GOLD", "2025-12-04"),
        _make_fut("GOLD26FEBFUT", "GOLD", "2026-02-05"),
    ]
    items = stale_futs + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("GOLD26NOV130000PE")
    assert key == "MCX:GOLD26FEBFUT"


# ── Approximate-expiry hazard (2026-11-28) — never apply the rule to it ──

def test_approximate_expiry_never_fed_to_rule_crudeoil_would_break():
    """`parse_tradingsymbol()`'s approximate "last Friday of the month"
    guess for CRUDEOIL's December 2026 option is 2026-12-25 — AFTER the
    real December future's own 2026-12-18 expiry. If that approximation
    were ever compared against `resolve_mcx_option_underlying_future()`
    directly, CRUDEOIL would wrongly roll to January. This test proves
    the real fix path (exact instrument-cache lookup via `option_symbol`)
    avoids that entirely by resolving the option's REAL December expiry
    (here, 2026-12-16) instead of the approximation."""
    from backend.api.algo.derivatives import _monthly_expiry
    approx = _monthly_expiry("CRUDEOIL", 2026, 12)
    real_dec_future_expiry = "2026-12-18"
    assert approx.isoformat() > real_dec_future_expiry, (
        "fixture assumption broken — the approximation is no longer "
        "later than the real Dec future's expiry; re-verify this test's "
        "premise against a fresh instruments dump before trusting it"
    )

    jan_fut = _make_fut("CRUDEOIL27JANFUT", "CRUDEOIL", "2027-01-19")
    dec_fut = _make_fut("CRUDEOIL26DECFUT", "CRUDEOIL", real_dec_future_expiry)
    opt = _make_opt("CRUDEOIL26DEC5800CE", "CRUDEOIL", "2026-12-16")
    items = [jan_fut, dec_fut, opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        key = option_underlying_quote_key("CRUDEOIL26DEC5800CE")
    assert key == "MCX:CRUDEOIL26DECFUT", (
        "the real December expiry must resolve to the December future — "
        "a regression here means the approximate date leaked into the rule"
    )


# ── Direct _mcx_nearest_future_symbol() calls ─────────────────────────────

def test_gold_direct_call_with_option_symbol_resolves_correctly():
    opt = _make_opt("GOLD26DEC125000CE", "GOLD", "2026-12-31")
    items = _GOLD_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        sym = _mcx_nearest_future_symbol(
            "GOLD", date(2026, 12, 25), option_symbol="GOLD26DEC125000CE",
        )
    assert sym == "GOLD27FEBFUT"


def test_direct_call_with_no_option_symbol_returns_naive():
    """Omitting `option_symbol` is the explicit opt-out this function
    documents — it must never peek the cache or apply the rule, always
    returning the plain naive same-month construction."""
    with patch("backend.api.cache.peek_stale") as mock_peek:
        sym = _mcx_nearest_future_symbol("CRUDEOIL", date(2026, 11, 25))
    assert sym == "CRUDEOIL26NOVFUT"
    mock_peek.assert_not_called()


def test_direct_call_crudeoil_lowercase_underlying_still_resolves():
    """Underlying matching stays case-insensitive end to end."""
    opt = _make_opt("CRUDEOIL26NOV5800CE", "CRUDEOIL", "2026-11-15")
    items = _CRUDEOIL_FUTS + [opt]
    with patch("backend.api.cache.peek_stale",
               return_value=_fake_cache_response(items)):
        sym = _mcx_nearest_future_symbol(
            "crudeoil", date(2026, 11, 25), option_symbol="CRUDEOIL26NOV5800CE",
        )
    assert sym == "CRUDEOIL26NOVFUT"
