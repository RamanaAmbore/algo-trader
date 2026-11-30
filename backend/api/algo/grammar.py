"""
Agent grammar — condition / notify / action tokens.

The Agent engine (conditions, notify, actions) is defined entirely by TOKENS
stored in `grammar_tokens`. The engine holds no hard-coded list of metrics,
channels, or actions; it loads the catalog into an in-memory dispatch table
(the Registry) and evaluates agents against it.

Adding a new capability = insert a row (and, for metrics/actions, implement
one Python function). NO grammar change, NO engine change.

Three grammar domains
  condition — metrics (number-producing), scopes (row-selecting), operators,
              functions (future: arithmetic / string helpers inside templates).
  notify    — channels (how to deliver), formats (how to render), templates
              (what to say).
  action    — action types that DO things — place/modify/cancel/chase orders,
              monitor fills, toggle agent state, set runtime flags.

Vocabulary
  AGENT   — the rule row. Evaluated every tick during market hours.
  ALERT   — the runtime event an agent produces when its condition fires.
  NOTIFY  — a channel that delivers the alert.
  ACTION  — a side-effect the alert invokes.

System tokens are defined in SYSTEM_TOKENS below and upserted at startup
with is_system=True. Operators can add/deactivate custom tokens via the
admin UI (planned) but cannot delete system tokens.

Resolvers live in this file for now so we can review the full surface area
in one place. Later the dispatch table will support resolvers in any module
via dotted-path import — the `resolver` column already stores a string.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# ═══════════════════════════════════════════════════════════════════════════
#  GRAMMAR CATALOG LOADER (Phase 1 of order/agent grammar unification)
# ═══════════════════════════════════════════════════════════════════════════
#
# SYSTEM_TOKENS / LOG_TAG_TOKENS catalog METADATA (grammar_kind, token_kind,
# token, value_type, units, description, resolver dotted-path string,
# params_schema, template_body, etc.) lives in
# backend/config/grammars/agent_grammar.yaml, matching the convention
# `backend/config/grammars/orders.yaml` already established for the
# frontend CLI grammar. Resolver FUNCTION BODIES are NOT in the YAML — they
# stay exactly where they always were, as real Python functions in this
# module / actions.py / actions_live.py. Loading the YAML at import time and
# reconstructing the identical list-of-dicts shape below is pure data
# relocation — zero behavior change versus the former Python literal.
# ───────────────────────────────────────────────────────────────────────────

_GRAMMAR_YAML_PATH = Path(__file__).resolve().parents[2] / "config" / "grammars" / "agent_grammar.yaml"


def _load_grammar_catalog() -> dict:
    with open(_GRAMMAR_YAML_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


_GRAMMAR_CATALOG: dict = _load_grammar_catalog()


# ═══════════════════════════════════════════════════════════════════════════
#  SHARED ORDER-FIELD CATALOG (Phase 2 of order/agent grammar unification)
# ═══════════════════════════════════════════════════════════════════════════
#
# backend/config/grammars/order_fields.yaml defines type/enum/description
# ONCE for the field-level concepts place_order's params_schema shares with
# the frontend CLI's buy/sell grammar (qty, order_type, price,
# trigger_price, product, variety, tag, chase_level). A params_schema field
# spec in agent_grammar.yaml may reference one of these by writing
# `$ref: <key>` instead of hand-typing type/enum/description; any OTHER
# keys on that same spec (required, default, token_ref_ok, or a
# description override) are context-local and merged in on top.
#
# Resolution happens once, here, at import time — the result is what
# SYSTEM_TOKENS / grammar_tokens actually serve downstream. Non-$ref specs
# (the majority — account, symbol, exchange, side, template_* fields, every
# other action's params_schema) pass through completely untouched.
# ───────────────────────────────────────────────────────────────────────────

_ORDER_FIELDS_YAML_PATH = Path(__file__).resolve().parents[2] / "config" / "grammars" / "order_fields.yaml"


def _load_order_fields_catalog() -> dict:
    with open(_ORDER_FIELDS_YAML_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


_ORDER_FIELDS_CATALOG: dict = _load_order_fields_catalog()
_ORDER_FIELDS: dict = _ORDER_FIELDS_CATALOG.get("fields", {})

# Canonical key emission order for a resolved params_schema field spec.
# Matches the order every hand-typed field already used pre-Phase-2
# (type, [enum], required, [token_ref_ok], [default], [description]) so
# resolving a $ref never reorders — and therefore never changes the JSON
# serialization of — a field that happens to carry the exact same keys it
# always did.
_PARAM_SPEC_KEY_ORDER = ("type", "enum", "required", "token_ref_ok", "default", "description")


def _resolve_param_spec(spec):
    """Resolve one params_schema field spec. Specs without `$ref` pass
    through unchanged (identity, not a copy) — zero behavior change for
    every field that doesn't opt into the shared catalog."""
    if not isinstance(spec, dict) or "$ref" not in spec:
        return spec
    ref_key = spec["$ref"]
    base = _ORDER_FIELDS.get(ref_key)
    if base is None:
        raise KeyError(
            f"agent_grammar.yaml params_schema references order_fields.yaml "
            f"field {ref_key!r}, which does not exist"
        )
    merged = dict(base)
    for k, v in spec.items():
        if k == "$ref":
            continue
        merged[k] = v  # local override/addition wins (required/default/token_ref_ok/description)
    ordered = {k: merged[k] for k in _PARAM_SPEC_KEY_ORDER if k in merged}
    for k, v in merged.items():  # future-proofing: any key outside the canonical set still survives
        if k not in ordered:
            ordered[k] = v
    return ordered


def _resolve_params_schema(params_schema):
    if not params_schema:
        return params_schema
    return {name: _resolve_param_spec(field_spec) for name, field_spec in params_schema.items()}


def _build_system_tokens(catalog: dict) -> list:
    """Reconstruct SYSTEM_TOKENS from the raw loaded catalog, resolving any
    `$ref` markers inside each action token's params_schema along the way."""
    tokens = []
    for spec in catalog["system_tokens"]:
        if spec.get("params_schema"):
            spec = dict(spec)
            spec["params_schema"] = _resolve_params_schema(spec["params_schema"])
        tokens.append(spec)
    return tokens


# ═══════════════════════════════════════════════════════════════════════════
#  CONDITION GRAMMAR — resolvers
# ═══════════════════════════════════════════════════════════════════════════
#
# Metric resolvers take (ctx, row) — ctx is the evaluation context (live
# snapshot + rate history + now + baseline state); row is the selected row
# from a scope selector. They return a float (or None when not computable,
# which means "skip this leaf").
#
# Scope selectors take (ctx) and return a list of row dicts — one leaf then
# iterates and combines results per the scope's semantics (TOTAL yields one
# row; any_acct yields all non-TOTAL rows and the leaf is OR-combined).
# ───────────────────────────────────────────────────────────────────────────

# ── Missing-vs-zero convention (fix #3) ───────────────────────────────
#
# `float(row.get(col, 0) or 0)` collapses THREE distinct states — column
# genuinely absent, column present but None/NaN, and a real reported 0 —
# into the SAME value (0.0). For raw per-broker funds/margin columns that
# convention is actively dangerous: Dhan/Groww map some fields
# inconsistently (see `dhan.py`/`groww.py` `_dhan_num_or_none` /
# `_gf_or_none`), so an unmapped column silently looked exactly like a
# real zero balance and fired `loss-margin-low` on nothing but missing
# data (61 fires / 60 days, prod audit).
#
# Applied to the raw-broker-column funds metrics below (cash, sod_cash,
# avail_margin, used_margin, collateral) — every one of these reads a
# single column straight off `df_margins`, which is exactly where a
# broker can genuinely omit a field. NOT applied to computed
# positions/holdings aggregate columns (pnl, day_val, day_pct, inv_val,
# cur_val) — those are always populated by the background summary
# builder (groupby + `.fillna(0)`), so a real 0 there is a real 0, never
# an "unmapped field" — see the self-audit note in agent_engine.py's
# `_ae_funds_pnl` docstring for the full boundary rationale.
def _num_or_none(v) -> float | None:
    """Coerce to float; return None (not 0.0) when v is None, NaN, or
    non-numeric. A genuine 0.0 passes through unchanged."""
    if v is None:
        return None
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    import math
    return None if math.isnan(fv) else fv


# The following 12 metric resolvers were migrated verbatim into
# backend/api/algo/grammar_tokens/ (Wave 1, batch 1 of the DSL-token
# unification plan) — pnl, pnl_pct, day_val, day_pct, inv_val, cur_val,
# cash, sod_cash, avail_margin, used_margin, collateral, ltp. Catalog
# resolver paths updated in agent_grammar.yaml; see grammar_tokens/
# for the real function bodies.

# Rate-of-change metrics. They use the rolling history the engine maintains
# per (section, scope). Section is inferred from the scope token.
#
# Scope-aware key (underlying-divergence feature): a row with an
# `underlying` field and NO real `account` came from `positions.
# any_underlying` — key off the namespaced `('positions_underlying',
# underlying)` bucket `agent_engine._update_underlying_pnl_history()`
# writes, instead of the per-account/TOTAL `('positions', account)`
# bucket. Every other scope (any_acct/total/worst_acct/worst_symbol) still
# carries a real `account`, so this is purely additive — zero behaviour
# change for every existing caller of these two tokens.
def _pnl_rate_key(row):
    account = row.get('account')
    if account is None:
        underlying = row.get('underlying')
        if underlying:
            return ('positions_underlying', underlying)
    return ('positions', account)

# pnl_rate_abs, pnl_rate_pct, day_rate_abs, day_rate_pct migrated to
# grammar_tokens/ (Wave 1, batch 2). `_pnl_rate_key` stays here — shared
# helper read by both pnl_rate_abs and pnl_rate_pct.


# Phase 24 — Rolling-window statistical metrics. Same pnl_history bucket
# the rate metrics read from; different reducer. Section comes from the
# scope token (positions.* → 'positions', holdings.* → 'holdings'),
# field_idx 1 = pnl ₹, 2 = pnl %.

def _w_key_pos(row):  return ('positions', row.get('account'))
def _w_key_hold(row): return ('holdings',  row.get('account'))

# Phase 26 (Sprint 2) — parameterized function-call tokens, e.g.
# `mean_pnl(30)`. Each factory is the resolver bound to the BASE token
# name (registered in agent_grammar.yaml with a `params_schema`);
# GrammarRegistry calls it once per distinct literal call-string
# (cached forever after) and gets back the (ctx, row) -> value
# callable a metric resolver normally is. The pre-existing fixed-window
# tokens are kept forever, unchanged, as one-line bindings to the same
# factories — no deprecation, no migration, zero behavior change for
# existing agents.
#
# All 7 factories (mean_pnl, mean_day, max_drawdown_pnl,
# max_drawdown_day, max_drawdown_pnl_pct, stdev_pnl, range_pnl) AND
# their fixed-window bindings migrated to grammar_tokens/ (Wave 1,
# batch 2) — one file per factory, e.g. grammar_tokens/metric_mean_pnl.py
# holds `_metric_factory_mean_pnl` + `_metric_mean_pnl_30m` +
# `_metric_mean_pnl_1h`. The bindings moved WITH their factory (not kept
# here importing the factory back) to keep the grammar.py <->
# grammar_tokens/ import direction strictly one-way.


