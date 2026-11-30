"""
Expiry-day auto-close engine.

Identifies ITM/NTM option positions on expiry day and closes them using
the chase engine before market close.

Key rules:
  - Equity (NFO): close ALL ITM + NTM options (within buffer %)
  - Commodity (MCX): close only UNBALANCED ITM legs (hedged pairs are safe)
  - Expiry may shift due to holidays — use instrument expiry date, not weekday
  - NSE and MCX have different expiry schedules and market hours

Usage (2026-11-24, audit finding #15 — the OLD self-driving `await
engine.run()` loop is gone; the agent engine now owns timing/re-scan):
    engine = ExpiryEngine(agent_id=firing_agent.id)
    to_close = await asyncio.to_thread(engine.scan_positions)
    await engine.close_positions(to_close, release_policy=...)
See `actions_live.py:_action_live_expiry_auto_close` for the real,
production call shape (periodic re-scan comes from the firing agent's
own cooldown/schedule, not a loop inside this engine).
"""

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Callable, Optional

from backend.brokers import broker_apis
from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import config

from backend.api.algo.chase import chase_order, ChaseConfig, ChaseResult, ChaseStatus
from backend.api.algo.derivatives import _OPT_MONTHLY
from backend.api.algo.grammar import _parsed_or_none
from backend.api.algo.order_hold import (
    HoldCategory, _resolve_hold_auto_release_at, EXPIRY_REJECTION_HOLD_RELEASE_POLICY,
)
from backend.api.algo.order_hold_gate import expiry_close_held, record_held_order

logger = get_logger(__name__)

# Kite quote-API keys differ from the plain underlying name for NSE indices.
# "NSE:NIFTY" is invalid — the correct key is "NSE:NIFTY 50".
_NSE_INDEX_QUOTE_KEYS: dict[str, str] = {
    "NIFTY":       "NSE:NIFTY 50",
    "BANKNIFTY":   "NSE:NIFTY BANK",
    "FINNIFTY":    "NSE:NIFTY FIN SERVICE",
    "MIDCPNIFTY":  "NSE:NIFTY MIDCAP SELECT",
    "SENSEX":      "BSE:SENSEX",
}
# Reverse map: "NIFTY 50" → "NIFTY", "NIFTY BANK" → "BANKNIFTY", etc.
_KITE_KEY_TO_UNDERLYING: dict[str, str] = {
    v.split(":", 1)[1]: k for k, v in _NSE_INDEX_QUOTE_KEYS.items()
}


