"""Scope resolver — `positions.expiring_today`: per-symbol position rows
whose F&O contract is expiring today (or already past expiry)."""

from __future__ import annotations

from backend.api.algo.grammar import _parsed_or_none, _real_expiry_date_for_symbol
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _scope_positions_expiring_today(ctx):
    """Per-symbol position rows where the symbol parses to an F&O
    contract expiring TODAY (or already past expiry — days_to_expiry
    floors at 0). Cash-equity rows skip (no parseable expiry).

    Reads from ctx.position_rows — the raw per-symbol list the engine
    fetched. sum_positions is the per-account aggregate and carries
    no per-symbol expiry, so it's the wrong shape for this filter.

    Why ≤ 1.5 day floor rather than === 0: an option that "expires
    today" at the engine's 09:00 tick has ~6.5 hours of life left;
    days_to_expiry yields ~0.27. The 1.5 ceiling also catches "T-1
    intraday warning" if a future operator preference wants that —
    keeping a single scope rather than a wider scope-token set.

    2026-11-29 fix (D1): the expiry date used for `days_to_expiry` now
    prefers the REAL per-contract expiry read from the instruments
    cache (`_real_expiry_date_for_symbol`) over `parsed['expiry']` —
    `parse_tradingsymbol()`'s monthly guess is only an approximation
    and can disagree with the real listed contract (see that helper's
    own docstring, `grammar.py`). `ExpiryEngine.scan_positions()`
    (`expiry.py`) already filters on the real instrument expiry, so
    this scope must agree with it on which calendar day is "today" for
    a given symbol — a stale approximation here previously opened the
    scope (and the risk alerts it feeds) a day early for some rows
    while the real expiry day got no match. Still falls back to
    `parsed['expiry']` on a genuine cache miss (cold cache, or a purged
    post-expiry contract) — see the helper's own fail-open contract.
    """
    rows_src = getattr(ctx, 'position_rows', None) or []
    out = []
    for r in rows_src:
        sym = r.get('tradingsymbol') or ''
        parsed = _parsed_or_none(sym)
        if not parsed or not parsed.get('expiry'):
            continue
        expiry_date = _real_expiry_date_for_symbol(sym) or parsed['expiry']
        try:
            from backend.api.algo.derivatives import days_to_expiry
            from backend.shared.helpers.date_time_utils import close_time_for_exchange
            # SSOT for the close time — never a hardcoded (15, 30) /
            # (23, 30) literal here. Resolves via market_segments +
            # resolve_dst_aware_sessions() (same path every order-
            # placement gate uses), so this agrees with the real
            # DST-aware MCX close and any holiday-shortened/special-
            # session override, not just a flat NFO/MCX assumption.
            close_time = close_time_for_exchange(r.get('exchange'), expiry_date)
            if close_time is None:
                close_time = (15, 30)
            d = float(days_to_expiry(expiry_date, ref=ctx.now, close_time=close_time))
        except Exception as e:
            # 2026-11-24 fix (audit finding #14): was a bare
            # `except Exception: continue` — a systemic parsing/import
            # issue affecting every row was previously invisible. Still
            # skips this one row (a days-to-expiry failure for a single
            # malformed row is not a reason to abort every OTHER row's
            # classification), but now at least leaves a trace.
            logger.warning(
                "positions.expiring_today: days_to_expiry failed for %r: %s",
                sym, e,
            )
            continue
        if d <= 1.5:
            out.append(r)
    return out