# ── Expiry-aware metrics + scopes (Item 1 / Phase 25) ────────────────
#
# Lets an agent reason about which positions are expiring today and
# (when spot is known) whether they're in/near the money. The resolvers
# parse the tradingsymbol on every call — light enough to do per-tick
# without caching since parsing is regex + dict lookups, not I/O.
#
# Spot prices are looked up via `ctx.spot_prices` — a dict[underlying:
# str, ltp: float] populated by _build_context once per tick. When the
# spot for an option's underlying isn't in the dict (broker outage,
# unrecognised symbol, dry-run with no spot fetch), the ITM/NTM
# resolvers return None and the leaf is skipped — same graceful path
# the rate metrics already use when pnl_history is empty.

def _parsed_or_none(symbol):
    """Cached-on-row wrapper around parse_tradingsymbol so repeated
    resolver calls on the same row only re-parse once per evaluation."""
    try:
        from backend.api.algo.derivatives import parse_tradingsymbol
        return parse_tradingsymbol(symbol)
    except Exception:
        return None


def _real_expiry_date_for_symbol(symbol: str):
    """Real per-contract expiry date for `symbol`, read from the live
    instruments cache — same O(1), pure, never-fetches-or-blocks lookup
    mechanism `expiry.py:_mcx_devolvement_future_symbol` already uses
    (`cache.peek_stale("instruments")` + `_instrument_index(items).get`),
    reused here rather than re-implemented a second time. Returns `None`
    on ANY miss — instruments cache not yet warm in this process, or
    `symbol` not currently listed (already expired/purged, or simply
    unknown/unparseable as an exact tradingsymbol) — so every caller
    must treat `None` as "fall back to the parser's approximate date",
    never as "this symbol has no expiry".

    2026-11-29 fix (D1 — audit, live incident risk): `parse_tradingsymbol()`'s
    monthly-expiry guess (last Friday for MCX options, last Tuesday/
    Thursday for NSE/NFO, documented as "best-effort" in that function's
    own docstring) is only an APPROXIMATION of the real listed contract's
    expiry. `ExpiryEngine.scan_positions()` (`expiry.py`) filters on the
    REAL instrument expiry read from the broker/instruments cache, never
    the parser's guess. Any OTHER caller deciding "is this symbol
    expiring today" (a condition-gate resolver that must open on the
    SAME day `scan_positions()` finds something) has to resolve the same
    real date — otherwise the two can disagree on which calendar day is
    actually expiry day (confirmed case: GOLD's real December 2026
    expiry is 2026-12-31; the parser's approximation is ~2026-12-25),
    and the gate opens on the wrong day while the real expiry day gets
    no alert/auto-close attempt at all."""
    try:
        from backend.api import cache as _cache
        cached = _cache.peek_stale("instruments")
        if cached is None:
            return None
        from backend.api.algo.derivatives import _instrument_index
        inst = _instrument_index(cached.items).get((symbol or "").upper())
        if inst is None or not inst.x:
            return None
        from datetime import date as _date
        return _date.fromisoformat(inst.x)
    except Exception:
        return None


def underlying_of_symbol(symbol: str) -> Optional[str]:
    """Return the underlying root (e.g. 'NIFTY', 'CRUDEOIL') for an F&O
    tradingsymbol, or None for a cash-equity / unparseable symbol.

    Sprint G, Task 2 — generalizes the per-row underlying derivation the
    MCX collar detector (`grammar_tokens.
    scope_positions_expiring_today_mcx_unhedged.
    _scope_positions_expiring_today_mcx_unhedged`) already does inline
    (`parsed.get('root')`) into a single,
    reusable function, so `background.py`'s position-row builder and any
    future caller share the EXACT same symbol-decomposition logic rather
    than re-implementing it. `_parsed_or_none` already wraps
    `derivatives.parse_tradingsymbol` with the same try/except-to-None
    contract every other resolver in this module uses for an
    unparseable symbol — reused verbatim, not duplicated.
    """
    parsed = _parsed_or_none(symbol or '')
    if not parsed:
        return None
    return parsed.get('root') or None


# `_metric_days_until_expiry` migrated to grammar_tokens/ (Wave 1, batch 3).


def _option_moneyness(ctx, row):
    """Return (kind, intrinsic_pct) for an option row — `kind` is 'CE'
    or 'PE', `intrinsic_pct` is (spot − strike)/spot for CE or
    (strike − spot)/spot for PE. Positive ⇒ ITM, negative ⇒ OTM.
    Returns (None, None) when the row isn't an option or spot is
    unavailable."""
    sym = row.get('tradingsymbol') or ''
    parsed = _parsed_or_none(sym)
    if not parsed or parsed.get('kind') != 'opt':
        return (None, None)
    spots = getattr(ctx, 'spot_prices', None) or {}
    spot = spots.get(parsed.get('root') or '')
    if spot is None or spot <= 0:
        return (None, None)
    strike = parsed.get('strike')
    if strike is None:
        return (None, None)
    if parsed['opt_type'] == 'CE':
        return ('CE', (spot - strike) / spot)
    if parsed['opt_type'] == 'PE':
        return ('PE', (strike - spot) / spot)
    return (None, None)


# `_metric_is_itm`, `_metric_is_ntm`, `_metric_is_future` migrated to
# grammar_tokens/ (Wave 1, batch 3). `_option_moneyness` stays here —
# shared helper read by both is_itm and is_ntm.


# `_scope_positions_expiring_today`, `_scope_positions_expiring_today_nfo`,
# `_scope_positions_expiring_today_mcx_unhedged` migrated to
# grammar_tokens/ (Wave 1, scope batch A of the DSL-token unification
# plan) — see grammar_tokens/scope_positions_expiring_today.py and its two
# siblings. `_parsed_or_none` stays here — shared helper imported by all
# three (and several metric resolvers already migrated). `_real_expiry_
# date_for_symbol` (above) stays here too, for the same reason — both
# `scope_positions_expiring_today.py` and
# `metric_is_expiry_preclose_alert_window.py` import it (D1 fix, 2026-11-29).


# Time metrics (minutes_since_open, minutes_until_close) and the 10
# market-cycle event tokens (is_mcx_open, is_nse_open,
# minutes_since_mcx_open, minutes_since_nse_open,
# minutes_until_mcx_close, minutes_until_nse_close,
# minutes_until_mcx_open, minutes_until_nse_open,
# is_past_holiday_refresh, is_past_window_open) migrated to
# grammar_tokens/ (Wave 1, batch 4) — see
# `agent_engine._ae_segment_flags()` and `Context.segment_flags`
# (agent_evaluator.py) for how `ctx.segment_flags` gets populated.


# ── Scope selectors — "which rows does this leaf evaluate over?" ─────────
#
# `_scope_holdings_total` and `_scope_holdings_any_acct` migrated to
# grammar_tokens/ (Wave 1, scope batch B of the DSL-token unification
# plan) — see grammar_tokens/scope_holdings_total.py and
# scope_holdings_any_acct.py.

_PARTIAL_OUTAGE_LOG_INTERVAL_MIN = 15
_last_partial_outage_log: "dict[str, object]" = {"ts": None, "accounts": None}


def _log_partial_outage_suppression(accounts: list) -> None:
    """Rate-limited warning when
    `grammar_tokens.scope_positions_total._scope_positions_total`
    suppresses evaluation due to a partial outage. Without this, a single account
    stuck failing indefinitely (e.g. an expired Dhan/Groww token) silently
    disables EVERY positions.total loss/ROC alert for as long as it lasts
    — with nothing logged anywhere to surface that degradation. Logs once
    per `_PARTIAL_OUTAGE_LOG_INTERVAL_MIN` (not every tick — this scope
    resolver runs on every agent-engine cycle, every few seconds under
    the simulator and every 5 min live) UNLESS the failed-account set
    itself changes, in which case it logs immediately regardless of the
    interval so a NEW failure is never masked by a still-cooling-down
    rate limit from an older one."""
    import time as _time
    now_ts = _time.monotonic()
    last_ts = _last_partial_outage_log["ts"]
    last_accounts = _last_partial_outage_log["accounts"]
    interval_s = _PARTIAL_OUTAGE_LOG_INTERVAL_MIN * 60
    accounts_changed = last_accounts != accounts
    if not accounts_changed and last_ts is not None and (now_ts - last_ts) < interval_s:
        return
    _last_partial_outage_log["ts"] = now_ts
    _last_partial_outage_log["accounts"] = accounts
    logger.warning(
        f"[PARTIAL-OUTAGE] positions.total scope suppressed — "
        f"accts={accounts} — every loss/ROC agent scoped to positions.total "
        f"is silently not evaluating this tick"
    )


# `_scope_positions_total` and `_scope_positions_any_acct` migrated to
# grammar_tokens/ (Wave 1, scope batch C of the DSL-token unification
# plan) — see grammar_tokens/scope_positions_total.py and
# scope_positions_any_acct.py. `_log_partial_outage_suppression` (and
# its two module-level globals above) stay here — shared helper the
# moved `_scope_positions_total` imports from this module.

# `_scope_funds_total` and `_scope_funds_any_acct` migrated to
# grammar_tokens/ (Wave 1, scope batch B) — see
# grammar_tokens/scope_funds_total.py and scope_funds_any_acct.py.