# ── Raw-instrument `expiry` normalisation (2026-11-27 fix, live P1) ───────
#
# Both construction sites that build an `expiry` value straight from a
# raw broker instrument dict (`_fetch_option_positions`,
# `_mcx_front_month_symbol`) must coerce it through this helper before
# any comparison against a real `date` (`p.expiry == today`,
# `exp < today`). Without it, every such comparison is silently (or, for
# `_mcx_front_month_symbol`'s `<` comparison, loudly — a `TypeError`)
# broken in conn-service mode, which is how BOTH prod and dev actually
# run (`RAMBOQ_USE_CONN_SERVICE=1`).
#
# Root cause: in DIRECT mode (no conn_service), `inst.get("expiry")` is
# already a real `datetime.date` — pykiteconnect's own `instruments()`
# CSV loader parses the column via
# `dateutil.parser.parse(row["expiry"]).date()`
# (`kiteconnect/connect.py`) before this module ever sees it. In
# CONN-SERVICE mode, the SAME dict crosses a JSON-RPC boundary first:
# `RemoteBroker.instruments()` → `RemoteBroker._call()` POSTs to
# conn_service's `BrokerDispatchController.call_broker`
# (`backend/brokers/service/routes.py`), which returns
# `{"ok": True, "result": _to_jsonable(result)}` — `_to_jsonable()`
# special-cases only `set`/`dict`/`list`/`tuple` and passes a bare
# `date` through UNCHANGED (see that function's own body). Litestar's
# default msgspec-based JSON encoder then serialises that `date` to a
# plain ISO `"YYYY-MM-DD"` string on the wire (confirmed:
# `msgspec.json.encode({"expiry": date(2026, 11, 26)})` →
# `b'{"expiry":"2026-11-26"}'`, no time component). `RemoteBroker._call()`
# on the client side returns `payload.get("result")` straight from
# `resp.json()` — the ISO string is never re-parsed back into a `date`.
# Confirmed live on prod `log_events`, 2026-11-26 and 2026-11-27:
# `scan_positions()` found 9-11 real option positions both days but
# logged "Expiry: 0 positions expiring today" — `p.expiry == today`
# (str == date) is always False.
#
# Dhan's instrument rows carry no `expiry` key at all (confirmed via
# grep — `backend/brokers/adapters/dhan.py` never sets one), so `None`
# is a real, expected input here, not just a defensive catch-all.
def _coerce_expiry_date(value) -> "date | None":
    """Normalise a raw instrument dict's `expiry` value to a real
    `datetime.date`, regardless of whether it arrived as an
    already-correct `date`/`datetime` (direct-broker mode) or as a
    plain ISO `"YYYY-MM-DD"` string (conn-service JSON round-trip —
    see the module comment above). Returns `None` for a missing/empty
    value or one that can't be parsed as a date — callers already
    treat a falsy/`None` expiry as "not usable"
    (`_fetch_option_positions`'s `if not inst: continue`,
    `_mcx_front_month_symbol`'s `if not exp or exp < today: continue`)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


# ── Futures-partner contract identity (2026-11-23 fix, Part C; rebased
#    2026-11-28 onto the real "earliest-future-on-or-after" rule) ─────────
#
# `_classify_mcx_group` used to accept ANY held future on the same
# underlying as a netting partner, "even if the future itself expires on
# a different date" (the prior design, now reversed — an MCX option
# devolves at settlement into a SPECIFIC future contract; a pre-existing
# position in an unrelated contract is a genuinely separate position on
# the exchange's books and does not automatically offset the devolved
# position).
#
# 2026-11-28 fix: the ORIGINAL Part C design assumed that specific
# contract was always the SAME-MONTH future, built purely from symbol
# text (`{root}{yy}{mon}FUT`). Confirmed WRONG for GOLD/GOLDM/SILVER/
# SILVERM, whose futures trade on a wider-than-monthly cycle — a
# December GOLD option devolves into the FEBRUARY future (the Dec
# future's own expiry, 2026-12-04, is BEFORE the option's own expiry,
# 2026-12-31), not the December future. The real rule — confirmed via a
# live instruments-cache sweep and real put-call parity, see the
# 2026-11-28 CLAUDE.md entry — is the EARLIEST listed future whose own
# expiry is on/after the option's own expiry. This now delegates to the
# SAME shared `derivatives.resolve_mcx_option_underlying_future()` rule
# every other option→future resolver in this codebase uses, rather than
# a second, independently-reimplemented same-month heuristic.
#
# Still pure, no-I/O (`cache.peek_stale()` reads the already-warm
# in-process instrument cache — it never fetches or blocks), because this
# module's netting path (`classify_prepared`) must stay synchronous — it
# is the SSOT shared with the `expiry-mcx-risk-alert` condition resolver,
# which runs on the main event loop and must never block on a cache/DB
# read (see `classify_prepared`'s own docstring).
#
# Deliberately does NOT trust `OptionPosition.expiry` (the dataclass
# field some callers populate) — `scan_positions()`'s own broker-sourced
# value is exact, but `classify_from_context()`'s `_opt_from_row()` path
# populates it from `parse_tradingsymbol()`'s APPROXIMATE "last Friday of
# the month" guess (monthly MCX option symbols carry no day-of-month).
# Feeding that approximation into the earliest-future rule would wrongly
# roll even a verified-monthly commodity like CRUDEOIL past its own real
# future (confirmed: CRUDEOIL's Dec 2026 approximate expiry, 2026-12-25,
# is AFTER the real Dec future's own 2026-12-18 expiry). Both callers'
# positions therefore get an identical, independently re-derived REAL
# expiry here, via an exact instrument-cache lookup on the option's own
# tradingsymbol — on the option's own actual expiry day (the only day
# either caller ever classifies it), Kite's instrument master still
# lists it, so this lookup is expected to succeed in practice.
#
# Fails CLOSED: an unparseable option symbol, a cold/unwarmed instrument
# cache, an option no longer listed, or a resolved future that turns out
# to be only a "farthest available, nothing really qualified" guess (see
# `resolve_mcx_option_underlying_future`'s own fallback) all resolve NO
# target — so the option gets NO futures partner rather than silently
# accepting an unrelated or merely-guessed-at contract.

def _mcx_devolvement_future_symbol(option_symbol: str) -> "str | None":
    """Pure, no-I/O (cache.peek_stale never fetches/blocks): the real
    tradingsymbol a monthly MCX option would devolve into at
    settlement — e.g. CRUDEOIL25JUN5800CE → CRUDEOIL25JUNFUT,
    GOLD26DEC125000CE → GOLD27FEBFUT. See the module comment above."""
    sym = (option_symbol or "").upper().strip()
    m = _OPT_MONTHLY.match(sym)
    if not m:
        return None
    from backend.api import cache as _cache
    cached = _cache.peek_stale("instruments")
    if cached is None:
        logger.warning(
            "_mcx_devolvement_future_symbol: instruments cache not yet "
            "warm in this process — cannot resolve %s's real devolvement "
            "future; treating as unresolved (no netting partner accepted)",
            sym,
        )
        return None
    items = cached.items
    from backend.api.algo.derivatives import (
        _instrument_index, resolve_mcx_option_underlying_future,
    )
    exact_opt = _instrument_index(items).get(sym)
    if exact_opt is None or not exact_opt.x:
        return None
    root = exact_opt.u or m.group(1)
    target = resolve_mcx_option_underlying_future(root, exact_opt.x, items)
    if target is None:
        return None
    # `resolve_mcx_option_underlying_future` falls back to the farthest
    # listed future when NOTHING actually qualifies (a quoting-only
    # convenience — "best we can do" rather than a known-wrong None).
    # For devolvement-matching that fallback is NOT a genuine answer —
    # only accept a future whose own expiry really is >= the option's.
    if (target.x or "") < exact_opt.x:
        return None
    return target.s


def _future_matches_option_devolvement(option_symbol: str, future_symbol: str) -> bool:
    """True when `future_symbol` is the SPECIFIC contract
    `option_symbol` would actually devolve into at settlement — the
    real listed future resolved by `_mcx_devolvement_future_symbol()`
    (which already handles any MCX day-suffix variant, since it reads
    the future's OWN listed tradingsymbol rather than reconstructing
    one from text). A future on the same underlying but a DIFFERENT
    contract — including, for GOLD/GOLDM/SILVER/SILVERM, a same-month
    one — must never be accepted as a netting partner."""
    target = _mcx_devolvement_future_symbol(option_symbol)
    if target is None:
        return False
    return (future_symbol or "").upper().strip() == target


@dataclass
class OptionPosition:
    account: str
    tradingsymbol: str
    exchange: str
    instrument_type: str     # CE or PE
    underlying: str          # NIFTY, BANKNIFTY, CRUDE, etc.
    strike: float
    expiry: date
    quantity: int            # positive = long, negative = short
    product: str
    ltp: float = 0.0
    underlying_ltp: float = 0.0
    moneyness: str = ""      # ITM, ATM, NTM, OTM
    needs_close: bool = False
    close_reason: str = ""
    # Per-share daily theta from analytical Greeks. Drives the greedy
    # netting priority — pairs are formed from highest |theta| first.
    theta: float = 0.0
    # Signed residual quantity after the netting pass. When zero, the
    # position is fully offset by partners and needs no close action.
    residual_qty: int = 0


@dataclass
class FuturePosition:
    """Same-underlying FUT position considered as a delta-offset
    candidate for MCX option-position netting at expiry. The MCX
    Close logic pairs option-direction with opposite-delta futures
    to neutralise directional exposure that would otherwise need
    its own close ticket."""
    account: str
    tradingsymbol: str
    underlying: str
    quantity: int            # positive = long, negative = short
    product: str


@dataclass
class ExpiryState:
    status: str = "idle"     # idle, scanning, closing, done
    positions: list = field(default_factory=list)
    pending_chases: dict = field(default_factory=dict)   # symbol → ChaseResult
    closed: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    last_scan: str = ""
    total_slippage: float = 0.0


def _exp_opt_pair_valid(same_type: bool, aq: int, bq: int) -> bool:
    """Return True if (A, B) form a valid netting pair under rules 1-4."""
    opp_sign = (aq > 0) != (bq > 0)
    return (same_type and opp_sign) or ((not same_type) and (not opp_sign))


def _exp_opt_same_contract(A: "OptionPosition", B: "OptionPosition") -> bool:
    """True when A and B are literally the SAME option contract (same
    instrument_type AND same strike) — the mirror pair rules 1/2
    describe (long CE + short CE at the same strike, etc). Their
    settlement fate is IDENTICAL by construction: moneyness is a
    deterministic function of (strike, instrument_type, spot), so two
    legs sharing both can never classify differently. This is the one
    deliberate exception to the NTM-exclusion rule below — netting a
    leg against its own exact mirror is always safe, even when both
    read NTM."""
    return A.instrument_type == B.instrument_type and A.strike == B.strike


def _best_opt_partner(
    A: "OptionPosition",
    opts_sorted: "list[OptionPosition]",
    remaining_opt: "dict[int, int]",
) -> "tuple[Optional[OptionPosition], float]":
    """Return the best option-option netting partner for A (highest |theta|).

    Valid pairs:
      - Same type, opposite sign (rules 1 & 2: long CE + short CE, long PE + short PE).
      - Opposite type, same sign (rules 3 & 4: long CE + long PE, short CE + short PE).
    Returns (None, -1.0) when no valid partner exists.

    NTM exclusion (2026-11-23 fix, Part C): an NTM leg's settlement fate
    (devolve into a future vs. expire worthless) is genuinely uncertain,
    so it must never be used to "cancel out" another leg's risk — from
    EITHER side of the pair. This is checked symmetrically here (not
    only "B is NTM"): `_net_commodity_group` walks options by |theta|
    DESCENDING, and a near-the-money leg typically carries the LARGEST
    |theta|, so the NTM leg is usually A, not B. Excluding only
    NTM-as-B would leave an NTM-as-A still free to pick an ITM partner
    and net it away. The one carve-out is `_exp_opt_same_contract` —
    A and B at the identical (strike, type) always classify to the SAME
    moneyness, so excluding that pair would also break a genuine
    same-strike hedge whenever it happens to sit in the NTM band.
    """
    aq = remaining_opt.get(id(A), 0)
    best: "Optional[OptionPosition]" = None
    best_t = -1.0
    for B in opts_sorted:
        if B is A:
            continue
        bq = remaining_opt.get(id(B), 0)
        if aq == 0 or bq == 0:
            continue
        if not _exp_opt_pair_valid(A.instrument_type == B.instrument_type, aq, bq):
            continue
        if (A.moneyness == "NTM" or B.moneyness == "NTM") and not _exp_opt_same_contract(A, B):
            continue
        t = abs(B.theta or 0.0)
        if t > best_t:
            best = B
            best_t = t
    return best, best_t


def _exp_opt_long_delta(instrument_type: str, oq: int) -> bool:
    """Return True when the option has a positive delta (long CE or short PE)."""
    return (instrument_type == "CE" and oq > 0) or (instrument_type == "PE" and oq < 0)


def _exp_fut_pair_valid(opt_long_delta: bool, fq: int) -> bool:
    """Return True if the future is a valid delta-offset partner for the option."""
    return (opt_long_delta and fq < 0) or ((not opt_long_delta) and fq > 0)


def _best_fut_partner(
    A: "OptionPosition",
    futures: "list[FuturePosition]",
    remaining_opt: "dict[int, int]",
    remaining_fut: "dict[int, int]",
) -> "tuple[Optional[FuturePosition], int]":
    """Return the best futures netting partner for A (largest |qty|).

    Long CE / Short PE (option delta +) pairs with short futures (qty < 0).
    Short CE / Long PE (option delta -) pairs with long futures (qty > 0).
    Returns (None, 0) when no valid partner exists.

    NTM exclusion (2026-11-23 fix, Part C): an NTM option's settlement
    fate is uncertain, so it is never netted against a future either —
    unlike the opt-opt case above, there is no same-contract carve-out
    possible for a future partner (a future is never "the same
    contract" as an option). `futures` is also filtered upstream by
    `_classify_mcx_group` to only the SPECIFIC contract A's underlying
    group would actually devolve into — see that function's own
    docstring.
    """
    oq = remaining_opt.get(id(A), 0)
    if A.moneyness == "NTM":
        return None, 0
    opt_long_delta = _exp_opt_long_delta(A.instrument_type, oq)
    best: "Optional[FuturePosition]" = None
    best_fq = 0
    for f in futures:
        fq = remaining_fut.get(id(f), 0)
        if oq == 0 or fq == 0:
            continue
        if not _exp_fut_pair_valid(opt_long_delta, fq):
            continue
        afq = abs(fq)
        if afq > best_fq:
            best = f
            best_fq = afq
    return best, best_fq


def _exp_net_one_pair(
    A: "OptionPosition",
    aq: int,
    best_opt: "Optional[OptionPosition]",
    best_fut: "Optional[FuturePosition]",
    remaining_opt: "dict[int, int]",
    remaining_fut: "dict[int, int]",
) -> int:
    """Net A against its best available partner (opt preferred over fut).

    Mutates remaining_opt / remaining_fut in place.
    Returns the updated aq (remaining signed qty for A).
    """
    if best_opt is not None:
        bq  = remaining_opt[id(best_opt)]
        net = min(abs(aq), abs(bq))
        remaining_opt[id(A)]        = aq - net * (1 if aq > 0 else -1)
        remaining_opt[id(best_opt)] = bq - net * (1 if bq > 0 else -1)
    else:
        # best_fut is guaranteed non-None when best_opt is None (caller checked)
        fq  = remaining_fut[id(best_fut)]  # type: ignore[index]
        net = min(abs(aq), abs(fq))
        remaining_opt[id(A)]       = aq - net * (1 if aq > 0 else -1)
        remaining_fut[id(best_fut)] = fq - net * (1 if fq > 0 else -1)  # type: ignore[index]
    return remaining_opt[id(A)]


# `_EXP_IN_FLIGHT_STATUSES`, `_exp_leg_in_flight_this_session`,
# `_exp_verify_cancel_failed_leg`, `_exp_alert_cancel_failed_stale` moved
# to `order_inflight.py` (2026-11-24, audit finding #3) so
# `actions_live.py`'s `_al_maybe_stage_agent_close_hold` can call the
# SAME in-flight guard this engine uses, instead of growing its own
# byte-identical copy. Imported here, under their original names, so
# every existing `patch("backend.api.algo.expiry._exp_leg_in_flight_this_session", ...)`
# call site keeps working unchanged.
from backend.api.algo.order_inflight import (  # noqa: E402
    _EXP_IN_FLIGHT_STATUSES,
    _exp_leg_in_flight_this_session,
    _exp_verify_cancel_failed_leg,
    _exp_alert_cancel_failed_stale,
    _CANCEL_FAILED_ALERTED,
)


def _resolve_segment_close_times(today: "date | None" = None) -> "tuple[dtime, dtime]":
    """Read equity_close and mcx_close from config. Returns (equity_close, mcx_close).

    Pure module-level function (R3 audit fix, 2026-11-29 — extracted
    from `ExpiryEngine._parse_segment_close_times`, which never used
    `self` at all, so `order_release.py` can resolve the same close
    times without constructing a real `ExpiryEngine` instance, which has
    `__init__` side effects (`/admin/settings` reads) it has no reason
    to pay for just to read today's close times).

    Routes each segment's `sessions` list through
    `resolve_dst_aware_sessions()` — the documented SSOT for the YAML
    `market_segments` config (see CLAUDE.md's "MCX DST-aware non-agri
    close time") — before reading its `end` time, so the commodity
    segment's resolved close tracks the real US-DST-dependent MCX
    non-agri close (23:30 in-DST, 23:55 in the US-winter window)
    instead of the static legacy `hours_end` literal, which always
    reads 23:30 regardless of season. Equity/NSE is untouched by the
    resolver (it is keyed on `holiday_exchange == "MCX"`), so its
    close is still read the old way. Falls back to the legacy
    `hours_end` field — same default as before this fix — whenever a
    segment carries no `sessions` list at all (not the current
    production YAML shape, but a config this function must not
    mishandle).

    `today` defaults to the real IST date — tests/callers may pass an
    explicit date to pin the DST-season resolution.
    """
    from backend.shared.helpers.date_time_utils import resolve_dst_aware_sessions
    if today is None:
        today = timestamp_indian().date()
    segments = config.get("market_segments", {})
    equity_close = dtime(15, 30)
    mcx_close    = dtime(23, 30)
    for name, seg in segments.items():
        resolved_sessions = resolve_dst_aware_sessions(seg, today)
        end_str = (
            resolved_sessions[-1].get("end")
            if resolved_sessions
            else seg.get("hours_end", "15:30")
        )
        h, m = map(int, end_str.split(":"))
        if name == "equity":
            equity_close = dtime(h, m)
        elif name == "commodity":
            mcx_close = dtime(h, m)
    return equity_close, mcx_close


# R6 audit fix (2026-11-29): the generic NFO-vs-MCX exchange routing in
# `_fetch_future_positions`/`_fetch_option_positions`
# (`inst_exchange = "NFO" if exchange in ("NSE", "NFO") else "MCX"`)
# silently misrouted a BFO (BSE F&O — SENSEX/BANKEX) or NCO exchange
# position into the MCX instrument list, where the lookup almost always
# misses and the position is dropped with zero visibility — no log, no
# alert, it just vanishes from `scan_positions()`'s output. A full BFO/
# SENSEX implementation is explicitly OUT OF SCOPE for this fix; the fix
# is to make the gap LOUD instead of silent (see the two call sites'
# own `logger.critical(...)` calls, mirroring the existing UNKNOWN-
# moneyness alert convention `actions_live.py:_action_live_expiry_
# auto_close` already uses for "found something I can't classify, do
# NOT claim a false all-clear").
_EXP_UNSUPPORTED_EXCHANGES = frozenset({"BFO", "NCO"})


def _exp_is_unsupported_exchange(exchange: "str | None") -> bool:
    """True for a position exchange this engine's routing cannot yet
    classify at all (BFO/NCO) — see `_EXP_UNSUPPORTED_EXCHANGES`'s own
    comment. Callers must alert loudly and skip, never silently feed
    this into the NFO/MCX ternary."""
    return (exchange or "").upper() in _EXP_UNSUPPORTED_EXCHANGES


def _close_time_utc_for_exchange(exchange: str, equity_close_utc: datetime,
                                 mcx_close_utc: datetime) -> datetime:
    """Module-level counterpart to `ExpiryEngine._close_time_utc_for_exchange`
    (R3 audit fix, 2026-11-29) — same two-bucket rule, usable by
    `order_release.py` without an engine instance."""
    return mcx_close_utc if (exchange or "").upper() in ("MCX", "NCO") else equity_close_utc


def _resolve_exchange_close_utc(exchange: str, today: "date | None" = None) -> datetime:
    """One-call convenience wrapper (R3 audit fix, 2026-11-29): resolve
    *exchange*'s own session-close instant for *today*, already combined
    with the date and converted to UTC — the exact shape `order_release.py`'s
    `_chase_released` needs for `ChaseConfig.rejection_hold_close_time_utc`,
    without duplicating the IST-combine-then-UTC-convert dance
    `ExpiryEngine.close_positions()` already does inline."""
    from zoneinfo import ZoneInfo
    if today is None:
        today = timestamp_indian().date()
    equity_close_t, mcx_close_t = _resolve_segment_close_times(today)
    _ist = ZoneInfo("Asia/Kolkata")
    equity_close_utc = datetime.combine(today, equity_close_t, tzinfo=_ist).astimezone(timezone.utc)
    mcx_close_utc = datetime.combine(today, mcx_close_t, tzinfo=_ist).astimezone(timezone.utc)
    return _close_time_utc_for_exchange(exchange, equity_close_utc, mcx_close_utc)


class ExpiryEngine:
    def __init__(self, on_event: Callable | None = None, agent_id: "int | None" = None,
                 agent_slug: "str | None" = None):
        self.state = ExpiryState()
        self.on_event = on_event
        # The firing agent's row id (expiry-day-*-itm-auto-close), when known
        # — threaded into every chase_order()/record_held_order() call this
        # engine makes so failure/hold alerts correctly label "Agent"/
        # "Agent Bracket" instead of defaulting to "Manual".
        self._agent_id = agent_id
        # 2026-11-29 fix (audit finding D2): the real firing agent's own
        # slug, when known — threaded into the AlgoOrder row this engine's
        # direct-chase branch now persists (see close_positions()'s own
        # comment). Without a real slug, `_write_live_order`'s
        # `source=f"agent:{getattr(agent, 'slug', action_type)}"` reads
        # "agent:None" for a bare `SimpleNamespace(slug=None)` shim —
        # `getattr()` only falls back to its default when the attribute is
        # MISSING, never when it exists with value `None`. Falls back to a
        # descriptive literal (not `None`) when the one production caller
        # (`_action_live_expiry_auto_close`) omits it or an older caller
        # doesn't pass it at all.
        self._agent_slug = agent_slug or "expiry-close"
        # Settings live in DB now (algo.*); YAML `algo:` block is the
        # boot-time fallback. Re-read on every engine construction so a
        # tweak via /admin/settings takes effect on the next chase run
        # without a service restart.
        from backend.shared.helpers.settings import get_int, get_float
        self._algo_cfg = config.get("algo", {})
        self._ntm_buffer = get_float(
            "algo.expiry_ntm_buffer_pct",
            float(self._algo_cfg.get("expiry_ntm_buffer_pct", 2.0)))
        # `_start_offset_h`/`_rescan_min` (algo.expiry_start_offset_hours/
        # algo.expiry_rescan_minutes) removed (2026-11-24, audit finding
        # #15) — both were read only by `run()`/`_run_nfo_close()`/
        # `_run_mcx_close()`, deleted below as fully dead code once Part C
        # retired their only production caller. See the removed settings'
        # own SEEDS entries (settings.py) for the matching cleanup.
        self._chase_cfg = ChaseConfig(
            interval_seconds=get_int(
                "algo.chase_interval_seconds",
                int(self._algo_cfg.get("chase_interval_seconds", 20))),
            aggression_step=get_float(
                "algo.aggression_step",
                float(self._algo_cfg.get("aggression_step", 0.10))),
            max_attempts=get_int(
                "algo.max_attempts",
                int(self._algo_cfg.get("max_attempts", 20))),
        )
        self._instruments_cache: dict = {}  # exchange → list of instruments

    def _emit(self, event_type: str, detail: dict = None):
        if self.on_event:
            try:
                self.on_event(event_type, detail or {})
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Instrument cache (loaded once per day per exchange)
    # ------------------------------------------------------------------

    def _load_instruments(self, exchange: str) -> list:
        """Load instruments for an exchange. Cached for the day.

        Routes through the Broker ABC so the call hops to conn_service
        when RAMBOQ_USE_CONN_SERVICE=1 — the main API holds no Kite
        session in that mode.

        2026-11-29 fix (audit finding R1): used to pick `all_brokers()[0]`
        unconditionally — the FIRST loaded account regardless of health or
        shape. A Kite account mid-login-cooloff sorting first raised here;
        a Dhan account sorting first returned instrument rows with no
        `instrument_type`/`expiry`/`strike` (`dhan.py` never sets them),
        silently dropping every option from this scan. Routes through
        `get_market_data_broker()` instead — the project's documented SSOT
        for exactly this selection problem (operator pin > priority sort,
        with automatic per-call failover via `PriceBroker`). Its own
        `instruments()` method already falls through to the next broker
        on a Dhan/Groww-shaped (non-Kite-shaped) response
        (`_instruments_has_kite_shape`), and on a cooling-off Kite login
        (`PriceBroker._try()`'s own cooloff skip) — this fix is a pure
        chokepoint swap, no new logic needed here.
        """
        if exchange in self._instruments_cache:
            return self._instruments_cache[exchange]

        from backend.brokers.registry import get_market_data_broker
        try:
            broker = get_market_data_broker()
        except Exception as e:
            logger.error(
                f"Expiry: no market-data broker available to load {exchange} "
                f"instruments: {e}"
            )
            return []
        try:
            instruments = broker.instruments(exchange)
        except Exception as e:
            logger.error(f"Expiry: failed to load {exchange} instruments: {e}")
            return []
        if not instruments:
            logger.warning(
                f"Expiry: every broker returned 0 usable {exchange} "
                f"instruments — not caching; retrying next call"
            )
            return []
        self._instruments_cache[exchange] = instruments
        logger.info(f"Expiry: loaded {len(instruments)} instruments for {exchange}")
        return instruments

    def _get_instrument_info(self, exchange: str, tradingsymbol: str) -> dict | None:
        """Find instrument details by tradingsymbol."""
        instruments = self._load_instruments(exchange)
        for inst in instruments:
            if inst["tradingsymbol"] == tradingsymbol:
                return inst
        return None

    # ------------------------------------------------------------------
    # Position scanning
    # ------------------------------------------------------------------

    def _fetch_future_positions(self) -> list[FuturePosition]:
        """Same shape as _fetch_option_positions but filters to FUT
        legs. Used by the MCX netting pass as delta-offset partners
        for ITM commodity options."""
        raw_dfs = broker_apis.fetch_positions()
        out: list[FuturePosition] = []
        for df in raw_dfs:
            if df.empty:
                continue
            for _, row in df.iterrows():
                exchange = row.get("exchange", "")
                symbol   = row.get("tradingsymbol", "")
                qty      = int(row.get("quantity", 0))
                if qty == 0:
                    continue
                if _exp_is_unsupported_exchange(exchange):
                    logger.critical(
                        f"[EXPIRY] {symbol} ({row.get('account', '')}) is on "
                        f"{exchange} — BFO/SENSEX and NCO are NOT YET "
                        f"supported by this engine's instrument-exchange "
                        f"routing (the generic NFO-vs-MCX ternary would "
                        f"silently misroute it into the MCX instrument "
                        f"list and it would vanish with no classification "
                        f"at all). Skipping — this position needs MANUAL "
                        f"review for expiry-day risk; it will NOT be "
                        f"auto-closed by this engine."
                    )
                    continue
                inst_exchange = "NFO" if exchange in ("NSE", "NFO") else "MCX"
                inst = self._get_instrument_info(inst_exchange, symbol)
                if not inst:
                    continue
                if inst.get("instrument_type", "") != "FUT":
                    continue
                out.append(FuturePosition(
                    account=row.get("account", ""),
                    tradingsymbol=symbol,
                    underlying=inst.get("name", ""),
                    quantity=qty,
                    product=row.get("product", "NRML"),
                ))
        return out

    def _compute_theta(self, pos: OptionPosition, *, ref: "datetime | None" = None) -> float:
        """Per-share daily theta via Black-Scholes. Uses a flat IV of
        0.15 (commodity options near expiry — IV barely matters for
        theta when the option is deep ITM/OTM and T → 0). Returns 0
        on degenerate inputs (no spot, no strike, expired). Safe to
        call for every position; failures fall back to 0.

        `ref` (2026-11 condition-resolver re-base): `days_to_expiry`
        defaults to the real wall clock when `ref` is None — fine for
        every live `scan_positions()` caller (a real broker scan always
        happens "now"), but a condition resolver runs against
        `ctx.now`, which a sim/replay/test context can set to an
        arbitrary historical instant. Passing `ref=ctx.now` through
        keeps theta (and therefore the greedy netting priority it
        drives) anchored to the SAME clock the rest of the condition
        evaluation uses, instead of silently reading the live clock
        mid-test. Every existing `scan_positions()` call site omits
        `ref`, so its behaviour is unchanged."""
        try:
            from backend.api.algo.derivatives import (
                greeks, greeks_76, days_to_expiry, DEFAULT_RISK_FREE,
                mcx_non_agri_close_time,
            )
            if pos.underlying_ltp <= 0 or pos.strike <= 0:
                return 0.0
            is_mcx = pos.exchange == "MCX"
            if is_mcx:
                # DST-aware: 23:30 IST in-DST, 23:55 IST in the US-winter
                # window — see mcx_non_agri_close_time()'s own docstring
                # and CLAUDE.md's "MCX DST-aware non-agri close time".
                # Was previously hardcoded (23, 30) year-round, which
                # silently zeroed theta (T<=0 at 23:31) up to 24 minutes
                # before MCX's real winter close — theta drives
                # `_net_commodity_group`'s greedy netting priority, so a
                # stale T=0 could pick the wrong leg to leave open.
                _close_t = mcx_non_agri_close_time(pos.expiry)
                close_time = (_close_t.hour, _close_t.minute)
            else:
                close_time = (15, 30)
            d = float(days_to_expiry(pos.expiry, ref=ref, close_time=close_time))
            T_years = d / 365.25
            if T_years <= 0:
                return 0.0
            sigma = 0.15
            # MCX commodity options: underlying_ltp is the matching futures
            # contract price, not a cash spot — price via Black-76.
            g_fn = greeks_76 if is_mcx else greeks
            g = g_fn(pos.underlying_ltp, pos.strike, T_years,
                     DEFAULT_RISK_FREE, sigma, pos.instrument_type)
            return float(g.get("theta", 0.0))
        except Exception:
            return 0.0

    def _net_commodity_group(
        self,
        options: list[OptionPosition],
        futures: list[FuturePosition],
    ) -> None:
        """4-rule greedy theta-priority netting + futures offset.

        Mutates each option's `residual_qty` field in place. Rules:
          1. Long CE  + Short CE  (same opt type, opposite sign)
          2. Long PE  + Short PE
          3. Long CE  + Long PE   (both receive at settlement, no
                                   close while spot stays in band)
          4. Short CE + Short PE  (locked-in payment)
        Plus futures-as-delta-offset:
          5. Long CE  + Short FUT (Long CE delta +1 vs Short FUT -1)
          6. Long PE  + Long FUT
          7. Short CE + Long FUT
          8. Short PE + Short FUT

        Greedy: at each step, walk options by |theta| DESC, find the
        valid partner (option or future) with highest |theta| for
        options or largest |qty| for futures, net by min(|qty|).
        Mirrors the frontend Close-tab algorithm so the agent and the
        operator UI agree on what stays in the close list.
        """
        if not options:
            return

        # remaining_opt / remaining_fut tracks unmatched signed qty.
        remaining_opt: dict[int, int] = {id(o): o.quantity for o in options}
        remaining_fut: dict[int, int] = {id(f): f.quantity for f in futures}
        opts_sorted = sorted(options, key=lambda o: abs(o.theta or 0.0), reverse=True)

        for A in opts_sorted:
            aq = remaining_opt.get(id(A), 0)
            while aq != 0:
                best_opt, _ = _best_opt_partner(A, opts_sorted, remaining_opt)
                best_fut, _ = _best_fut_partner(A, futures, remaining_opt, remaining_fut)
                if not best_opt and not best_fut:
                    break
                aq = _exp_net_one_pair(
                    A, aq, best_opt, best_fut,
                    remaining_opt, remaining_fut,
                )

        for o in options:
            o.residual_qty = remaining_opt.get(id(o), 0)

    def _fetch_option_positions(self) -> list[OptionPosition]:
        """Fetch all option positions across all accounts with instrument metadata."""
        import pandas as pd

        raw_dfs = broker_apis.fetch_positions()
        all_positions = []

        for df in raw_dfs:
            if df.empty:
                continue
            for _, row in df.iterrows():
                exchange = row.get("exchange", "")
                symbol = row.get("tradingsymbol", "")
                qty = int(row.get("quantity", 0))

                if qty == 0:
                    continue

                if _exp_is_unsupported_exchange(exchange):
                    logger.critical(
                        f"[EXPIRY] {symbol} ({row.get('account', '')}) is on "
                        f"{exchange} — BFO/SENSEX and NCO are NOT YET "
                        f"supported by this engine's instrument-exchange "
                        f"routing (the generic NFO-vs-MCX ternary would "
                        f"silently misroute it into the MCX instrument "
                        f"list and it would vanish with no classification "
                        f"at all). Skipping — this position needs MANUAL "
                        f"review for expiry-day risk; it will NOT be "
                        f"auto-closed by this engine."
                    )
                    continue

                # Look up instrument to get expiry, strike, type
                inst_exchange = "NFO" if exchange in ("NSE", "NFO") else "MCX"
                inst = self._get_instrument_info(inst_exchange, symbol)
                if not inst:
                    continue

                inst_type = inst.get("instrument_type", "")
                if inst_type not in ("CE", "PE"):
                    continue  # not an option

                all_positions.append(OptionPosition(
                    account=row.get("account", ""),
                    tradingsymbol=symbol,
                    exchange=inst_exchange,
                    instrument_type=inst_type,
                    underlying=inst.get("name", ""),
                    strike=float(inst.get("strike", 0)),
                    expiry=_coerce_expiry_date(inst.get("expiry")),
                    quantity=qty,
                    product=row.get("product", "NRML"),
                ))

        return all_positions

    def _classify_moneyness(self, pos: OptionPosition) -> str:
        """Classify option as ITM, ATM, NTM, or OTM based on underlying LTP."""
        if pos.underlying_ltp <= 0:
            return "UNKNOWN"

        if pos.instrument_type == "CE":
            diff_pct = (pos.underlying_ltp - pos.strike) / pos.strike * 100
        else:  # PE
            diff_pct = (pos.strike - pos.underlying_ltp) / pos.strike * 100

        if diff_pct > self._ntm_buffer:
            return "ITM"
        elif diff_pct > 0:
            return "NTM"  # near the money — within buffer
        elif abs(diff_pct) < 0.5:
            return "ATM"
        else:
            return "OTM"

    def _mcx_front_month_symbol(self, root: str) -> str | None:
        """Resolve a bare MCX commodity root (e.g. 'GOLD') to its current
        front-month FUT tradingsymbol (e.g. 'GOLD26OCTFUT').

        2026-10-29 fix (audit finding): Kite's instrument master 'name'
        field is the bare underlying name, never a quotable symbol on
        its own — f"MCX:{root}" (e.g. "MCX:GOLD") is NOT a valid Kite
        quote key. This silently made every MCX underlying_ltp lookup
        fail, so every MCX expiring leg classified as moneyness=UNKNOWN
        and was never flagged for closing — the exact bug class
        `options_helpers.py:_resolve_commodity_spot()` already guards
        against elsewhere in this codebase (it quotes a RESOLVED
        contract symbol, never the bare name). Reuses this engine's own
        already-loaded, synchronous instrument cache (self._load_
        instruments) rather than the async symbol_resolver.py helpers,
        since this whole call chain (scan_positions -> _fetch_
        underlying_ltps) is sync. "Front month" here is simply the
        nearest FUT contract for this root whose expiry hasn't yet
        passed (today's own expiry counts, since the contract is still
        tradeable through its own expiry day) — this is a spot-price
        lookup for moneyness classification, not a rollover/settlement
        decision, so the stricter is_mcx_future_still_current() freeze
        window doesn't apply here.
        """
        today = timestamp_indian().date()
        candidates = []
        for inst in self._load_instruments("MCX"):
            if inst.get("instrument_type") != "FUT":
                continue
            if (inst.get("name") or "").upper() != (root or "").upper():
                continue
            exp = _coerce_expiry_date(inst.get("expiry"))
            if not exp or exp < today:
                continue
            candidates.append((exp, inst.get("tradingsymbol")))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0])
        return candidates[0][1]

    def _fetch_underlying_ltps(self, positions: list[OptionPosition]) -> dict:
        """Fetch LTPs for all unique underlyings.

        Routes through the Broker ABC so the call hops to conn_service
        when RAMBOQ_USE_CONN_SERVICE=1.

        2026-11-29 fix (audit finding R1): see `_load_instruments`'s own
        docstring — same fix, same reasoning. `get_market_data_broker()`
        replaces the old `all_brokers()[0]` pick, so a cooling-off Kite
        login or a Dhan/Groww account sorting first no longer silently
        returns `{}`/a stripped-shape LTP response for every underlying
        in this scan; `PriceBroker.ltp()`'s own `_ltp_has_data` guard
        already falls through to the next broker on an empty/no-data
        response per symbol.
        """
        from backend.brokers.registry import get_market_data_broker
        try:
            broker = get_market_data_broker()
        except Exception as e:
            logger.error(f"Expiry: no market-data broker available for underlying LTPs: {e}")
            return {}

        # Map underlying name to its index/futures symbol for LTP.
        # For equity indices: use Kite's canonical key (NSE:NIFTY 50,
        # NSE:NIFTY BANK, etc.) via _NSE_INDEX_QUOTE_KEYS — bare
        # "NSE:NIFTY" is an invalid Kite key and returns nothing. Plain
        # stock underlyings quote directly under their own symbol
        # ("NSE:RELIANCE"), so the f"NSE:{p.underlying}" fallback is
        # correct for those.
        # For commodities: resolve the real front-month FUT symbol first
        # (see _mcx_front_month_symbol's own docstring for why the bare
        # name alone is not a valid Kite key) — tracked via
        # symbol_to_root so the result can be mapped back to the
        # underlying root the rest of this engine keys on.
        symbols = set()
        symbol_to_root: dict[str, str] = {}
        unresolved_mcx_roots: set[str] = set()
        for p in positions:
            if p.exchange == "NFO":
                kite_key = _NSE_INDEX_QUOTE_KEYS.get(p.underlying, f"NSE:{p.underlying}")
                symbols.add(kite_key)
            else:
                front = self._mcx_front_month_symbol(p.underlying)
                if not front:
                    unresolved_mcx_roots.add(p.underlying)
                    continue
                symbols.add(f"MCX:{front}")
                symbol_to_root[front] = p.underlying

        if unresolved_mcx_roots:
            logger.error(
                f"Expiry: no current MCX front-month future found for "
                f"underlying(s) {sorted(unresolved_mcx_roots)} — LTP lookup "
                f"skipped, moneyness will read UNKNOWN for these legs"
            )

        if not symbols:
            return {}

        try:
            data = broker.ltp(list(symbols))
            ltps: dict[str, float] = {}
            for kite_k, val in data.items():
                suffix = kite_k.split(":", 1)[1] if ":" in kite_k else kite_k
                underlying = symbol_to_root.get(suffix) or _KITE_KEY_TO_UNDERLYING.get(suffix, suffix)
                ltps[underlying] = val.get("last_price", 0.0)
            return ltps
        except Exception as e:
            logger.error(f"Expiry: LTP fetch failed: {e}")
            return {}

    def _classify_nfo_positions(self, expiring: "list[OptionPosition]") -> None:
        """Flag NFO ITM/NTM positions for closing (no netting exception)."""
        for p in expiring:
            if p.exchange == "NFO" and p.moneyness in ("ITM", "NTM"):
                p.needs_close = True
                p.close_reason = f"Equity {p.moneyness} — must close before expiry"

    def _classify_mcx_group(
        self,
        acct: str,
        underlying: str,
        group: "list[OptionPosition]",
        all_futs: "list[FuturePosition]",
    ) -> None:
        """Net one MCX (account, underlying, expiry) group and flag residual.

        2026-11-23 fix (Part C): `futs` is now ALSO filtered to the
        SPECIFIC contract each option in `group` would actually devolve
        into at settlement (`_future_matches_option_devolvement`), not
        merely "same account + same underlying". A future at a
        DIFFERENT contract month is a genuinely separate position on
        the exchange's books — it does not automatically offset the
        devolved position an expiring option turns into, and must never
        be accepted as a netting partner. Every member of `group`
        shares the same (account, underlying, expiry) key by
        construction (`_classify_expiring_positions`'s own grouping),
        so in the common case they all resolve the same target; the
        per-option `any(...)` check below is still correct when they
        don't (e.g. an unparseable symbol resolves no target at all and
        contributes nothing — fails closed, never "any FUT").
        """
        futs = [
            f for f in all_futs
            if f.account == acct and f.underlying == underlying
            and any(_future_matches_option_devolvement(p.tradingsymbol, f.tradingsymbol)
                    for p in group)
        ]
        self._net_commodity_group(group, futs)
        for p in group:
            if p.residual_qty != 0:
                p.needs_close = True
                p.close_reason = (
                    f"MCX unhedged {p.moneyness} after 4-rule netting "
                    f"(residual qty {p.residual_qty:+d}; "
                    f"theta={p.theta:.3f})"
                )
            else:
                logger.info(
                    f"Expiry: MCX {p.tradingsymbol} ({acct}) fully netted, "
                    f"no close needed."
                )

    def _classify_expiring_positions(
        self,
        expiring: list[OptionPosition],
        all_futs: list[FuturePosition],
    ) -> None:
        """Mark each expiring position with needs_close and close_reason.

        NFO: all ITM + NTM are flagged unconditionally (no netting exception).
        MCX: apply 4-rule + futures greedy theta-priority netting per
             (account, underlying, expiry) group; only non-zero residual qty
             is flagged for closing.  Mutates positions in place.
        """
        self._classify_nfo_positions(expiring)

        # Commodity (MCX) — 4-rule + futures greedy theta netting per group.
        mcx_in_money = [
            p for p in expiring
            if p.exchange == "MCX" and p.moneyness in ("ITM", "NTM")
        ]
        groups: dict[tuple[str, str, date], list[OptionPosition]] = {}
        for p in mcx_in_money:
            groups.setdefault((p.account, p.underlying, p.expiry), []).append(p)

        for (acct, underlying, _expiry), group in groups.items():
            self._classify_mcx_group(acct, underlying, group, all_futs)

    def classify_prepared(
        self,
        expiring: list[OptionPosition],
        all_futs: list[FuturePosition],
        *,
        ref: "datetime | None" = None,
    ) -> None:
        """Pure, no-I/O classification step — SSOT shared by
        `scan_positions()` (real broker-fetched data) and
        `classify_from_context()` (the `ctx.position_rows`/
        `ctx.spot_prices` adapter used by the `expiry-mcx-risk-alert`/
        `expiry-nfo-risk-alert` condition resolvers, see
        `grammar_tokens/scope_positions_expiring_today_mcx_unhedged.py`).

        Takes `expiring` with `underlying_ltp` ALREADY populated (the
        two callers source that differently — a live `broker.ltp()`
        call here, `ctx.spot_prices` there) and computes moneyness,
        theta, and the real 4-rule MCX netting + NFO ITM/NTM
        classification in place. Mutates `expiring`'s own
        `moneyness`/`theta`/`residual_qty`/`needs_close`/`close_reason`
        fields — never a second, independently-reimplemented copy of
        this math, so the condition path and the alert/auto-close
        action path can never disagree about the same position.
        """
        for p in expiring:
            p.moneyness = self._classify_moneyness(p)
            p.theta = self._compute_theta(p, ref=ref)
            p.residual_qty = p.quantity   # default before netting
        self._classify_expiring_positions(expiring, all_futs)

    def scan_positions(self) -> list[OptionPosition]:
        """
        Scan all option positions and identify those expiring today
        that need closing.

        Rules (mirrors the frontend /admin/options Close tab):
          • Equity (NFO): every ITM + NTM contract closes — Zerodha
            doesn't net-settle pairs; STT on ITM longs and physical
            settlement is the trap.
          • Commodity (MCX): per (account, underlying, expiry) group,
            apply the 4-rule greedy theta-priority netting (long-CE ↔
            short-CE, long-PE ↔ short-PE, long-CE ↔ long-PE, short-CE
            ↔ short-PE) PLUS same-underlying FUT positions as delta-
            offset partners (Long-CE ↔ Short-FUT, Long-PE ↔ Long-FUT,
            etc.). Residual (non-zero) qty after netting is what
            needs closing.
        """
        today = timestamp_indian().date()
        self.state.status = "scanning"
        self._emit("scan_start", {"date": str(today)})

        # Fetch options + futures (futures used as MCX offset partners).
        all_opts = self._fetch_option_positions()
        all_futs = self._fetch_future_positions()
        logger.info(f"Expiry: found {len(all_opts)} option, {len(all_futs)} future positions")

        # Filter to today's expiry. `all_futs` itself is NOT expiry-
        # filtered here — `_classify_mcx_group` narrows it per group to
        # only the specific contract each option would actually devolve
        # into (`_future_matches_option_devolvement`), not merely "same
        # underlying" (2026-11-23 fix, Part C — reverses the prior
        # "even if the future itself expires on a different date"
        # design, which risked netting against an unrelated contract).
        expiring = [p for p in all_opts if p.expiry == today]
        logger.info(f"Expiry: {len(expiring)} positions expiring today ({today})")

        if not expiring:
            self.state.status = "idle"
            self._emit("scan_complete", {"count": 0})
            return []

        # Fetch underlying LTPs.
        ltps = self._fetch_underlying_ltps(expiring)

        # Resolve underlying LTP, then run the shared pure classifier
        # (moneyness + theta + 4-rule netting) — see classify_prepared()'s
        # own docstring for why this is factored out as the SSOT.
        for p in expiring:
            p.underlying_ltp = ltps.get(p.underlying, 0)
        self.classify_prepared(expiring, all_futs)

        to_close = [p for p in expiring if p.needs_close]
        self.state.positions = expiring
        self.state.last_scan = timestamp_display()

        self._emit("scan_complete", {
            "total_expiring": len(expiring),
            "to_close": len(to_close),
            "positions": [
                {"account": p.account, "symbol": p.tradingsymbol,
                 "exchange": p.exchange, "qty": p.quantity,
                 "moneyness": p.moneyness, "strike": p.strike,
                 "underlying_ltp": p.underlying_ltp}
                for p in to_close
            ],
        })

        logger.info(f"Expiry: {len(to_close)} positions to close")
        return to_close

    # ------------------------------------------------------------------
    # Closing orchestration
    # ------------------------------------------------------------------

    def _close_time_utc_for_exchange(self, exchange: str,
                                     equity_close_utc: datetime,
                                     mcx_close_utc: datetime) -> datetime:
        """Pick the already-resolved (DST-aware, UTC) session-close
        instant for `exchange` — MCX/NCO use the commodity close,
        everything else (NFO/NSE/BFO) uses the equity close. Mirrors
        `_fetch_future_positions`'s own two-bucket exchange convention."""
        return mcx_close_utc if (exchange or "").upper() in ("MCX", "NCO") else equity_close_utc

    async def _flush_staged_hold_alerts(self, staged_holds: "list[dict]") -> None:
        """Send ONE batched action-required alert for every leg
        `close_positions()` staged HELD this pass, instead of one alert
        per leg (2026-11-28 noise-reduction fix — see the comment above
        `staged_holds`' declaration in `close_positions()` for the full
        rationale). A no-op when nothing was staged (the common case:
        most passes find nothing newly unhedged). Never raises — a
        failed alert must not surface as a `close_positions()` failure;
        the holds themselves are already committed to the DB regardless."""
        if not staged_holds:
            return
        from types import SimpleNamespace
        from backend.api.algo.actions_live import (
            _al_send_batch_agent_close_hold_alert,
        )
        try:
            await _al_send_batch_agent_close_hold_alert(
                SimpleNamespace(id=self._agent_id, slug=None, name=None),
                staged_holds,
                title_prefix="Expiry close held",
            )
        except Exception as e:
            logger.error(
                f"Expiry: batched hold alert failed for {len(staged_holds)} "
                f"staged leg(s): {e}"
            )

    async def _prepare_direct_chase(
        self, pos: "OptionPosition", txn: str, qty: int,
    ) -> "tuple[ChaseConfig, int] | None":
        """Persist a real AlgoOrder row for a direct (non-held) expiry
        close, BEFORE the caller schedules its `chase_order()` task.

        2026-11-29 fix (audit finding D2, P1) — this branch of
        `close_positions()` only runs when `hold.expiry_close_released`
        is ON (an operator setting, never the default — the default
        stages a HELD row via `record_held_order` instead, which already
        creates its own AlgoOrder row and so was never affected by this
        bug). It used to call `chase_order()` directly with no
        `algo_order_id` at all: `_exp_leg_in_flight_this_session()` (the
        double-close guard in `close_positions()`'s own loop, just above
        this call) queries `AlgoOrder` rows to decide whether a leg is
        already being worked — with no row, a re-fire ~30 minutes later
        could never see this chase, risking a SECOND close that flips the
        position. These chases were also invisible to
        `recover_live_chases()`, the FIFO fill ledger, and `/orders`.
        Mirrors `actions_live._chase_build_tasks`'s own persist-then-
        chase pattern for the sibling `chase_close_positions` action —
        same shape: preflight is NOT re-run here (this engine's own
        `scan_positions()`/netting pass already decided this leg needs
        closing; `chase_order(intent="close")` still carries the G2
        5-lot-cap bypass for a close, same as every other close path).

        Returns `(cfg, algo_order_id)` on success. Returns `None` when
        the AlgoOrder write failed (DB exception) — the caller MUST
        `continue` to the next leg rather than ever call `chase_order()`
        untracked (the exact AlgoOrder #1088 incident class this same
        fail-closed pattern already guards against elsewhere in this
        codebase — see `_on_algo_order_write_failure`'s own docstring).

        Tier aligned to HIGH, matching the released-hold path immediately
        above in `close_positions()` (`price_policy` defaults to
        `"CHASE_HIGH"` there) — both represent the SAME time-pressured
        expiry-day close, so this path has no reason to run at the
        slower `algo.*`-configured tier `self._chase_cfg` (effectively
        MED) it used before this fix. Built via `_live_chase_config`
        (not hand-copied tier constants) so `cfg.level` is also set,
        which stamps `price_policy="CHASE_HIGH"` into any SECONDARY
        repeated-rejection hold this chase later falls into (see R3's
        own fix, chase.py's `_ch_hold_on_repeated_rejection`).

        Also sets `product`/`intent="close"` on the row (a narrow
        follow-up UPDATE, same two-step shape
        `_place_order_set_product_template` already uses for the
        place_order path) — `_write_live_order` itself never sets either
        column. `intent="close"` additionally lets
        `release_repeated_rejection_hold()`'s own close-safety
        re-verification (`_verify_close_still_valid`) recognise this row
        if it is ever rejection-held and later released, instead of
        silently skipping that check. A failure in this follow-up update
        only logs a warning — degraded (wrong `product`/missing
        `intent`) but non-fatal, the same tolerance
        `_place_order_set_product_template` already accepts.
        """
        from types import SimpleNamespace
        from backend.api.algo.actions import _write_live_order
        from backend.api.algo.actions_live import _on_algo_order_write_failure
        from backend.api.routes.orders_helpers import _live_chase_config

        agent_shim = SimpleNamespace(id=self._agent_id, slug=self._agent_slug, name=None)
        price = pos.ltp or None
        oid = await _write_live_order(agent_shim, "expiry_close", {
            "account": pos.account, "symbol": pos.tradingsymbol,
            "exchange": pos.exchange, "side": txn, "qty": qty, "price": price,
        })
        if oid is None:
            await _on_algo_order_write_failure(
                agent_shim, "expiry_close", pos.account, pos.tradingsymbol,
                pos.exchange, txn, qty, price,
            )
            return None

        try:
            from backend.api.database import async_session
            from backend.api.models import AlgoOrder
            from sqlalchemy import update as sa_update
            async with async_session() as s:
                await s.execute(
                    sa_update(AlgoOrder).where(AlgoOrder.id == oid)
                    .values(product=str(pos.product or "NRML"), intent="close")
                )
                await s.commit()
        except Exception as e:
            logger.warning(
                f"Expiry: product/intent follow-up update failed for "
                f"AlgoOrder {oid} ({pos.tradingsymbol}): {e}"
            )

        cfg = _live_chase_config("high", intent="close", product=pos.product)
        cfg.exchange = pos.exchange
        # R3 audit fix (2026-11-29): bound the SECONDARY repeated-
        # rejection hold this chase may fall into
        # (`chase.py:_ch_hold_on_repeated_rejection`) with a real
        # auto-release deadline, same as the PRIMARY expiry-close hold
        # already has (`_EXPIRY_HOLD_RELEASE_POLICY`, actions_live.py).
        # A resolver failure (malformed config, cold cache) must never
        # abort a live close — degrade to no deadline (the exact prior
        # behaviour) and let the close proceed.
        try:
            cfg.rejection_hold_policy = EXPIRY_REJECTION_HOLD_RELEASE_POLICY
            cfg.rejection_hold_close_time_utc = _resolve_exchange_close_utc(pos.exchange)
        except Exception as e:
            logger.warning(
                f"Expiry: rejection-hold close-time resolution failed for "
                f"{pos.tradingsymbol} ({pos.account}) — secondary "
                f"repeated-rejection hold will have no auto-release "
                f"deadline if it occurs: {e}"
            )
        return cfg, oid

    async def close_positions(self, positions: list[OptionPosition],
                              release_policy: "dict | None" = None):
        """Chase-close all flagged positions concurrently. Uses the
        RESIDUAL qty so an MCX leg that paired against a partner only
        gets its un-netted remainder closed. residual_qty defaults to
        the gross quantity in scan_positions, so NFO equity rows
        (which skip the netting pass) close their full position.

        2026-11-22 fix — a re-fire (expiry-day-itm-auto-close's own
        30-min periodic re-scan, or this same engine's legacy NFO
        re-scan loop) used to be "safe to repeat" ONLY while the
        leg's HELD row was still HELD — `record_held_order()`'s dedup
        guard matches on `status == 'HELD'` alone. Once the operator
        releases a hold, `release_held_order()` sets the row to
        `status='OPEN'` and starts chasing it. If that chase is still
        working (a real risk for an illiquid deep-ITM leg on expiry
        day) when the next re-scan runs, the position is still open,
        `needs_close` is still True, the row is no longer HELD, and
        the dedup guard found nothing — so a SECOND HELD row got
        staged for the exact same leg. Releasing that one too placed a
        second real close and flipped the position. `_exp_leg_in_
        flight_this_session()` closes this for both the held-staging
        branch below AND the live-chase branch, so neither path can
        ever act on a leg that already has an unresolved order this
        session.

        2026-11-23 fix (Part C — "it staged unreleasable holds with no
        agent_id"): a HELD expiry-close row with no `agent_id` can
        never be auto-released (`_task_agent_close_auto_release`'s
        kill-switch check needs a real agent to check). This is a
        defense-in-depth refusal: the one production caller
        (`_action_live_expiry_auto_close`) always passes a real
        `agent_id` at construction time, and the legacy caller that
        used to construct this engine with none
        (`_task_expiry_check`) has been retired — but any FUTURE
        caller that forgets to pass `agent_id` is refused here rather
        than silently reproducing the exact bug.

        `release_policy` (Part C) — an optional DSL-expressible hold
        auto-release policy dict (see `order_hold._resolve_hold_auto_
        release_at`'s own docstring for its two shapes), computed by
        the caller. When given, every HELD row staged by this call
        gets a concrete `auto_release_at` deadline resolved against
        this engine's own DST-aware session-close time for the leg's
        exchange (`_parse_segment_close_times`); a hold whose deadline
        can't be resolved (unknown close time, or a malformed policy)
        is refused — the same severity as the agent_id-None refusal
        above — never silently staged with `auto_release_at=None`.
        `release_policy=None` (the default, and the legacy `run()`
        path's implicit value) preserves the exact prior behaviour:
        `auto_release_at` is omitted and the hold never auto-releases.
        """
        self.state.status = "closing"

        # Only resolve today's session-close times when a release_policy
        # is actually in play — the legacy no-policy call path (run()'s
        # own callers, and any test that doesn't pass one) must not pay
        # for, or depend on, this extra config read. Checked via
        # `is not None`, not truthiness: `release_policy=None` is the
        # true "no policy at all" sentinel (preserves the exact prior
        # behaviour); an explicitly-passed-but-EMPTY dict (`{}`) is a
        # caller BUG, not "no policy" — it must still reach the
        # auto_release_at-is-None refusal below, never silently fall
        # back to the legacy no-deadline behaviour.
        equity_close_utc = mcx_close_utc = None
        if release_policy is not None:
            today = timestamp_indian().date()
            from zoneinfo import ZoneInfo
            equity_close_t, mcx_close_t = self._parse_segment_close_times(today)
            _ist = ZoneInfo("Asia/Kolkata")
            equity_close_utc = datetime.combine(today, equity_close_t, tzinfo=_ist).astimezone(timezone.utc)
            mcx_close_utc = datetime.combine(today, mcx_close_t, tzinfo=_ist).astimezone(timezone.utc)

        tasks = []
        # 2026-11-28 noise-reduction fix (operator: "the real functionality
        # ... should add the messages to log with proper tags so that the
        # alert agent picks them and show in alert notification" — applied
        # here to the hold-staging alert specifically) — legs staged HELD
        # in this one `close_positions()` pass used to each fire their own
        # `_al_send_agent_close_hold_alert` call immediately (see the
        # 2026-11-24 comment this replaces, "one per staged leg (a single
        # expiry-day pass can stage several)"). With 4+ ITM legs staged in
        # one scan, that produced 4+ separate action-required pushes for
        # what the operator should see as ONE batch review. `staged_holds`
        # accumulates every leg this pass actually stages; ONE alert is
        # sent after the loop, grouped by account — same "Account: X /
        # side qty symbol" shape `_v2_expiry_account_lines()` already uses
        # for the pre-close reminder (not imported directly — importing
        # agent_engine.py here would add a module coupling this file
        # doesn't otherwise have; `_al_send_batch_agent_close_hold_alert`
        # builds its own grouped text locally).
        staged_holds: list[dict] = []
        try:
            for pos in positions:
                effective = pos.residual_qty
                if effective == 0:
                    continue   # fully netted; nothing to close
                # Determine transaction type: close long → SELL, close short → BUY
                txn = "SELL" if effective > 0 else "BUY"
                qty = abs(effective)
                if await _exp_leg_in_flight_this_session(pos.account, pos.tradingsymbol,
                                                          pos.exchange, txn,
                                                          product=pos.product):
                    logger.info(
                        f"Expiry: {pos.tradingsymbol} ({pos.account}) already has an "
                        f"unresolved order this session (HELD/OPEN/CANCEL_FAILED) — "
                        f"skipping re-stage/re-chase"
                    )
                    continue
                if expiry_close_held():
                    if self._agent_id is None:
                        logger.error(
                            f"Expiry: refusing to stage HELD close for {pos.tradingsymbol} "
                            f"({pos.account}) — this ExpiryEngine has no agent_id, and a "
                            f"HELD row with no agent_id can never be auto-released. "
                            f"Skipping this leg; it needs manual attention."
                        )
                        continue
                    # 2026-11-24 fix (audit finding #1): without this check, an
                    # operator-cancelled EXPIRY_CLOSE hold was silently re-staged
                    # on the next re-fire (this agent's own cooldown) and could
                    # auto-release into a real chase near close, directly
                    # overriding the explicit cancel. Reuses the exact same
                    # generic, category-agnostic check `_al_maybe_stage_agent_
                    # close_hold` already uses for AGENT_CLOSE — discriminated
                    # purely by `agent_id` + identity + `status=='CANCELLED'
                    # AND broker_order_id==''`, with no HoldCategory coupling.
                    # Deliberately NOT a change to `_EXP_IN_FLIGHT_STATUSES`
                    # (CANCELLED must stay excluded from that set — see this
                    # check's own sibling function for why).
                    from backend.api.algo.actions_live import (
                        _al_agent_close_recently_cancelled_this_session,
                    )
                    if await _al_agent_close_recently_cancelled_this_session(
                        self._agent_id, pos.account, pos.tradingsymbol, pos.exchange, txn,
                    ):
                        logger.info(
                            f"Expiry: {pos.tradingsymbol} ({pos.account}) {txn} was "
                            f"explicitly cancelled earlier this session — suppressing "
                            f"re-stage"
                        )
                        continue
                    auto_release_at = None
                    price_policy = "CHASE_MED"
                    if release_policy is not None:
                        held_at = datetime.now(timezone.utc)
                        close_time = self._close_time_utc_for_exchange(
                            pos.exchange, equity_close_utc, mcx_close_utc)
                        auto_release_at = _resolve_hold_auto_release_at(
                            release_policy, held_at, close_time, held_at,
                            default_chase_tier="high",
                        )
                        if auto_release_at is None:
                            logger.error(
                                f"Expiry: refusing to stage HELD close for "
                                f"{pos.tradingsymbol} ({pos.account}) — release_policy "
                                f"{release_policy!r} could not resolve an auto-release "
                                f"deadline (close_time={close_time!r}). Staging an "
                                f"unreleasable hold is exactly the bug this guard "
                                f"exists to prevent. Skipping this leg; it needs "
                                f"manual attention."
                            )
                            continue
                        tier = (release_policy.get("floor_tier") or "high").upper()
                        price_policy = f"CHASE_{tier}"
                    held_row_id = await record_held_order(
                        HoldCategory.EXPIRY_CLOSE,
                        account=pos.account, symbol=pos.tradingsymbol,
                        exchange=pos.exchange, side=txn, qty=qty,
                        product=pos.product, reason="expiry close (held by default)",
                        agent_id=self._agent_id,
                        price_policy=price_policy,
                        auto_release_at=auto_release_at,
                    )
                    # 2026-11-28 fix: accumulate instead of alerting
                    # immediately — see the comment above `staged_holds`'
                    # own declaration for why. One batched alert fires
                    # after the loop (in the `finally` below), covering
                    # every leg genuinely staged this pass.
                    if held_row_id is not None:
                        staged_holds.append({
                            "held_order_id": held_row_id,
                            "account": pos.account,
                            "symbol": pos.tradingsymbol,
                            "exchange": pos.exchange,
                            "side": txn,
                            "qty": qty,
                            "reason": "expiry close (held by default)",
                        })
                    continue

                built = await self._prepare_direct_chase(pos, txn, qty)
                if built is None:
                    # AlgoOrder pre-persist failed (DB exception) — fail
                    # closed. Never call chase_order() without a tracking
                    # row behind it (see `_prepare_direct_chase`'s own
                    # docstring). Other legs in this same pass proceed.
                    continue
                cfg, oid = built

                async def _chase_one(p=pos, t=txn, q=qty, c=cfg, algo_order_id=oid):
                    result = await chase_order(
                        account=p.account,
                        symbol=p.tradingsymbol,
                        transaction_type=t,
                        quantity=q,
                        cfg=c,
                        on_event=self.on_event,
                        agent_id=self._agent_id,
                        algo_order_id=algo_order_id,
                    )
                    if result.status == ChaseStatus.FILLED:
                        self.state.closed.append(result)
                        self.state.total_slippage += result.slippage
                    else:
                        self.state.failed.append(result)
                    return result

                self.state.pending_chases[pos.tradingsymbol] = ChaseResult(
                    account=pos.account, symbol=pos.tradingsymbol,
                    transaction_type=txn, quantity=qty,
                    status=ChaseStatus.PENDING,
                )
                tasks.append(_chase_one())
        finally:
            # Runs even when the loop above raised partway through — a
            # leg already staged HELD (its `record_held_order()` call
            # already committed) must never end up with zero alert just
            # because a LATER leg's processing blew up. See the operator
            # instruction in the comment above `staged_holds`.
            await self._flush_staged_hold_alerts(staged_holds)

        # Run all chases concurrently
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for r in results:
            if isinstance(r, Exception):
                logger.error(f"Expiry: chase exception: {r}")
            elif isinstance(r, ChaseResult):
                # Remove from pending
                self.state.pending_chases.pop(r.symbol, None)

        self.state.status = "done"
        self._emit("close_complete", {
            "closed": len(self.state.closed),
            "failed": len(self.state.failed),
            "total_slippage": self.state.total_slippage,
        })

    # ------------------------------------------------------------------
    # Session close-time resolution (read by close_positions()'s
    # release-policy deadline computation)
    # ------------------------------------------------------------------

    def _parse_segment_close_times(
        self, today: "date | None" = None,
    ) -> "tuple[dtime, dtime]":
        """Read equity_close and mcx_close from config. Returns (equity_close, mcx_close).

        Thin instance-method wrapper over the module-level
        `_resolve_segment_close_times()` (R3 audit fix, 2026-11-29 —
        extracted so `order_release.py` can resolve the same close times
        without constructing an `ExpiryEngine` instance, which has real
        `__init__` side effects: `/admin/settings` reads). Kept as a
        method (not removed) since existing tests/callers invoke it as
        `engine._parse_segment_close_times(...)`.
        """
        return _resolve_segment_close_times(today)

    # `_run_nfo_close()`/`_run_mcx_close()`/`run()` removed (2026-11-24,
    # audit finding #15) — fully dead code. Part C (commit `33a2afea`)
    # already removed `run()`'s only production caller
    # (`_task_expiry_check`'s legacy `await engine.run()` call,
    # background.py); confirmed via grep this was the sole call site
    # for all three methods. The real close path is owned exclusively
    # by the agent engine's `expiry-day-itm-auto-close`
    # (`_action_live_expiry_auto_close`, actions_live.py), which calls
    # `scan_positions()`/`close_positions()` directly — the SAME two
    # methods this legacy loop also called, so no capability was lost.


# ═══════════════════════════════════════════════════════════════════════
#  Context-driven classification adapter (2026-11 classifier re-base)
# ═══════════════════════════════════════════════════════════════════════
#
# `expiry-mcx-risk-alert`/`expiry-nfo-risk-alert` (agent_engine.py) used to
# run their OWN independent classification logic — a crude CE/PE
# signed-quantity sum for MCX, and the generic `is_itm`/`is_future`
# metrics with no quantity filter for NFO — instead of the real 4-rule
# theta-priority netting `expiry-day-preclose-alert` and
# `expiry-day-itm-auto-close` already use via `ExpiryEngine.
# scan_positions()`. Per explicit operator decision, both risk-alert
# scopes are re-based onto the SAME classification `scan_positions()`
# uses, so the two can never disagree about the same position.
#
# `scan_positions()` itself cannot be called directly from a condition
# resolver: it is synchronous and makes real, blocking broker calls
# (fetch_positions/instruments/ltp), and `_cycle_evaluate_agent` (the
# resolver's caller) is itself a plain sync `def` that runs directly on
# the main event loop — a blocking broker call there would stall chase
# polls/postbacks/SSE for its duration, every cycle, for every agent
# that references these scopes. `classify_from_context()` below is the
# alternative: it builds the SAME `OptionPosition`/`FuturePosition`
# shapes `scan_positions()` builds, but sources them from data the
# engine ALREADY populates once per cycle for every other condition
# resolver — `ctx.position_rows` (background.py's `_perf_*` convention)
# and `ctx.spot_prices` (`background.py:_resolve_spot_prices`, which
# already resolves MCX roots to their matching-month future via
# `option_underlying_quote_key`, not the bare-name bug `ExpiryEngine`
# itself works around in `_mcx_front_month_symbol`) — never a second,
# live I/O call. `classify_prepared()` is the one shared pure
# classification step both this adapter and `scan_positions()` call, so
# there is exactly one copy of the netting/moneyness math.

def _opt_from_row(r: dict) -> "OptionPosition | None":
    """Build an `OptionPosition` from one `ctx.position_rows` dict —
    the ctx-side counterpart to `ExpiryEngine._fetch_option_positions`'s
    per-row construction. Returns `None` for a non-option row, an
    unparseable symbol, or a flat (qty==0) position — matching
    `_fetch_option_positions`'s own `if qty == 0: continue` skip, so a
    squared-off leg never re-enters classification from either path
    (closes the audit finding that the old `is_itm`/`is_future`-based
    NFO scope had no quantity filter at all)."""
    sym = r.get("tradingsymbol") or ""
    parsed = _parsed_or_none(sym)
    if not parsed or parsed.get("kind") != "opt":
        return None
    opt_type = parsed.get("opt_type")
    if opt_type not in ("CE", "PE"):
        return None
    try:
        qty = int(float(r.get("quantity", 0) or 0))
    except (TypeError, ValueError):
        return None
    if qty == 0:
        return None
    strike = parsed.get("strike")
    if strike is None:
        return None
    return OptionPosition(
        account=r.get("account") or "",
        tradingsymbol=sym,
        exchange=(r.get("exchange") or "").upper(),
        instrument_type=opt_type,
        underlying=parsed.get("root") or "",
        strike=float(strike),
        expiry=parsed.get("expiry"),
        quantity=qty,
        product=r.get("product") or "NRML",
    )


def _fut_from_row(r: dict) -> "FuturePosition | None":
    """Build a `FuturePosition` from one `ctx.position_rows` dict —
    the ctx-side counterpart to `ExpiryEngine._fetch_future_positions`.
    Returns `None` for a non-future row, an unparseable symbol, or a
    flat (qty==0) position."""
    sym = r.get("tradingsymbol") or ""
    parsed = _parsed_or_none(sym)
    if not parsed or parsed.get("kind") != "fut":
        return None
    try:
        qty = int(float(r.get("quantity", 0) or 0))
    except (TypeError, ValueError):
        return None
    if qty == 0:
        return None
    return FuturePosition(
        account=r.get("account") or "",
        tradingsymbol=sym,
        underlying=parsed.get("root") or "",
        quantity=qty,
        product=r.get("product") or "NRML",
    )


def classify_from_context(
    rows: "list[dict]",
    all_rows: "list[dict]",
    spot_prices: dict,
    *,
    exchange_filter: "str | None" = None,
    now: "datetime | None" = None,
) -> "list[OptionPosition]":
    """Pure, no-I/O adapter — classifies `rows` (option positions) the
    SAME way `ExpiryEngine.scan_positions()` does, sourced entirely
    from already-fetched in-memory context data rather than a live
    broker call. See the module comment above for why this exists.

    `rows` — the near-expiry option rows to classify (typically
    `_scope_positions_expiring_today(ctx)`'s output, pre-filtered to
    one exchange by the caller — see `exchange_filter` below).
    `all_rows` — the FULL, unfiltered `ctx.position_rows`. Futures
    netting partners can sit at ANY expiry, not only rows expiring
    today (mirrors `_fetch_future_positions`, which is never
    itself expiry-filtered) — passing only the near-expiry subset
    here would silently drop a valid futures offset partner.
    `spot_prices` — `ctx.spot_prices`, keyed by parsed root (the same
    convention `_option_moneyness`/`background.py:_resolve_spot_prices`
    already use).
    `exchange_filter` — restrict the OPTION side to one exchange
    ("MCX" or "NFO"); futures partners are never exchange-filtered
    here (a bare root never collides across exchanges in practice).
    `now` — threaded into `classify_prepared(ref=...)` so theta (and
    the netting priority it drives) anchors to `ctx.now`, never the
    live wall clock — see `_compute_theta`'s own `ref` docstring.

    Returns the classified `OptionPosition` list for `rows` (flat/
    unparseable/non-option rows are silently excluded — see
    `_opt_from_row`). `needs_close`/`moneyness`/`residual_qty` are set
    on each returned position exactly as `scan_positions()` would set
    them, GIVEN the same input data. A row with no resolvable spot
    price classifies `moneyness == "UNKNOWN"` and is never flagged
    `needs_close` (see `_classify_moneyness`'s `underlying_ltp <= 0`
    branch) — callers must surface an UNKNOWN leg explicitly rather
    than silently treating it as safe; see
    `scope_positions_expiring_today_mcx_unhedged.py`'s scope resolver,
    which does exactly this.

    Known residual gap (not fixed here — matches `scan_positions()`'s
    own pre-existing behaviour, flagged rather than fixed per the
    2026-11 classifier re-base plan): a LONE expiring future with no
    option leg on the same underlying is never itself flagged. Futures
    are only ever netting PARTNERS in this engine, never a needs_close
    candidate in their own right, despite the risk-alert agents' own
    descriptions promising "...or is a future".
    """
    options = [o for o in (_opt_from_row(r) for r in rows) if o is not None]
    if exchange_filter:
        options = [o for o in options if o.exchange == exchange_filter.upper()]
    futs = [f for f in (_fut_from_row(r) for r in (all_rows or [])) if f is not None]
    for o in options:
        o.underlying_ltp = float(spot_prices.get(o.underlying) or 0.0)
    engine = ExpiryEngine()
    engine.classify_prepared(options, futs, ref=now)
    return options