# ── Underlying-scoped theoretical-vs-market loss divergence ──────────────
#
# "Gate a rate-of-change loss alert on how far real market P&L has diverged
# from the Greeks/IV-implied move" (per-underlying, not per-account — a
# book-wide ₹ threshold means something different for a single-lot CRUDEOIL
# collar than for a 50-lot NIFTY straddle).
#
# Scope (`positions.any_underlying`) and the three metrics below all read
# `ctx.position_rows` directly, filtered by the SAME `row['underlying']`
# grouping key — deliberately NOT `pnl_math.breakdown_positions_by_
# underlying()` (that helper aggregates across every account unconditionally,
# truncates to top_n=5, and has no 'accounts' key — wrong shape for a
# condition-tree scope that must stay in lockstep with these metrics'
# own per-leg walk). Using one grouping key for both guarantees scope
# membership and metric computation never silently disagree (the same
# defect class Fix A/B below close for account-vs-underlying latching and
# cross-row AND-joins).
#
# Baseline-reprice design (why this is NOT `multileg_greeks`/`expected_
# value`, and why IV is calibrated ONCE, not every tick):
#
#   `expected_value()` integrates a payoff curve against a risk-neutral
#   lognormal density to get E[payoff AT EXPIRY] — a forward-looking
#   expectation, not "what should today's P&L be given the realized spot
#   move so far". Calibrating IV from the SAME tick's own LTP and then
#   repricing at that IV reproduces the LTP by construction (circular —
#   divergence would always be ≈0 and the gate could never open).
#
#   Instead: `_update_underlying_theo_baseline()` (agent_engine.py, called
#   once per tick alongside `_update_pnl_history`) calibrates σ for each
#   held leg ONCE — the first tick that leg is seen this session — and
#   freezes it in `alert_state['underlying_theo_baseline']`. Every
#   subsequent tick, `_underlying_theoretical_loss()` below re-prices each
#   leg at that FROZEN σ against the CURRENT spot and CURRENT time-to-
#   expiry (so theta decay is live, only vol is frozen) and diffs against
#   the leg's own LTP at baseline time. Summed per leg, this is "what the
#   book's P&L would be if nothing but spot/time had moved since the
#   baseline" — the real quantity "theoretical loss" means here.

# `_scope_positions_any_underlying` migrated to grammar_tokens/ (Wave 1,
# scope batch C) — see grammar_tokens/scope_positions_any_underlying.py.

# `_metric_underlying_market_loss` migrated to grammar_tokens/ (Wave 1,
# batch 3).


def _theo_reprice_fut_leg(b: dict, S_now: float) -> "float | None":
    """Linear futures-leg theoretical P&L: qty × (S_now − S_base). None
    on a malformed baseline entry."""
    try:
        qty = int(b.get('qty', 0) or 0)
        S_base = float(b['S_base'])
    except (TypeError, ValueError, KeyError):
        return None
    return qty * (S_now - S_base)


def _theo_reprice_opt_leg(b: dict, S_now: float, now) -> "float | None":
    """Option-leg theoretical P&L at the leg's FROZEN σ (`sigma_base`)
    against the CURRENT spot and CURRENT time-to-expiry. None on any
    malformed baseline entry or numeric reprice failure — extracted from
    `_underlying_theoretical_loss` to keep it under the radon complexity
    gate."""
    from backend.api.algo.derivatives import black_scholes, black_76, days_to_expiry, DEFAULT_RISK_FREE
    try:
        qty = int(b.get('qty', 0) or 0)
        K = float(b['K'])
        sigma_base = float(b['sigma_base'])
        ltp_base = float(b['ltp_base'])
    except (TypeError, ValueError, KeyError):
        return None
    opt_type = b.get('opt_type')
    if opt_type not in ('CE', 'PE'):
        return None
    is_mcx = bool(b.get('is_mcx'))
    # Market-calendar SSOT, not a flat (23, 30)/(15, 30) literal — the
    # same bug class flagged elsewhere in this codebase (2026-11-26 fix).
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    close_time = close_time_for_exchange(
        "MCX" if is_mcx else "NFO", b.get('expiry'),
    ) or (15, 30)
    try:
        T_now = days_to_expiry(b.get('expiry'), ref=now, close_time=close_time) / 365.0
        if is_mcx:
            price_now = black_76(S_now, K, T_now, DEFAULT_RISK_FREE, sigma_base, opt_type)
        else:
            price_now = black_scholes(S_now, K, T_now, DEFAULT_RISK_FREE, sigma_base, opt_type)
    except Exception:
        return None
    return qty * (price_now - ltp_base)


def _theo_reprice_leg(b: dict, S_now: float, now) -> "float | None":
    """Dispatch ONE baselined leg to its fut/opt reprice helper. None on
    any failure — the caller (`_underlying_theoretical_loss`) treats a
    single-leg None as "whole underlying unavailable this tick", never a
    silently-dropped leg."""
    if b.get('kind') == 'fut':
        return _theo_reprice_fut_leg(b, S_now)
    return _theo_reprice_opt_leg(b, S_now, now)


def _underlying_theoretical_loss(ctx, underlying):
    """Baseline-reprice theoretical P&L for every currently-held leg of
    `underlying`, summed. σ is whatever `_update_underlying_theo_baseline()`
    (agent_engine.py) calibrated once this session for each leg — frozen;
    only spot (`ctx.spot_prices`) and time-to-expiry move tick to tick.

    Returns None (never a partial/understated sum) when:
      - `underlying` is falsy, or no position rows exist for it, or
      - no live spot price is available for it, or
      - ANY one leg has no baseline entry yet (a brand-new leg gets ONE
        captured the NEXT tick, not retro-filled this tick — see
        `_update_underlying_theo_baseline`'s own docstring), or
      - any one leg's reprice fails numerically (`_theo_reprice_leg`).
    A partial failure on one leg would UNDERSTATE the true theoretical
    loss if silently dropped, so the whole underlying is reported
    unavailable for the tick instead — same "skip this tick entirely"
    contract `grammar_tokens.scope_positions_total._scope_positions_total`'s
    partial-outage guard already uses.
    """
    if not underlying:
        return None
    rows = [r for r in (getattr(ctx, 'position_rows', None) or [])
            if r.get('underlying') == underlying]
    if not rows:
        return None
    spot_prices = getattr(ctx, 'spot_prices', None) or {}
    try:
        S_now = float(spot_prices.get(underlying))
    except (TypeError, ValueError):
        return None
    if S_now <= 0:
        return None
    baseline = ((getattr(ctx, 'alert_state', None) or {}).get('underlying_theo_baseline') or {})
    total = 0.0
    for row in rows:
        b = baseline.get(row.get('tradingsymbol') or '')
        if b is None:
            return None
        leg_pnl = _theo_reprice_leg(b, S_now, ctx.now)
        if leg_pnl is None:
            return None
        total += leg_pnl
    return total


# `_metric_underlying_theoretical_loss` and `_metric_underlying_loss_
# divergence` migrated to grammar_tokens/ (Wave 1, batch 3).
# `_underlying_theoretical_loss` (and its `_theo_reprice_*` helpers
# above) stay here — shared, used by both migrated metrics.


# ── Portfolio-wide theoretical-loss aggregators (2026-11-28 redesign of
#    `loss-positions-total` — operator: "look for theoretical loss for
#    alert" instead of market loss) ─────────────────────────────────────
#
# Three leaves read these: `theoretical_total_loss` (leaf 1, a LEVEL —
# lifetime-since-ENTRY theoretical shortfall), `theoretical_daily_loss`
# (leaf 3, a DELTA — today's theoretical move since the per-session
# frozen baseline), and the `theo_total_rate_abs`/`theo_total_rate_pct`
# pair (leaf 2, rate-of-change of leaf 1's own value, gated on leaf 1
# having already crossed its own threshold — see the agent's own
# BUILTIN_AGENTS entry in agent_engine.py for the full condition tree).
#
# CONFIRMED BUG, NOT FIXED HERE (flagged for a separate pass): Kite keeps
# an intraday-closed leg's row at qty=0 rather than removing it from
# `position_rows` (see `_update_underlying_theo_baseline`'s own
# docstring). `_underlying_theoretical_loss` above filters rows by
# `underlying` only — it does NOT exclude a qty=0 row — so if an
# underlying carries one open leg and one closed (qty=0) leg, the closed
# leg has no baseline entry (baselines are dropped for flat legs), `b is
# None` fires, and the WHOLE underlying returns None — even though the
# genuinely open leg is perfectly fine. This means `underlying_
# theoretical_loss`/`underlying_loss_divergence_signed` (the existing,
# separately-shipped metrics) go blind on exactly the underlyings you
# traded today. See `test_underlying_theoretical_loss_qty_zero_leg_gap_
# confirmed` in `backend/tests/test_loss_positions_total_theoretical_
# redesign.py` for a reproduction. The walk below (`_underlying_theo_
# legs_since_baseline_and_entry`) works AROUND this for the new
# portfolio-wide leaves by filtering to non-flat legs BEFORE consulting
# the baseline — `_underlying_theoretical_loss` itself is left untouched
# (out of scope for this change; a fix there needs its own review since
# `underlying_loss_divergence_signed` already shipped and is active).


def _underlying_theo_legs_since_baseline_and_entry(ctx, underlying):
    """Shared per-underlying walk for the two portfolio-wide theoretical
    aggregators below. Returns `(since_baseline_total, since_entry_total)`
    — or `(None, None)` under an all-or-nothing availability policy, same
    shape as `_underlying_theoretical_loss`'s own policy: no rows, no
    live spot, ANY non-flat leg missing a baseline entry, or any leg's
    reprice failing numerically makes the WHOLE underlying unavailable
    (never a partial/understated sum for either side).

    `since_baseline_total` is Σ `_theo_reprice_leg(b, S_now, now)` — the
    SAME delta-since-this-morning value `_underlying_theoretical_loss`
    computes (leaf 3's own building block).

    `since_entry_total` is Σ `qty_base × (model_price_now − avg_cost)` —
    leaf 1's own building block. Derived from the SAME per-leg reprice
    via the algebraic identity (no new Black-Scholes/Black-76 math, no
    new baseline-capture step — reuses the ALREADY-captured per-session
    baseline for σ/K/expiry):

        qty × (model_price_now − avg_cost)
      = qty × (model_price_now − ltp_base) + qty × (ltp_base − avg_cost)
      = _theo_reprice_leg(b, S_now, now) + qty × (ltp_base − avg_cost)

    For an OPTION leg this is exact — `_theo_reprice_leg` already
    computes `qty × (price_now − ltp_base)`. For a FUTURES leg,
    `_theo_reprice_leg` returns `qty × (S_now − S_base)` (no `ltp_base`
    term at all), so the identity above only holds when a future's own
    "model price now" is defined as `ltp_base + (S_now − S_base)` — i.e.
    the future's own BASIS at baseline time (`ltp_base − S_base`) held
    constant while spot moves. This is deliberately NOT the same as
    comparing `avg_cost` (a future's own fill-price terms) against the
    raw underlying spot directly — `ctx.spot_prices` holds the index,
    not the future's own price, so a bare `qty × (S_now − avg_cost)`
    would compare index points against a future's fill price, which is
    wrong. Using the frozen basis keeps both sides in the future's own
    price terms.

    Qty is read from the BASELINE's own frozen `qty` (`b['qty']`) for
    `since_baseline` (leaf 3's own unchanged quirk), but from the row's
    LIVE `quantity` for `since_entry` (leaf 1) — see `_theo_leg_since_
    baseline_and_entry`'s own docstring for why these two outputs are
    independently all-or-nothing, not one combined gate: leaf 3 has no
    conceptual need for `average_price`, so a bad `average_price` on one
    leg (missing, NaN, non-positive) blinds ONLY `since_entry_total` for
    this underlying, never `since_baseline_total` — a REPRICE failure
    (no baseline yet, a malformed baseline entry, a numeric BS/76
    failure) is the only thing that blinds BOTH, since `since_baseline`
    itself depends on it.
    """
    if not underlying:
        return None, None
    rows = [r for r in (getattr(ctx, 'position_rows', None) or [])
            if r.get('underlying') == underlying]
    if not rows:
        return None, None
    spot_prices = getattr(ctx, 'spot_prices', None) or {}
    try:
        S_now = float(spot_prices.get(underlying))
    except (TypeError, ValueError):
        return None, None
    if S_now <= 0:
        return None, None
    baseline = ((getattr(ctx, 'alert_state', None) or {}).get('underlying_theo_baseline') or {})
    now = getattr(ctx, 'now', None)
    since_baseline_total = 0.0
    since_entry_total = 0.0
    any_leg = False
    since_entry_ok = True
    for row in rows:
        if not _theo_leg_is_non_flat(row):
            continue  # flat leg — Kite may keep the row; skip it, don't fail the underlying
        any_leg = True
        b = baseline.get(row.get('tradingsymbol') or '')
        leg_since_baseline, leg_since_entry = _theo_leg_since_baseline_and_entry(row, b, S_now, now)
        if leg_since_baseline is None:
            return None, None  # reprice itself failed — retry next tick, blinds BOTH outputs
        since_baseline_total += leg_since_baseline
        if leg_since_entry is None:
            since_entry_ok = False  # this leg's avg_cost was bad — only blinds since_entry
        else:
            since_entry_total += leg_since_entry
    if not any_leg:
        return None, None
    return since_baseline_total, (since_entry_total if since_entry_ok else None)


def _theo_safe_qty(row: dict) -> int:
    """Safe int quantity read from a position row — NEVER raises. A
    malformed or NaN `quantity` returns 0 (flat), not an exception —
    `int(float('nan'))` raises `ValueError`, and this value feeds a
    `frozenset` built once per tick for EVERY agent's run_cycle
    (`_portfolio_theo_total_composition`); an uncaught exception there
    would abort the whole cycle, not just this one leg."""
    try:
        v = row.get('quantity')
        if v is None:
            return 0
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return 0


def _theo_leg_is_non_flat(row: dict) -> bool:
    """True when `row`'s own `quantity` is a genuinely non-zero int.
    Extracted from `_underlying_theo_legs_since_baseline_and_entry` to
    keep it under the radon complexity gate."""
    return _theo_safe_qty(row) != 0


def _theo_leg_since_baseline_and_entry(row: dict, b: "dict | None", S_now: float, now):
    """One leg's `(since_baseline, since_entry)` contribution. Each of
    the two return values is independently `None` on its OWN failure
    condition — they are NOT one combined gate:

    - `since_baseline` is `None` only when the reprice itself fails (no
      baseline yet, a malformed baseline entry, a numeric BS/76
      failure). This is the SAME all-or-nothing condition the existing
      `underlying_theoretical_loss` metric (leaf 3's conceptual sibling)
      already uses — it has no need for `average_price` at all.
    - `since_entry` is ADDITIONALLY `None` when `average_price` itself
      is missing/NaN/non-positive, or the baseline's own `qty` is 0 —
      conditions `since_baseline` does not depend on. A leg can
      therefore contribute to leaf 3 while being unavailable for leaf 1,
      but never the reverse (since_entry always needs since_baseline to
      have succeeded first).

    Extracted from `_underlying_theo_legs_since_baseline_and_entry` to
    keep it under the radon complexity gate — see that function's own
    docstring for the algebraic identity this applies, and for why the
    two outputs are deliberately decoupled (found by review: coupling
    them would let one leg's bad `average_price` silently blind leaf 3
    too, even though leaf 3 has no conceptual need for it — cutting
    against the operator's standing "resolve toward still firing"
    priority for this exact guard, see CLAUDE.md's "Positions loss
    guard" entry).

    Missing-vs-zero convention (CLAUDE.md): a row with NO `average_price`
    at all must NOT silently read as `avg_cost=0` — for a SHORT leg
    (negative qty), that would fabricate a full-premium loss out of
    thin air (`qty × (price_now − 0)` is the entire notional, not a
    real loss) and fire a critical-tier alert on missing data. Treated
    as "leg's since_entry unavailable", never silently dropped, never
    coerced to 0.

    Per-unit qty scaling (fix for a confirmed intraday-partial-close
    bug): `_theo_reprice_leg` prices using the BASELINE's own frozen
    `b['qty']` internally. Using that SAME frozen qty again here for the
    since-entry term would multiply the row's CURRENT `avg_cost` by a
    STALE position size — a 300-lot position partially closed to 100
    lots mid-session would still be priced as if it were 300, a 3×
    phantom loss. Instead, `leg_since_baseline / b_qty` recovers the
    PER-UNIT model-price delta (price_now − ltp_base), and the row's own
    LIVE `quantity` scales the since-entry term — correct regardless of
    how qty has changed since the baseline was captured. `since_baseline`
    is NOT changed by this — it keeps `_theo_reprice_leg`'s own existing
    baseline-qty quirk unchanged and documented, per CLAUDE.md's
    "Positions loss guard" precedent for this exact tradeoff class."""
    if b is None:
        return None, None
    leg_since_baseline = _theo_reprice_leg(b, S_now, now)
    if leg_since_baseline is None:
        return None, None

    leg_since_entry = None
    try:
        b_qty = int(b.get('qty', 0) or 0)
        ltp_base = float(b['ltp_base'])
    except (TypeError, ValueError, KeyError):
        b_qty = 0
        ltp_base = None
    if b_qty != 0 and ltp_base is not None:
        try:
            avg_cost = float(row.get('average_price'))
        except (TypeError, ValueError):
            avg_cost = None
        if avg_cost is not None and avg_cost == avg_cost and avg_cost > 0:  # not NaN, not <=0
            live_qty = _theo_safe_qty(row)
            price_now_per_unit = leg_since_baseline / b_qty + ltp_base
            leg_since_entry = live_qty * (price_now_per_unit - avg_cost)
    return leg_since_baseline, leg_since_entry


def _portfolio_theoretical_loss_since_entry(ctx) -> "float | None":
    """Leaf 1 ("total") of the redesigned `loss-positions-total` guard —
    the lifetime-since-ENTRY theoretical shortfall across the WHOLE F&O
    book, a LEVEL (not a delta): "how far below cost basis is the book's
    own theoretical fair value right now."

    Σ over every distinct F&O underlying currently held of `_underlying_
    theo_legs_since_baseline_and_entry(ctx, u)[1]`, skipping (not
    zero-filling) any underlying whose own value is None — the
    operator-agreed "skip the gapped underlying" policy. Returns None
    only when the book holds NO F&O underlying at all (equity-only, or
    genuinely flat) — see the "F&O-only, no equity leaf" note on this
    agent (CLAUDE.md, operator-approved scope tradeoff).
    """
    rows = getattr(ctx, 'position_rows', None) or []
    underlyings = {r.get('underlying') for r in rows if r.get('underlying')}
    if not underlyings:
        return None
    total = 0.0
    found_any = False
    for u in underlyings:
        _, since_entry = _underlying_theo_legs_since_baseline_and_entry(ctx, u)
        if since_entry is None:
            continue
        found_any = True
        total += since_entry
    return total if found_any else None


def _portfolio_theoretical_loss_daily(ctx) -> "float | None":
    """Leaf 3 ("daily") of the redesigned `loss-positions-total` guard —
    TODAY's theoretical P&L move, summed across every F&O underlying.
    Each underlying's own value is ALREADY a delta-since-this-morning
    (the per-session frozen-baseline reprice), so summing it across
    underlyings is exactly today's theoretical Day P&L move for the
    whole book.

    Deliberately does NOT call `_underlying_theoretical_loss` directly —
    see the confirmed qty=0 gap noted above this function's siblings.
    Uses the same qty!=0-filtered walk leaf 1 uses instead, so this leaf
    doesn't inherit that gap even though the public `underlying_
    theoretical_loss` metric still does.

    Per the operator-agreed gap policy: an underlying whose own value is
    None (one leg not yet baselined, missing spot, etc.) is SKIPPED from
    the sum, never zero-filled — the same "skip the gapped underlying"
    rule applied to leaf 1. Returns None only when the book holds no F&O
    underlying at all.
    """
    rows = getattr(ctx, 'position_rows', None) or []
    underlyings = {r.get('underlying') for r in rows if r.get('underlying')}
    if not underlyings:
        return None
    total = 0.0
    found_any = False
    for u in underlyings:
        since_baseline, _ = _underlying_theo_legs_since_baseline_and_entry(ctx, u)
        if since_baseline is None:
            continue
        found_any = True
        total += since_baseline
    return total if found_any else None


def _portfolio_theoretical_contributing_underlyings(ctx) -> frozenset:
    """The set of F&O underlyings that successfully contributed to leaf
    1 THIS tick (i.e. `_underlying_theo_legs_since_baseline_and_entry`
    returned a real value, not `(None, None)`). Read by the writer's
    composition guard (`agent_engine._update_portfolio_theo_total_
    history`) ALONGSIDE the leg-level `(symbol, qty)` signature, so an
    underlying flipping between available/unavailable with the SAME leg
    composition (a baseline-capture race, a transient spot-feed gap
    recovering, an expiry-day calibration failure) ALSO resets the rate
    window — not only a genuine trade. Closes the narrower residual the
    leg-only composition guard left open."""
    rows = getattr(ctx, 'position_rows', None) or []
    underlyings = {r.get('underlying') for r in rows if r.get('underlying')}
    out = set()
    for u in underlyings:
        since_baseline, since_entry = _underlying_theo_legs_since_baseline_and_entry(ctx, u)
        if since_baseline is not None or since_entry is not None:
            out.add(u)
    return frozenset(out)


# Shared history-bucket key for leaf 2's rate-of-change window (written
# once per tick by `agent_engine._update_portfolio_theo_total_history`,
# read by `ctx.rate_abs`/`ctx.rate_pct` via the `theo_total_rate_abs`/
# `theo_total_rate_pct` metric resolvers) — defined ONCE here so the
# writer and both readers can never drift onto different keys.
PORTFOLIO_THEO_TOTAL_RATE_KEY = ('positions_theoretical_total', 'TOTAL')


# ── "Worst case" scope selectors — collapse N per-account agents to 1 ─────
#
# Returns the SINGLE row with the largest drawdown in the chosen dimension.
# Pairs naturally with the existing day_pct / pnl_pct / day_rate_abs metrics
# — the leaf evaluator OR-combines across returned rows, so a single-row
# list means "fire if THIS one row breaches".
#
# Operator workflow this replaces:
#   Before — five per-account agents at threshold -3% (one per account),
#            all of which fire simultaneously on a market dump.
#   After  — ONE agent with scope=holdings.worst_acct, threshold -3%.
#            Fires once with the worst-affected account's row attached.

def _row_with_min(rows: list, key: str) -> list:
    """Helper: pick the row whose `key` is the most-negative (or smallest)
    value. Returns a single-row list, or empty if no row has a numeric
    value at `key`. None/NaN values are skipped."""
    import math
    candidates = []
    for r in rows:
        v = r.get(key)
        if v is None:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isnan(fv):
            continue
        candidates.append((fv, r))
    if not candidates:
        return []
    candidates.sort(key=lambda t: t[0])
    return [candidates[0][1]]


# `_scope_holdings_worst_acct` and `_scope_holdings_worst_symbol`
# migrated to grammar_tokens/ (Wave 1, scope batch B) — see
# grammar_tokens/scope_holdings_worst_acct.py and
# scope_holdings_worst_symbol.py. `_row_with_min` stays here — shared
# helper read by both, plus positions.worst_acct/worst_symbol below.

# `_scope_positions_worst_acct` and `_scope_positions_worst_symbol`
# migrated to grammar_tokens/ (Wave 1, scope batch C) — see
# grammar_tokens/scope_positions_worst_acct.py and
# scope_positions_worst_symbol.py.


# `_scope_watchlist_all`, `_scope_watchlist_default`,
# `_scope_watchlist_markets`, `_scope_orders_any_acct`,
# `_scope_quote_tracked`, `_scope_symbols_all` migrated to
# grammar_tokens/ (Wave 1, scope batch D of the DSL-token unification
# plan) — see grammar_tokens/scope_watchlist_all.py and its five
# siblings.

# `_metric_ltp` migrated to grammar_tokens/metric_ltp.py (Wave 1, batch 1).


# ═══════════════════════════════════════════════════════════════════════════
#  EXPOSED-COLUMN REGISTRY (Sprint 15 — generic `scope.attribute` dot-access)
# ═══════════════════════════════════════════════════════════════════════════
#
# Every scope selector above returns a list of plain dicts — a pandas row
# (`.to_dict()`) or a hand-built dict (watchlist rows) — carrying every REAL
# column that row happens to have, not just the handful that already have a
# hand-registered metric token (`pnl`, `day_pct`, `cash`, ...). Sprint 15
# makes those real columns addressable from `WHEN` via `scope.attribute`
# dot-access (e.g. `positions.total.pnl <= -50000`, equivalent to today's
# `pnl@positions.total <= -50000`, but works for ANY column already on the
# row — `positions.expiring_today.symbol`, `funds.total.collateral`,
# etc. — with no new backend resolver needed per column).
#
# This dict is a PURE ADDITIVE ALIAS LAYER — it never renames, touches, or
# reads any real DB/DataFrame column differently than every existing caller
# already does. Each entry is `{type, from_column, label}`:
#   type         — 'number' | 'string' (matches compileLeaf's valueType
#                  vocabulary; no boolean-typed column exists in the real
#                  data today).
#   from_column  — the REAL, possibly messy DataFrame/dict column name
#                  (e.g. 'avail cash', 'day_change_pct_margin'). Never
#                  changed anywhere else in the codebase.
#   label        — operator-facing display text. Matches an existing grid
#                  headerName for the SAME real concept where one exists
#                  (see per-entry comments), else a sensible title-case.
#
# Naming rule: `exposed_name` (the dict KEY) is always a clean identifier
# (`^[A-Za-z_][A-Za-z0-9_]*$` — enforced by
# backend/tests/test_grammar_exposed_columns.py) and reuses an EXISTING
# metric token's name whenever that metric is a PURE passthrough of the
# same column with no extra math (`pnl`, `day_val`, `inv_val`, `cur_val`,
# `cash`, `sod_cash`, `avail_margin`, `used_margin`, `collateral`, `ltp` —
# all confirmed pure `row.get(<from_column>)` reads above). Where an
# existing metric of a similar-sounding name does EXTRA MATH beyond a raw
# column read (`day_pct` branches between two different columns depending
# on which is present; `pnl_pct` divides by the account's margin base, NOT
# by `inv_val`/notional), the raw column gets its OWN distinct exposed name
# instead (`day_change_pct`, `day_pct_margin`, `pnl_percentage`) — reusing
# the metric's name for the raw column here would make
# `scope.day_pct`/`scope.pnl_pct` silently mean something different from
# `day_pct@scope`/`pnl_pct@scope`, exactly the kind of misleading collision
# this registry exists to prevent.
#
# `account` is deliberately NOT used as an exposed name anywhere — it is a
# real enum CONSTANT VALUE today (`cancel_all_orders`/`chase_close_positions`
# action params' `scope` enum is `[total, account]`,
# agent_grammar.yaml:842-843/869-870) — colliding would make a leaf that
# happens to parse `account` ambiguous with that enum literal. The real
# `account` column is exposed as `account_id` everywhere instead.
#
# `watchlist_rows`' `account` field is a second, DIFFERENT trap: it carries
# the WATCHLIST NAME, not a trading account (see `Context.watchlist_rows`'
# own field comment, agent_evaluator.py:170-174) — exposed as
# `watchlist_name`, never `account_id`, so a dot-read can never silently
# return a watchlist name where an account id is expected.

def _col(from_column: str, label: str, value_type: str = 'number') -> dict:
    return {'type': value_type, 'from_column': from_column, 'label': label}


_COL_ACCOUNT_ID = _col('account', 'Account', 'string')

# Account-level positions summary (ctx.sum_positions). Shared verbatim by
# positions.total / positions.any_acct / positions.worst_acct — all three
# select rows from the SAME summary frame (grammar_tokens.
# scope_positions_total._scope_positions_total,
# scope_positions_any_acct._scope_positions_any_acct,
# scope_positions_worst_acct._scope_positions_worst_acct all read
# `ctx.sum_positions`), so they carry identical columns.
_POSITIONS_SUMMARY_COLUMNS = {
    'account_id':     _COL_ACCOUNT_ID,
    'pnl':            _col('pnl', 'P&L (₹)'),
    'day_val':        _col('day_change_val', 'Day Change (₹)'),
    # Notional-based % (Σ|prev_close × quantity| denominator) — see
    # `_apply_positions_margin_pct`'s docstring: kept for reference, no
    # other confirmed consumer today. Distinct from `day_pct_margin` below.
    'day_change_pct': _col('day_change_percentage', 'Day Change % (Notional)'),
    # Margin-based % — what the `day_pct` metric token actually reads for
    # POSITIONS rows (fix #10: day_change_val / account margin base). Added
    # to the summary frame by `background._apply_positions_margin_pct`
    # after `_rebuild_positions_summary` runs, so it is always present by
    # the time the agent engine evaluates this scope.
    'day_pct_margin': _col('day_change_pct_margin', 'Day Change % (Margin-based)'),
}

# Account-level holdings summary (ctx.sum_holdings). Shared by
# holdings.total / holdings.any_acct / holdings.worst_acct AND
# holdings.worst_symbol — the latter's own resolver
# (`grammar_tokens.scope_holdings_worst_symbol._scope_holdings_worst_symbol`)
# falls back to `grammar_tokens.scope_holdings_worst_acct._scope_holdings_worst_acct`
# unconditionally today (`ctx.holdings_rows` is read via `getattr` but is
# never actually populated anywhere in the codebase), so in practice it
# ALWAYS returns this same summary-row shape, never a per-symbol row.
_HOLDINGS_SUMMARY_COLUMNS = {
    'account_id':     _COL_ACCOUNT_ID,
    'inv_val':        _col('inv_val', 'Invested Value (₹)'),
    'cur_val':        _col('cur_val', 'Current Value (₹)'),
    'pnl':            _col('pnl', 'P&L (₹)'),
    'day_val':        _col('day_change_val', 'Day Change (₹)'),
    # Inv_val-based % (`pnl / inv_val * 100` — see `_bg_holdings_add_pct`).
    # NOT the same formula as the `pnl_pct` metric token (which divides by
    # the account's margin base, identical formula to positions) — kept as
    # its own name to avoid a silent "same name, different math" collision.
    'pnl_percentage': _col('pnl_percentage', 'P&L % (of Invested Value)'),
    # HOLDINGS rows never carry `day_change_pct_margin` (that column is
    # only ever added to the POSITIONS summary), so for holdings rows the
    # `day_pct` metric token IS a pure passthrough of this exact column —
    # still exposed under its own name here for consistency with the
    # positions-side naming (`day_change_pct`), not `day_pct`.
    'day_change_pct': _col('day_change_percentage', 'Day Change %'),
}

# Funds / margins (ctx.df_margins). Shared by funds.total / funds.any_acct.
# Raw column names are Kite's own broker-response convention (space
# included) — see `backend/brokers/broker_apis.py`'s `avail `/`util `
# prefixing of the flattened `available`/`utilised` sub-dicts.
_FUNDS_COLUMNS = {
    'account_id':     _COL_ACCOUNT_ID,
    # 'Live Cash' — matches the Funds grid's own headerName for this exact
    # column (`frontend/src/lib/data/pulseColumns.js` field `live_cash`),
    # not the grid's separate derived `cash_total` aggregate.
    'cash':           _col('avail cash', 'Live Cash'),
    'sod_cash':       _col('avail opening_balance', 'Start-of-Day Cash'),
    'avail_margin':   _col('net', 'Avail Margin'),
    'used_margin':    _col('util debits', 'Used Margin'),
    'collateral':     _col('avail collateral', 'Collateral'),
    # No existing metric token reads this column (fix #4 only wired
    # `cash`/`sod_cash`/`avail_margin`/`used_margin`/`collateral`) — new
    # exposed name, matching `routes/funds.py`'s own `_COL_MAP` entry
    # ('util option_premium' -> 'option_premium').
    'option_premium': _col('util option_premium', 'Option Premium'),
}

# Per-symbol position rows (ctx.position_rows — `df_positions.to_dict
# ("records")`, the SAME enriched frame `background._enrich_positions`
# produces; cross-broker normalised, so these columns exist for
# Kite/Dhan/Groww alike). Shared by positions.expiring_today /
# positions.expiring_today.nfo / positions.expiring_today.mcx_unhedged
# (all three filter the same `grammar_tokens.scope_positions_expiring_today.
# _scope_positions_expiring_today` base list)
# AND positions.worst_symbol, whose own resolver
# (`grammar_tokens.scope_positions_worst_symbol._scope_positions_worst_symbol`)
# reads `ctx.position_rows` directly and
# only falls back to the summary-row shape when that list is empty (rare —
# legacy/sim call sites that never populate it).
_POSITION_ROW_COLUMNS = {
    'account_id':     _COL_ACCOUNT_ID,
    # Exposed as `symbol`, NOT `tradingsymbol` — `order(symbol="...", ...)`
    # already established `symbol` as the operator-facing word for this
    # exact concept everywhere else in the grammar (order/bracket
    # statements). `from_column` stays the real, unchanged column name.
    'symbol':         _col('tradingsymbol', 'Symbol', 'string'),
    'exchange':       _col('exchange', 'Exchange', 'string'),
    'product':        _col('product', 'Product', 'string'),
    # Sprint G, Task 2 — derived underlying root (e.g. 'NIFTY',
    # 'CRUDEOIL') via `underlying_of_symbol` at row-build time
    # (`background.py`'s position_rows construction), same
    # `derivatives.parse_tradingsymbol`-based logic the MCX collar
    # detector already uses. None for cash-equity/unparseable rows —
    # a `scope_filter: {"underlying": ...}` naturally excludes those
    # rows (str(None) never matches a real underlying name). Wires the
    # `underlying:` qualifier onto every positions.* scope that shares
    # this per-symbol row schema (expiring_today / .nfo /
    # .mcx_unhedged / worst_symbol) via the SAME generic
    # `scope_filter_row_predicate` mechanism `symbol:`/`exchange:`
    # already use — no new filter machinery.
    'underlying':     _col('underlying', 'Underlying', 'string'),
    # Always in CONTRACTS, never lots — `_annotate_lot_size` normalises
    # `quantity` to contracts for every exchange before this row shape is
    # ever built (see CLAUDE.md "F&O order qty convention").
    'qty':            _col('quantity', 'Quantity (Contracts)'),
    'avg_price':      _col('average_price', 'Avg Price'),
    # Pure passthrough of the SAME column the real `ltp` metric token
    # already reads (`_metric_ltp` above) — reused verbatim.
    'ltp':            _col('last_price', 'LTP'),
    # Renamed from Kite's `close_price` at fetch time
    # (`broker_apis._fetch_positions_local`) — prior SETTLEMENT close, not
    # today's live close. See CLAUDE.md "close_price / ltp invariant".
    'prev_close':     _col('prev_close', 'Prev Close'),
    'pnl':            _col('pnl', 'P&L (₹)'),
    # Legacy backstop value (`apply_day_change_backstop`), NOT the
    # baseline-diff Day P&L SSOT `_rebuild_positions_summary` derives for
    # the account-level summary frame — see CLAUDE.md "Frontend Day P&L
    # SSOT". Exposed as-is since it is the real column on this row shape;
    # do not assume it agrees with `positions.total.pnl`'s day components.
    'day_val':        _col('day_change_val', 'Day Change (₹)'),
    'day_change_pct': _col('day_change_percentage', 'Day Change %'),
    'realised':       _col('realised', 'Realised P&L (₹)'),
    'unrealised':     _col('unrealised', 'Unrealised P&L (₹)'),
    'lots':           _col('lots', 'Lots'),
    'lot_size':       _col('lot_size', 'Lot Size'),
    # Group-derived columns (DSL dataframe-access gaps, item 1) — computed
    # ONCE per (root, expiry) MCX CE/PE group by `background.py`'s
    # position_rows construction (reusing the EXACT netting logic
    # `grammar_tokens.scope_positions_expiring_today_mcx_unhedged.
    # compute_mcx_ce_pe_net_groups` already has — lifted into a shared
    # helper, not duplicated) and broadcast onto every row in that group,
    # the same shape as pandas' `.groupby(key)[col].transform(...)`. `None`
    # (never a coerced 0/False) for a non-MCX row, an MCX row with no
    # resolvable underlying, or a group whose quantity couldn't be
    # coerced to a number. `is_unhedged` is 1.0/0.0, not a bool — this
    # registry has no boolean leaf type (see the Sprint 15 module
    # docstring above). Parity: `positions.expiring_today(exchange ==
    # "MCX" & is_unhedged == 1)` reproduces
    # `positions.expiring_today.mcx_unhedged`'s own row set exactly,
    # because both read the SAME grouping function — see
    # `test_scope_where_filter.py`'s parity test.
    'is_unhedged':    _col('is_unhedged', 'Unhedged (MCX CE/PE net != 0)'),
    'net_qty':        _col('net_qty', 'Net CE/PE Qty (MCX group)'),
}

# Watchlist rows (ctx.watchlist_rows — see `_sd_build_watchlist_row`,
# backend/api/algo/sim/driver.py). `quantity`/`average_price`/`pnl` are
# hardcoded 0/0.0 on every watchlist row (no real position behind a
# watchlist entry) — deliberately NOT exposed here; a dot-read on them
# would always be the same constant, never a real signal.
_WATCHLIST_COLUMNS = {
    # RENAMED (semantic-collision guard) — the raw `account` column on a
    # watchlist row holds the WATCHLIST NAME ('Default', 'Markets', ...),
    # never a trading account. See module-level note above.
    'watchlist_name': _col('account', 'Watchlist Name', 'string'),
    # Exposed as `symbol`, NOT `tradingsymbol` — same operator-facing
    # naming convention as `order(symbol=...)` and the position-row family
    # above. `from_column` stays the real, unchanged column name.
    'symbol':         _col('tradingsymbol', 'Symbol', 'string'),
    'exchange':       _col('exchange', 'Exchange', 'string'),
    'ltp':            _col('last_price', 'LTP'),
    'prev_close':     _col('close_price', 'Prev Close'),
    'bid':            _col('bid', 'Bid'),
    'ask':            _col('ask', 'Ask'),
    'day_change':     _col('day_change', 'Day Change (₹/share)'),
    # SECOND semantic-collision guard found on this scope family (NOT just
    # the watchlist-name one above): `_sd_build_watchlist_row` sets this
    # column to `change_pct / 100.0` — i.e. a FRACTION (-0.02 for -2%),
    # NOT a percent. positions/holdings' `day_change_pct` (and the raw
    # `day_change_percentage` column everywhere else) is a PERCENT
    # (-2.0 for -2%). Reusing the name `day_change_pct` here would make
    # `watchlist.all.day_change_pct <= -2` silently never fire (a real
    # -2% day never reaches -2.0 once expressed as a fraction) — exactly
    # the kind of "same name, different unit" collision this registry
    # exists to prevent. Exposed under its own distinct name instead.
    'day_change_frac': _col('day_change_percentage', 'Day Change % (fraction, e.g. -0.02 = -2%)'),
}

# Orders rows (ctx.orders_rows — see `background._perf_fetch_orders_rows`).
# One dict per currently open/active AlgoOrder, account-rooted like
# positions/holdings/funds. `symbol`/`qty`/`account_id` reuse established
# vocabulary; `side`/`price`/`status`/`order_id` are new names with no
# prior precedent on any other scope family.
_ORDERS_COLUMNS = {
    'account_id': _COL_ACCOUNT_ID,
    # Exposed as `symbol`, NOT `tradingsymbol` — same convention every
    # other row-shaped scope family above already uses.
    'symbol':     _col('tradingsymbol', 'Symbol', 'string'),
    'exchange':   _col('exchange', 'Exchange', 'string'),
    # BUY/SELL — AlgoOrder.transaction_type.
    'side':       _col('side', 'Side (BUY/SELL)', 'string'),
    'qty':        _col('quantity', 'Quantity (Contracts)'),
    # current_limit (if the chase loop has re-quoted) else initial_price —
    # computed once at row-build time (background._perf_fetch_orders_rows),
    # same "live re-quoted price wins" convention the ChaseCard UI already
    # uses for this exact column pair (see AlgoOrder.current_limit's own
    # field comment, models.py).
    'price':      _col('price', 'Order Price (₹)'),
    'status':     _col('status', 'Order Status', 'string'),
    # Maps 1:1 to the `broker_order_id` param every `cancel_order`/
    # `modify_order` action reads first (actions_live.py; the legacy
    # `order_id` key is still read as a fallback) — i.e. the BROKER's
    # order id (AlgoOrder.broker_order_id), never the internal
    # AlgoOrder.id primary key. A `{"broker_order_id": {"$row":
    # "order_id"}}` action param on an `orders.any_acct` match therefore
    # resolves to exactly the value those actions expect.
    'order_id':   _col('order_id', 'Broker Order ID', 'string'),
}

# Quote rows (ctx.quote_rows — see `background._perf_build_quote_rows`).
# One dict per pre-tracked ad-hoc symbol, instrument-rooted (no account
# dimension at all — market data belongs to no account). `symbol`/
# `exchange`/`ltp`/`bid`/`ask` reuse the EXACT same names + from_columns
# `_WATCHLIST_COLUMNS` already established for the identical concepts
# (`ltp` is additionally a real registered metric token — see
# `_metric_ltp` above, proven a pure passthrough of `last_price` by
# `test_reused_exposed_names_are_pure_passthroughs_of_their_metric`).
# `volume` is new, no prior precedent.
_QUOTE_COLUMNS = {
    'symbol':   _col('tradingsymbol', 'Symbol', 'string'),
    'exchange': _col('exchange', 'Exchange', 'string'),
    'ltp':      _col('last_price', 'LTP'),
    'bid':      _col('bid', 'Bid'),
    'ask':      _col('ask', 'Ask'),
    'volume':   _col('volume', 'Volume'),
}

# Symbols rows (ctx.symbols_rows — see `background._perf_build_symbols_rows`).
# Sprint G — unifies watchlist/pinned/gainers/losers under one scope family.
# `kind` is the qualifier column `scope_filter: {"kind": "gainers"}` reads
# (REQUIRED — see `agent_evaluator.validate()`'s `symbols.*` guard), via the
# SAME generic `scope_filter_row_predicate` mechanism `symbol:`/`exchange:`
# already use elsewhere — no new filter machinery for this sprint.
# `day_change_pct` is normalised to a true PERCENT (e.g. -2.0 = -2%) across
# EVERY kind at row-build time in `background.py`, even though the
# watchlist/pinned source rows carry a FRACTION internally (see
# `_WATCHLIST_COLUMNS`'s own `day_change_frac` collision-guard note above) —
# deliberately avoiding that exact "same name, different unit" trap for
# this new, unified family.
_SYMBOLS_COLUMNS = {
    # 'watchlist' | 'pinned' | 'gainers' | 'losers' — see
    # `background._perf_build_symbols_rows` for how each kind is built.
    'kind':           _col('kind', 'Kind', 'string'),
    'symbol':         _col('tradingsymbol', 'Symbol', 'string'),
    'exchange':       _col('exchange', 'Exchange', 'string'),
    'ltp':            _col('last_price', 'LTP'),
    'day_change':     _col('day_change', 'Day Change (₹)'),
    'day_change_pct': _col('day_change_percentage', 'Day Change %'),
}

# Underlying-grouped positions summary (ctx.position_rows, grouped — see
# `grammar_tokens.scope_positions_any_underlying._scope_positions_any_underlying`).
# `accounts` is a list, not a scalar —
# deliberately not exposed here (EXPOSED_COLUMNS only supports
# number/string/boolean leaf types; see
# `test_every_entry_has_a_valid_type_and_from_column`).
_POSITIONS_ANY_UNDERLYING_COLUMNS = {
    'underlying': _col('underlying', 'Underlying', 'string'),
    'pnl':        _col('pnl', 'P&L (₹)'),
    'day_val':    _col('day_change_val', 'Day Change (₹)'),
}

# scope token -> its exposed-column schema. MUST cover every real
# `token_kind: scope` row in agent_grammar.yaml — enforced by
# backend/tests/test_grammar_exposed_columns.py (walks the YAML itself,
# never a hardcoded copy of this key list).
EXPOSED_COLUMNS: dict[str, dict] = {
    'positions.total':                       _POSITIONS_SUMMARY_COLUMNS,
    'positions.any_acct':                     _POSITIONS_SUMMARY_COLUMNS,
    'positions.worst_acct':                   _POSITIONS_SUMMARY_COLUMNS,
    'positions.worst_symbol':                 _POSITION_ROW_COLUMNS,
    # Sprint 1 foundation — fan-out scope, same per-symbol row shape as
    # worst_symbol/expiring_today (ctx.position_rows, untouched).
    'positions.any_symbol':                   _POSITION_ROW_COLUMNS,
    'positions.expiring_today':               _POSITION_ROW_COLUMNS,
    'positions.expiring_today.nfo':           _POSITION_ROW_COLUMNS,
    'positions.expiring_today.mcx_unhedged':  _POSITION_ROW_COLUMNS,
    'holdings.total':                         _HOLDINGS_SUMMARY_COLUMNS,
    'holdings.any_acct':                      _HOLDINGS_SUMMARY_COLUMNS,
    'holdings.worst_acct':                    _HOLDINGS_SUMMARY_COLUMNS,
    'holdings.worst_symbol':                  _HOLDINGS_SUMMARY_COLUMNS,
    'funds.total':                            _FUNDS_COLUMNS,
    'funds.any_acct':                         _FUNDS_COLUMNS,
    'watchlist.all':                          _WATCHLIST_COLUMNS,
    'watchlist.default':                      _WATCHLIST_COLUMNS,
    'watchlist.markets':                      _WATCHLIST_COLUMNS,
    'orders.any_acct':                        _ORDERS_COLUMNS,
    'quote.tracked':                          _QUOTE_COLUMNS,
    'symbols.all':                            _SYMBOLS_COLUMNS,
    'positions.any_underlying':               _POSITIONS_ANY_UNDERLYING_COLUMNS,
}

# scope token -> (ctx attribute the resolver reads, resolver's FULL dotted
# import path). Catalog-projection provenance ONLY (routes/grammar.py's
# `_merge_exposed_column_rows` uses this to write each column row's
# `description`) — kept separate from EXPOSED_COLUMNS itself since it is
# one fact per SCOPE, not per column.
#
# The second tuple element is a full dotted path (identical in shape to
# the YAML catalog's own `resolver:` string for the same scope token),
# NOT a bare function name — the Wave 1 DSL-token-unification migration
# relocates `_scope_*` resolvers out of this module into
# `grammar_tokens/scope_*.py` one at a time, and a bare name would have
# falsely implied every resolver still lives in `backend.api.algo.grammar`
# (see `test_every_scope_has_provenance_metadata`, which resolves this
# path via `grammar_registry._import_dotted` and cross-checks it against
# the YAML `resolver:` string for the same scope token, rather than
# asserting `hasattr(grammar, fn_name)`).
EXPOSED_COLUMN_SCOPE_PROVENANCE: dict[str, tuple[str, str]] = {
    'positions.total':                       ('ctx.sum_positions', 'backend.api.algo.grammar_tokens.scope_positions_total._scope_positions_total'),
    'positions.any_acct':                     ('ctx.sum_positions', 'backend.api.algo.grammar_tokens.scope_positions_any_acct._scope_positions_any_acct'),
    'positions.worst_acct':                   ('ctx.sum_positions', 'backend.api.algo.grammar_tokens.scope_positions_worst_acct._scope_positions_worst_acct'),
    'positions.worst_symbol':                 ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_worst_symbol._scope_positions_worst_symbol'),
    'positions.any_symbol':                   ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_any_symbol._scope_positions_any_symbol'),
    'positions.expiring_today':               ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_expiring_today._scope_positions_expiring_today'),
    'positions.expiring_today.nfo':           ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_expiring_today_nfo._scope_positions_expiring_today_nfo'),
    'positions.expiring_today.mcx_unhedged':  ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_expiring_today_mcx_unhedged._scope_positions_expiring_today_mcx_unhedged'),
    'holdings.total':                         ('ctx.sum_holdings', 'backend.api.algo.grammar_tokens.scope_holdings_total._scope_holdings_total'),
    'holdings.any_acct':                      ('ctx.sum_holdings', 'backend.api.algo.grammar_tokens.scope_holdings_any_acct._scope_holdings_any_acct'),
    'holdings.worst_acct':                    ('ctx.sum_holdings', 'backend.api.algo.grammar_tokens.scope_holdings_worst_acct._scope_holdings_worst_acct'),
    'holdings.worst_symbol':                  ('ctx.sum_holdings', 'backend.api.algo.grammar_tokens.scope_holdings_worst_symbol._scope_holdings_worst_symbol'),
    'funds.total':                            ('ctx.df_margins', 'backend.api.algo.grammar_tokens.scope_funds_total._scope_funds_total'),
    'funds.any_acct':                         ('ctx.df_margins', 'backend.api.algo.grammar_tokens.scope_funds_any_acct._scope_funds_any_acct'),
    'watchlist.all':                          ('ctx.watchlist_rows', 'backend.api.algo.grammar_tokens.scope_watchlist_all._scope_watchlist_all'),
    'watchlist.default':                      ('ctx.watchlist_rows', 'backend.api.algo.grammar_tokens.scope_watchlist_default._scope_watchlist_default'),
    'watchlist.markets':                      ('ctx.watchlist_rows', 'backend.api.algo.grammar_tokens.scope_watchlist_markets._scope_watchlist_markets'),
    'orders.any_acct':                        ('ctx.orders_rows', 'backend.api.algo.grammar_tokens.scope_orders_any_acct._scope_orders_any_acct'),
    'quote.tracked':                          ('ctx.quote_rows', 'backend.api.algo.grammar_tokens.scope_quote_tracked._scope_quote_tracked'),
    'symbols.all':                            ('ctx.symbols_rows', 'backend.api.algo.grammar_tokens.scope_symbols_all._scope_symbols_all'),
    'positions.any_underlying':               ('ctx.position_rows', 'backend.api.algo.grammar_tokens.scope_positions_any_underlying._scope_positions_any_underlying'),
}


def exposed_columns_for_scope(scope_token: str) -> dict:
    """Return the `{exposed_name: {type, from_column, label}}` schema for
    `scope_token`, or `{}` if the scope has no registered schema (unknown
    scope / a future scope added without updating EXPOSED_COLUMNS)."""
    return EXPOSED_COLUMNS.get(scope_token, {})


def read_exposed_value(row: dict, col: dict):
    """Read + coerce ONE exposed-column entry's value off `row`.

    Shared coercion helper (DSL dataframe-access gaps, items 2/3) —
    extracted from `agent_evaluator._resolve_metric_fn`'s inline
    `_exposed_column_resolver` closure so the EXACT same None/NaN-vs-
    string coercion rule is used by three call sites instead of each
    re-implementing it: the Sprint 15 dot-access fallback above, the
    generic where-filter's per-row leaf evaluation, and the row-set
    aggregate factories' (`sum`/`max`/`avg`) column reader. `col` is
    one `exposed_columns_for_scope(...)` schema entry (`{type,
    from_column, label}`).

    Returns `None` for a missing/NaN numeric cell — never a coerced 0
    — the standard missing-vs-zero convention this module uses
    everywhere else. A `'string'`-typed column passes its raw value
    through unchanged (no float coercion attempted)."""
    v = row.get(col['from_column'])
    if v is None:
        return None
    if col.get('type', 'number') == 'string':
        return v
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    return None if fv != fv else fv


# ── Scope filter (Sprint 19) — generic row-predicate for leaf.scope_filter ──
#
# Closes a real join-granularity bug: a per-position scope like
# `positions.expiring_today` can return SEVERAL rows for the same account
# (one per held symbol). Splitting "this symbol" and "this metric breaches"
# into two separately-ANDed leaves is UNSAFE — `_eval_all`'s join key
# (agent_evaluator.py) is `account` only, not `(account, symbol)`, so the
# two leaves could spuriously "agree" on account while actually referring
# to two different symbol-rows within it. A single-leaf row filter has no
# such ambiguity (there's only one leaf, so nothing to cross-join).
#
# Chosen shape: an OPTIONAL `scope_filter` key alongside the existing leaf
# `{"metric", "scope", "op", "value"}` shape —
#   {"metric": "pnl", "scope": "positions.expiring_today",
#    "op": "<=", "value": -5000,
#    "scope_filter": {"symbol": "NIFTY25JULFUT"}}
# applied by `_eval_leaf` to the rows `scope_fn(ctx)` already returned,
# BEFORE the metric evaluates each row — so it composes for free with
# `expiring_today`, `.nfo`, and `.mcx_unhedged` alike (whichever base
# scope ran, the SAME filter step runs on its output; no per-variant
# duplication).
#
# Rejected alternative: encoding the symbol as a call-argument on the
# scope token itself (mirroring `mean_pnl(30)`'s parameterized-token
# precedent, e.g. `positions.expiring_today(symbol=...)`). Two concrete
# incompatibilities with the EXISTING shared mechanism
# (`GrammarRegistry._parse_call_token`) ruled this out after reading it:
# (1) that parser requires the call's `func` to be a bare `ast.Name` —
# `positions.expiring_today(...)` parses as an `ast.Attribute` chain, not
# a `Name`, so it wouldn't even reach factory lookup without generalizing
# the dotted-name walk; (2) it accepts ONLY positive numeric literal args
# (explicitly documented as intentional — "every current params_schema is
# a window in minutes") — a symbol is a string, so arg validation would
# also need loosening. Both changes would widen a mechanism SHARED by
# metric/scope/channel/format factories just to serve this one scope
# family, for no benefit over the leaf-key approach, which touches zero
# shared/generic code and needs no change to the scope token strings
# `REGISTRY.scope()`/`validate()` already resolve correctly today.
def scope_filter_row_predicate(scope_token, scope_filter):
    """Build a `(row) -> bool` predicate for an optional leaf `scope_filter`
    dict, e.g. `{"symbol": "NIFTY25JULFUT"}`.

    Each qualifier key MUST be a real exposed column on `scope_token`'s own
    EXPOSED_COLUMNS schema (reuses the SAME whitelist `_resolve_metric_fn`'s
    fallback already uses) — `funds.any_acct` has no `symbol` column, so
    `{"symbol": ...}` there is rejected (returns None), matching the
    "attempting funds.symbol:... is a compile error" rule. Returns None
    when ANY qualifier key isn't on the scope's schema; the caller decides
    whether that's a validate()-time error or a runtime skip-with-warning.

    `value == "*"` is an explicit "any value" wildcard for that qualifier —
    functionally identical to omitting it, kept only for operator-facing
    symmetry with `account:*` elsewhere in this grammar.

    Multiple qualifiers AND-combine (e.g. a future
    `{"account": "ZG0790", "symbol": "NIFTY25JULFUT"}`) — there is no
    ambiguity here the way there is across separate leaves, since this is
    one predicate applied to one scope's own rows.

    Always returns a callable when every qualifier resolves (including an
    always-true predicate for an empty/all-wildcard filter dict)."""
    schema = exposed_columns_for_scope(scope_token)
    resolved = []
    for qual, want in (scope_filter or {}).items():
        if want == '*':
            continue
        col = schema.get(qual)
        if not col:
            return None
        resolved.append((col['from_column'], want))

    def predicate(row):
        return all(str(row.get(from_col)) == str(want) for from_col, want in resolved)

    return predicate


# ── Operators — binary comparators (leaf-level) ──────────────────────────

OPERATORS = {
    '<':       lambda a, b: a is not None and a <  b,
    '<=':      lambda a, b: a is not None and a <= b,
    '>':       lambda a, b: a is not None and a >  b,
    '>=':      lambda a, b: a is not None and a >= b,
    '==':      lambda a, b: a == b,
    '!=':      lambda a, b: a != b,
    'in':      lambda a, b: a in (b or []),
    'not_in':  lambda a, b: a not in (b or []),
    'between': lambda a, b: a is not None and (b[0] <= a <= b[1]),
}


# ── Composite operators (tree level) are keywords, not tokens: all|any|not.
#    They live in the condition tree schema itself.


# ═══════════════════════════════════════════════════════════════════════════
#  SYSTEM TOKEN CATALOG — seeded into grammar_tokens on every boot.
# ═══════════════════════════════════════════════════════════════════════════
#
# Catalog entries live in backend/config/grammars/agent_grammar.yaml (see
# the loader at the top of this file). Every entry becomes one row in
# grammar_tokens with is_system=True. Operators editing the DB cannot
# delete system rows; they can only mark them inactive.
#
# Adding a new system capability = append an entry to agent_grammar.yaml
# AND implement the resolver function above. The frontend admin UI will
# display these as "built-in" and allow custom extensions in the same
# table.
# ───────────────────────────────────────────────────────────────────────────

SYSTEM_TOKENS: list[dict] = _build_system_tokens(_GRAMMAR_CATALOG)


# ═══════════════════════════════════════════════════════════════════════════
#  SEEDER — upsert system tokens into grammar_tokens on every app startup.
# ═══════════════════════════════════════════════════════════════════════════

async def seed_grammar_tokens():
    """
    Upsert every system token into grammar_tokens. Run once per app startup.

    Preserves any operator-authored custom tokens (is_system=False) and any
    is_active flip operators have made on system rows. Any system token that
    disappears from the SYSTEM_TOKENS list between releases is left in the
    table as is_active=True until manually cleaned — safer than auto-deleting
    something an agent might still reference.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import GrammarToken

    async with async_session() as s:
        existing = await s.execute(select(GrammarToken).where(GrammarToken.is_system == True))  # noqa: E712
        by_key = {(t.grammar_kind, t.token_kind, t.token): t for t in existing.scalars().all()}

        inserted = 0
        updated = 0
        for spec in SYSTEM_TOKENS:
            key = (spec['grammar_kind'], spec['token_kind'], spec['token'])
            row = by_key.get(key)
            if row is None:
                s.add(GrammarToken(
                    grammar_kind=spec['grammar_kind'],
                    token_kind=spec['token_kind'],
                    token=spec['token'],
                    value_type=spec.get('value_type'),
                    units=spec.get('units'),
                    description=spec.get('description', ''),
                    resolver=spec.get('resolver'),
                    params_schema=spec.get('params_schema'),
                    enum_values=spec.get('enum_values'),
                    template_body=spec.get('template_body'),
                    source=spec.get('source'),
                    is_system=True,
                    is_active=True,
                ))
                inserted += 1
            else:
                # Keep the operator-facing fields fresh (description, schema, resolver
                # path can all shift between releases) but do NOT overwrite is_active
                # so a disabled system token stays disabled across deploys.
                row.value_type    = spec.get('value_type',    row.value_type)
                row.units         = spec.get('units',         row.units)
                row.description   = spec.get('description',   row.description or '')
                row.resolver      = spec.get('resolver',      row.resolver)
                row.source        = spec.get('source',        row.source)
                row.params_schema = spec.get('params_schema', row.params_schema)
                row.enum_values   = spec.get('enum_values',   row.enum_values)
                row.template_body = spec.get('template_body', row.template_body)
                updated += 1
        await s.commit()
        logger.info(f"Grammar tokens seeded — inserted={inserted} updated={updated}")


_LOG_SOURCE = _GRAMMAR_CATALOG["log_tags"]["source"]
LOG_TAG_TOKENS: list[dict] = [
    {'grammar_kind': 'log', 'token_kind': 'tag', 'token': t['token'], 'value_type': 'string',
     'description': t['description'], 'source': _LOG_SOURCE}
    for t in _GRAMMAR_CATALOG["log_tags"]["tags"]
]
SYSTEM_TOKENS.extend(LOG_TAG_TOKENS)


# ═══════════════════════════════════════════════════════════════════════════
#  ACTION PARAMS-SCHEMA LOOKUP (action-param expression evaluator, Sprint 1)
# ═══════════════════════════════════════════════════════════════════════════
#
# Built from SYSTEM_TOKENS — the code-reviewed, YAML-sourced catalog —
# rather than the DB-backed `GrammarRegistry`. Two reasons: (1) the
# registry is only populated by an async `reload()` against the live
# `grammar_tokens` table, so it is empty in-process until the first
# `seed_grammar_tokens()`/`reload()` runs (and empty in any unit test that
# doesn't stand up a DB session) — `resolve_action_params()` in
# `actions.py` must work with no DB involved at all. (2) Deciding which
# params are allowed to carry an expression string is a TRUST decision —
# the code-reviewed YAML catalog is the right boundary for that, not an
# operator-editable DB row (an operator flipping `token_ref_ok` on a
# custom action via the admin UI should not silently grant expression
# evaluation on a field never vetted for it).
_ACTION_PARAMS_SCHEMAS: dict[str, dict] = {
    tok["token"]: tok.get("params_schema") or {}
    for tok in SYSTEM_TOKENS
    if tok.get("grammar_kind") == "action" and tok.get("token_kind") == "action_type"
}


def get_action_params_schema(action_type: str) -> dict:
    """Return the resolved params_schema dict for a system action token
    (any `$ref` markers already merged — see `_resolve_param_spec`), or
    `{}` if `action_type` is unknown. Used by
    `actions.py:resolve_action_params()` to decide which params may carry
    an expression string.

    NOTE: an empty dict is also the correct return for a KNOWN action type
    that simply takes no params (e.g. `deactivate_agent`) — callers that
    need to distinguish "known, no params" from "unknown action type"
    must use `is_known_action_type()` below, not truthiness of this
    return value."""
    return _ACTION_PARAMS_SCHEMAS.get(action_type, {})


def is_known_action_type(action_type: str) -> bool:
    """True iff `action_type` is a registered system action token —
    independent of whether its params_schema is empty. Used by
    `routes/agents.py:_age_validate_action_entries()` to reject an
    unknown action type without also rejecting a real action (like
    `deactivate_agent`) that legitimately has no params."""
    return action_type in _ACTION_PARAMS_SCHEMAS


# ═══════════════════════════════════════════════════════════════════════════
#  ACTION MUTUAL-EXCLUSION GROUPS (Sprint 17)
# ═══════════════════════════════════════════════════════════════════════════
#
# `mutually_exclusive_groups` is a TOKEN-level key (sibling of
# params_schema, not nested inside it — see place_order's entry in
# agent_grammar.yaml) declaring field-name groups where at most one member
# may be present on a given call. Built from SYSTEM_TOKENS for the same
# trust-boundary reason `_ACTION_PARAMS_SCHEMAS` above is: the DB-backed
# `GrammarToken` model (grammar_tokens table) has no column for this key,
# so a value here can ONLY ever come from the code-reviewed YAML catalog,
# never from an operator-editable custom token row. `routes/grammar.py`'s
# `_to_out()` reads this lookup by token name (for system action tokens
# only) to populate `GrammarTokenOut.mutually_exclusive_groups` on the
# wire — the YAML key itself is never persisted into the grammar_tokens
# table by `seed_grammar_tokens()`.
_ACTION_MUTEX_GROUPS: dict[str, list] = {
    tok["token"]: tok["mutually_exclusive_groups"]
    for tok in SYSTEM_TOKENS
    if tok.get("grammar_kind") == "action" and tok.get("token_kind") == "action_type"
    and tok.get("mutually_exclusive_groups")
}


def get_action_mutex_groups(action_type: str) -> list | None:
    """Return the declared `mutually_exclusive_groups` list (list of
    list[str] field-name groups) for a system action token, or `None` if
    the action type is unknown or declares no mutex groups."""
    return _ACTION_MUTEX_GROUPS.get(action_type)


# ═══════════════════════════════════════════════════════════════════════════
#  EVENT-AGENT RENDER ACTION PARAMS SCHEMA (Sprint 18)
# ═══════════════════════════════════════════════════════════════════════════
#
# Sourced from agent_grammar.yaml's `event_actions.render.params_schema` —
# a SEPARATE top-level YAML key from `SYSTEM_TOKENS`'s `action_type`
# family, deliberately not merged into it (see that section's own
# comment in the YAML for why: it would make `is_known_action_type
# ("render")` true and let a kind='cycle' agent's DO list accept a
# `render` action with no real handler). A kind='event' agent's single
# `{"type": "render", "render": <key>, ...}` action entry is validated
# against `event_agents.RENDERS` (the `render` key's own value), not
# against this schema — this schema only covers RENDER's OWN optional
# sibling keys (currently just `gate`).
_EVENT_ACTIONS_CATALOG: dict = _GRAMMAR_CATALOG.get("event_actions") or {}
_RENDER_ACTION_PARAMS_SCHEMA: dict = (_EVENT_ACTIONS_CATALOG.get("render") or {}).get("params_schema") or {}


def get_render_action_params_schema() -> dict:
    """Return the declared params_schema for a kind='event' agent's
    `{"type": "render", ...}` action entry (currently just `gate`) —
    the keys an action entry may carry besides the required `type`/
    `render` pair. Empty dict if the YAML section is absent."""
    return dict(_RENDER_ACTION_PARAMS_SCHEMA)
